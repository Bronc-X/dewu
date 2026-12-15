from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image, ImageDraw, ImageOps
from transformers import AutoModelForImageSegmentation


MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
BACKGROUNDS = {
    "black": (0, 0, 0),
    "deep_blue_gray": (28, 42, 56),
    "magenta_red": (196, 0, 74),
    "light_gray": (214, 217, 221),
}


class Block(nn.Module):
    def __init__(self, input_channels: int, output_channels: int) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Conv2d(input_channels, output_channels, 3, padding=1),
            nn.GroupNorm(min(8, output_channels), output_channels),
            nn.SiLU(inplace=False),
            nn.Conv2d(output_channels, output_channels, 3, padding=1),
            nn.GroupNorm(min(8, output_channels), output_channels),
            nn.SiLU(inplace=False),
        )

    def forward(self, value: torch.Tensor) -> torch.Tensor:
        return self.net(value)


class Refiner(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        self.e1 = Block(4, 32)
        self.e2 = Block(32, 64)
        self.e3 = Block(64, 128)
        self.d2 = Block(128 + 64, 64)
        self.d1 = Block(64 + 32, 32)
        self.out = nn.Conv2d(32, 1, 1)

    def forward(self, image: torch.Tensor, base: torch.Tensor) -> torch.Tensor:
        value = torch.cat([image, base], dim=1)
        e1 = self.e1(value)
        e2 = self.e2(F.avg_pool2d(e1, 2))
        e3 = self.e3(F.avg_pool2d(e2, 2))
        u2 = F.interpolate(e3, size=e2.shape[-2:], mode="bilinear", align_corners=False)
        d2 = self.d2(torch.cat([u2, e2], dim=1))
        u1 = F.interpolate(d2, size=e1.shape[-2:], mode="bilinear", align_corners=False)
        d1 = self.d1(torch.cat([u1, e1], dim=1))
        return self.out(d1)


def collect_tensors(value: object, output: list[torch.Tensor]) -> None:
    if value is None:
        return
    if torch.is_tensor(value):
        output.append(value)
    elif isinstance(value, dict):
        for child in value.values():
            collect_tensors(child, output)
    elif isinstance(value, (list, tuple)):
        for child in value:
            collect_tensors(child, output)


def birefnet_mask(model: torch.nn.Module, image: torch.Tensor) -> torch.Tensor:
    outputs = model(image)
    tensors: list[torch.Tensor] = []
    collect_tensors(outputs, tensors)
    candidates: list[torch.Tensor] = []
    for tensor in tensors:
        if (
            tensor.ndim == 4
            and tensor.shape[0] == image.shape[0]
            and tensor.shape[1] == 1
            and min(tensor.shape[-2:]) > 8
        ):
            candidates.append(tensor)
        elif tensor.ndim == 3 and tensor.shape[0] == image.shape[0] and min(tensor.shape[-2:]) > 8:
            candidates.append(tensor)
    if not candidates:
        shapes = [tuple(tensor.shape) for tensor in tensors]
        raise RuntimeError(f"no mask tensor found; output shapes={shapes}")
    mask = candidates[-1]
    if mask.ndim == 3:
        mask = mask.unsqueeze(1)
    if mask.shape[-2:] != image.shape[-2:]:
        mask = F.interpolate(mask, size=image.shape[-2:], mode="bilinear", align_corners=False)
    return mask.float().sigmoid().clamp(0, 1)


def image_tensors(image: Image.Image, input_size: int) -> tuple[torch.Tensor, torch.Tensor]:
    resized = image.resize((input_size, input_size), Image.Resampling.BICUBIC)
    rgb = np.asarray(resized, dtype=np.float32) / 255.0
    normalized = (rgb - MEAN) / STD
    normalized_tensor = torch.from_numpy(normalized).permute(2, 0, 1).contiguous()
    rgb_tensor = torch.from_numpy(rgb).permute(2, 0, 1).contiguous()
    return normalized_tensor, rgb_tensor


def slug_for(path: Path, source_dir: Path) -> str:
    relative = path.relative_to(source_dir)
    if relative.parent.name == "单图":
        return f"single_{path.stem}"
    grid_names = {
        "1-完整4宫格": "grid_01_full_4",
        "2-4宫格留白边": "grid_02_gap_4",
        "3-2宫格留白边": "grid_03_gap_2",
        "4-完整2宫格": "grid_04_full_2",
    }
    return grid_names.get(path.stem, path.stem)


def fit_with_label(image: Image.Image, label: str, size: tuple[int, int]) -> Image.Image:
    label_height = 30
    canvas = Image.new("RGB", (size[0], size[1] + label_height), (244, 244, 244))
    fitted = ImageOps.contain(image.convert("RGB"), size, Image.Resampling.LANCZOS)
    offset = ((size[0] - fitted.width) // 2, label_height + (size[1] - fitted.height) // 2)
    canvas.paste(fitted, offset)
    ImageDraw.Draw(canvas).text((8, 8), label, fill=(0, 0, 0))
    return canvas


def make_qc_sheet(composites: dict[str, Image.Image], output_path: Path) -> None:
    tile_size = (560, 560)
    tiles = [fit_with_label(image, name, tile_size) for name, image in composites.items()]
    canvas = Image.new("RGB", (tile_size[0] * 2, (tile_size[1] + 30) * 2), (236, 236, 236))
    for index, tile in enumerate(tiles):
        x = (index % 2) * tile.width
        y = (index // 2) * tile.height
        canvas.paste(tile, (x, y))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, quality=94)


def alpha_metrics(alpha: Image.Image, original: Image.Image) -> dict[str, float]:
    alpha_array = np.asarray(alpha, dtype=np.float32) / 255.0
    rgb = np.asarray(original, dtype=np.uint8)
    transition = (alpha_array > 0.05) & (alpha_array < 0.95)
    near_white = (rgb >= 225).all(axis=2)
    transition_count = int(transition.sum())
    return {
        "alpha_mean": round(float(alpha_array.mean()), 6),
        "alpha_area_gt_0_5": round(float((alpha_array > 0.5).mean()), 6),
        "soft_transition_area": round(float(transition.mean()), 6),
        "near_white_in_transition": round(
            float((near_white & transition).sum() / max(transition_count, 1)),
            6,
        ),
    }


def process_image(
    input_path: Path,
    source_dir: Path,
    output_dir: Path,
    birefnet: torch.nn.Module,
    refiner: torch.nn.Module,
    device: torch.device,
    input_size: int,
) -> dict[str, object]:
    slug = slug_for(input_path, source_dir)
    original = ImageOps.exif_transpose(Image.open(input_path)).convert("RGB")
    normalized, rgb = image_tensors(original, input_size)
    normalized_batch = normalized.unsqueeze(0).to(device)
    rgb_batch = rgb.unsqueeze(0).to(device)
    if device.type == "cuda":
        normalized_batch = normalized_batch.half()
        torch.cuda.reset_peak_memory_stats(device)

    started = time.perf_counter()
    with torch.inference_mode():
        base = birefnet_mask(birefnet, normalized_batch)
        base_seconds = time.perf_counter() - started
        refine_started = time.perf_counter()
        refined = torch.sigmoid(refiner(rgb_batch, base.float()))[0, 0].clamp(0, 1)
        refine_seconds = time.perf_counter() - refine_started

    alpha_1024 = Image.fromarray(
        (refined.detach().cpu().numpy().clip(0, 1) * 255).round().astype(np.uint8),
        mode="L",
    )
    alpha = alpha_1024.resize(original.size, Image.Resampling.BILINEAR)
    alpha_dir = output_dir / "alpha"
    rgba_dir = output_dir / "rgba"
    alpha_dir.mkdir(parents=True, exist_ok=True)
    rgba_dir.mkdir(parents=True, exist_ok=True)
    alpha_1024.save(alpha_dir / f"{slug}_alpha_1024.png")
    alpha_path = alpha_dir / f"{slug}_alpha_full.png"
    alpha.save(alpha_path)

    rgba = original.convert("RGBA")
    rgba.putalpha(alpha)
    rgba_path = rgba_dir / f"{slug}_rgba.png"
    rgba.save(rgba_path, compress_level=6)

    composite_previews: dict[str, Image.Image] = {}
    for background_name, color in BACKGROUNDS.items():
        composite = Image.new("RGBA", original.size, color + (255,))
        composite.alpha_composite(rgba)
        composite_rgb = composite.convert("RGB")
        composite_dir = output_dir / "composites" / background_name
        composite_dir.mkdir(parents=True, exist_ok=True)
        composite_rgb.save(composite_dir / f"{slug}.jpg", quality=94, subsampling=0)
        composite_previews[background_name] = composite_rgb
    make_qc_sheet(composite_previews, output_dir / "qc" / f"{slug}_backgrounds.jpg")

    peak_memory = None
    if device.type == "cuda":
        peak_memory = round(torch.cuda.max_memory_allocated(device) / (1024 * 1024), 2)
    return {
        "slug": slug,
        "source": str(input_path.resolve()),
        "relative_source": str(input_path.relative_to(source_dir)),
        "size": list(original.size),
        "base_seconds": round(base_seconds, 4),
        "refiner_seconds": round(refine_seconds, 4),
        "total_seconds": round(base_seconds + refine_seconds, 4),
        "peak_memory_mb": peak_memory,
        "alpha": str(alpha_path.resolve()),
        "rgba": str(rgba_path.resolve()),
        "metrics": alpha_metrics(alpha, original),
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-dir", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--input-size", type=int, default=1024)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    input_paths = sorted(
        path
        for path in args.source_dir.rglob("*")
        if path.is_file() and path.suffix.lower() in {".jpg", ".jpeg", ".png"}
    )
    if not input_paths:
        raise FileNotFoundError(f"no images found under {args.source_dir}")

    torch.set_float32_matmul_precision("high")
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    args.output_dir.mkdir(parents=True, exist_ok=True)

    load_started = time.perf_counter()
    birefnet = AutoModelForImageSegmentation.from_pretrained(
        str(args.model_dir),
        trust_remote_code=True,
        local_files_only=True,
    ).to(device)
    birefnet.eval()
    if device.type == "cuda":
        birefnet.half()

    checkpoint = torch.load(args.checkpoint, map_location="cpu", weights_only=True)
    refiner = Refiner().to(device)
    weights = checkpoint["model"] if isinstance(checkpoint, dict) and "model" in checkpoint else checkpoint
    refiner.load_state_dict(weights)
    refiner.eval()
    model_load_seconds = time.perf_counter() - load_started

    rows: list[dict[str, object]] = []
    run_started = time.perf_counter()
    for index, input_path in enumerate(input_paths, start=1):
        print(
            json.dumps(
                {
                    "event": "start",
                    "index": index,
                    "count": len(input_paths),
                    "source": str(input_path),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
        row = process_image(
            input_path,
            args.source_dir,
            args.output_dir,
            birefnet,
            refiner,
            device,
            args.input_size,
        )
        rows.append(row)
        print(
            json.dumps(
                {
                    "event": "done",
                    "index": index,
                    "count": len(input_paths),
                    "slug": row["slug"],
                    "total_seconds": row["total_seconds"],
                    "peak_memory_mb": row["peak_memory_mb"],
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

    summary = {
        "ok": True,
        "device": str(device),
        "gpu": torch.cuda.get_device_name(0) if device.type == "cuda" else None,
        "torch": torch.__version__,
        "cuda_version": torch.version.cuda,
        "input_size": args.input_size,
        "source_dir": str(args.source_dir.resolve()),
        "model_dir": str(args.model_dir.resolve()),
        "checkpoint": str(args.checkpoint.resolve()),
        "model_load_seconds": round(model_load_seconds, 4),
        "run_seconds": round(time.perf_counter() - run_started, 4),
        "expected_images": len(input_paths),
        "processed_images": len(rows),
        "images": rows,
    }
    summary_path = args.output_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
