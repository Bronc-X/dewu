from __future__ import annotations

import argparse
import csv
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


class Block(nn.Module):
    def __init__(self, a: int, b: int) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Conv2d(a, b, 3, padding=1),
            nn.GroupNorm(min(8, b), b),
            nn.SiLU(inplace=False),
            nn.Conv2d(b, b, 3, padding=1),
            nn.GroupNorm(min(8, b), b),
            nn.SiLU(inplace=False),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.net(x)


class Refiner(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        self.e1 = Block(4, 32)
        self.e2 = Block(32, 64)
        self.e3 = Block(64, 128)
        self.d2 = Block(128 + 64, 64)
        self.d1 = Block(64 + 32, 32)
        self.out = nn.Conv2d(32, 1, 1)

    def forward(self, img01: torch.Tensor, base: torch.Tensor) -> torch.Tensor:
        x = torch.cat([img01, base], dim=1)
        e1 = self.e1(x)
        e2 = self.e2(F.avg_pool2d(e1, 2))
        e3 = self.e3(F.avg_pool2d(e2, 2))
        u2 = F.interpolate(e3, size=e2.shape[-2:], mode="bilinear", align_corners=False)
        d2 = self.d2(torch.cat([u2, e2], dim=1))
        u1 = F.interpolate(d2, size=e1.shape[-2:], mode="bilinear", align_corners=False)
        d1 = self.d1(torch.cat([u1, e1], dim=1))
        return self.out(d1)


def collect_tensors(obj: object, out: list[torch.Tensor]) -> None:
    if obj is None:
        return
    if torch.is_tensor(obj):
        out.append(obj)
    elif isinstance(obj, dict):
        for value in obj.values():
            collect_tensors(value, out)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            collect_tensors(value, out)


def birefnet_mask(model: torch.nn.Module, image_tensor: torch.Tensor) -> torch.Tensor:
    outputs = model(image_tensor)
    tensors: list[torch.Tensor] = []
    collect_tensors(outputs, tensors)
    candidates: list[torch.Tensor] = []
    for tensor in tensors:
        if (
            tensor.ndim == 4
            and tensor.shape[0] == image_tensor.shape[0]
            and tensor.shape[1] == 1
            and min(tensor.shape[-2:]) > 8
        ):
            candidates.append(tensor)
        elif (
            tensor.ndim == 3
            and tensor.shape[0] == image_tensor.shape[0]
            and min(tensor.shape[-2:]) > 8
        ):
            candidates.append(tensor)
    if not candidates:
        shapes = [tuple(tensor.shape) for tensor in tensors]
        raise RuntimeError(f"no mask tensor found; output shapes={shapes}")
    mask = candidates[-1]
    if mask.ndim == 3:
        mask = mask.unsqueeze(1)
    if mask.shape[-2:] != image_tensor.shape[-2:]:
        mask = F.interpolate(mask, size=image_tensor.shape[-2:], mode="bilinear", align_corners=False)
    return mask.float().sigmoid().clamp(0, 1)


def image_tensors(image: Image.Image, size: int) -> tuple[torch.Tensor, torch.Tensor]:
    resized = image.resize((size, size), Image.Resampling.BICUBIC)
    rgb01 = np.asarray(resized, dtype=np.float32) / 255.0
    normalized = (rgb01 - MEAN) / STD
    normalized_t = torch.from_numpy(normalized).permute(2, 0, 1).contiguous()
    rgb01_t = torch.from_numpy(rgb01).permute(2, 0, 1).contiguous()
    return normalized_t, rgb01_t


def save_l_mask(mask: torch.Tensor, path: Path) -> Image.Image:
    array = (mask.detach().cpu().numpy().clip(0, 1) * 255).round().astype(np.uint8)
    image = Image.fromarray(array, mode="L")
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path)
    return image


def checkerboard(size: tuple[int, int], tile: int = 32) -> Image.Image:
    width, height = size
    canvas = Image.new("RGB", size, (238, 238, 238))
    draw = ImageDraw.Draw(canvas)
    for y in range(0, height, tile):
        for x in range(0, width, tile):
            if ((x // tile) + (y // tile)) % 2:
                draw.rectangle((x, y, min(x + tile, width), min(y + tile, height)), fill=(205, 205, 205))
    return canvas


def fit_image(image: Image.Image, size: tuple[int, int], fill: tuple[int, int, int]) -> Image.Image:
    result = Image.new("RGB", size, fill)
    fitted = ImageOps.contain(image.convert("RGB"), size, Image.Resampling.BILINEAR)
    offset = ((size[0] - fitted.width) // 2, (size[1] - fitted.height) // 2)
    result.paste(fitted, offset)
    return result


def make_qc(
    original: Image.Image,
    base_mask: Image.Image,
    refined_mask: Image.Image,
    rgba: Image.Image,
    path: Path,
) -> None:
    tile = (360, 360)
    label_height = 26
    labels = ["input", "birefnet_base", "cutout_1_1", "transparent"]
    transparent_preview = checkerboard(original.size)
    transparent_preview.paste(rgba.convert("RGBA"), mask=rgba.getchannel("A"))
    images = [original, base_mask, refined_mask, transparent_preview]
    canvas = Image.new("RGB", (tile[0] * 4, (tile[1] + label_height)), (245, 245, 245))
    draw = ImageDraw.Draw(canvas)
    for index, (label, image) in enumerate(zip(labels, images)):
        x = index * tile[0]
        draw.text((x + 8, 5), label, fill=(0, 0, 0))
        canvas.paste(fit_image(image, tile, (255, 255, 255)), (x, label_height))
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path, quality=92)


def white_runs(values: np.ndarray, threshold: float, min_length: int) -> list[tuple[int, int]]:
    indices = np.flatnonzero(values >= threshold)
    runs: list[tuple[int, int]] = []
    if len(indices) == 0:
        return runs
    start = previous = int(indices[0])
    for value in indices[1:]:
        value = int(value)
        if value != previous + 1:
            if previous + 1 - start >= min_length:
                runs.append((start, previous + 1))
            start = value
        previous = value
    if previous + 1 - start >= min_length:
        runs.append((start, previous + 1))
    return runs


def grid_boxes(name: str, image: Image.Image) -> list[tuple[str, tuple[int, int, int, int]]]:
    width, height = image.size
    if name == "01_gap":
        rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
        white = (rgb > 235).all(axis=2)
        col_runs = white_runs(white.mean(axis=0), threshold=0.95, min_length=5)
        row_runs = white_runs(white.mean(axis=1), threshold=0.95, min_length=5)
        if len(col_runs) < 3 or len(row_runs) < 2:
            raise RuntimeError(f"could not detect white separators for {name}: cols={col_runs}, rows={row_runs}")
        left_edge = col_runs[0][1]
        center_left, center_right = col_runs[1]
        right_edge = col_runs[-1][0]
        top_edge = row_runs[0][1]
        bottom_edge = row_runs[-1][0]
        return [
            ("left", (left_edge, top_edge, center_left, bottom_edge)),
            ("right", (center_right, top_edge, right_edge, bottom_edge)),
        ]

    if name == "02_no_gap":
        middle = width // 2
        return [
            ("left", (0, 0, middle, height)),
            ("right", (middle, 0, width, height)),
        ]

    middle_x = width // 2
    middle_y = height // 2
    return [
        ("top_left", (0, 0, middle_x, middle_y)),
        ("top_right", (middle_x, 0, width, middle_y)),
        ("bottom_left", (0, middle_y, middle_x, height)),
        ("bottom_right", (middle_x, middle_y, width, height)),
    ]


def occupancy(image: Image.Image) -> float:
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32)
    near_white = (rgb > 235).all(axis=2)
    return float(1.0 - near_white.mean())


def process_image(
    name: str,
    input_path: Path,
    full_dir: Path,
    crop_dir: Path,
    birefnet: torch.nn.Module,
    refiner: torch.nn.Module,
    device: torch.device,
    input_size: int,
    use_half: bool,
) -> dict[str, object]:
    original = ImageOps.exif_transpose(Image.open(input_path)).convert("RGB")
    normalized, rgb01 = image_tensors(original, input_size)
    normalized_batch = normalized.unsqueeze(0).to(device)
    rgb01_batch = rgb01.unsqueeze(0).to(device)
    if use_half:
        normalized_batch = normalized_batch.half()

    if device.type == "cuda":
        torch.cuda.reset_peak_memory_stats(device)
    started = time.perf_counter()
    with torch.inference_mode():
        base = birefnet_mask(birefnet, normalized_batch)
    base_seconds = time.perf_counter() - started

    base_for_refiner = base.float()
    started = time.perf_counter()
    with torch.inference_mode():
        refined = torch.sigmoid(refiner(rgb01_batch, base_for_refiner))[0, 0].clamp(0, 1)
    refiner_seconds = time.perf_counter() - started

    base_mask = save_l_mask(base[0, 0], full_dir / f"{name}_base_1024.png")
    refined_1024 = save_l_mask(refined, full_dir / f"{name}_cutout_1_1_1024.png")
    refined_full = refined_1024.resize(original.size, Image.Resampling.BILINEAR)
    refined_full.save(full_dir / f"{name}_cutout_1_1_full.png")
    rgba = original.convert("RGBA")
    rgba.putalpha(refined_full)
    full_rgba_path = full_dir / f"{name}_cutout_1_1_rgba.png"
    rgba.save(full_rgba_path, compress_level=6)
    make_qc(original, base_mask.resize(original.size), refined_full, rgba, full_dir / f"{name}_qc.jpg")

    boxes = grid_boxes(name, original)
    crop_rows: list[dict[str, object]] = []
    for slot_name, box in boxes:
        source_crop = original.crop(box)
        alpha_crop = refined_full.crop(box)
        crop_rgba = source_crop.convert("RGBA")
        crop_rgba.putalpha(alpha_crop)
        slot_dir = crop_dir / name
        slot_dir.mkdir(parents=True, exist_ok=True)
        source_path = slot_dir / f"{name}_{slot_name}_source.jpg"
        alpha_path = slot_dir / f"{name}_{slot_name}_alpha.png"
        crop_rgba_path = slot_dir / f"{name}_{slot_name}_rgba.png"
        source_crop.save(source_path, quality=95)
        alpha_crop.save(alpha_path)
        crop_rgba.save(crop_rgba_path, compress_level=6)
        crop_rows.append(
            {
                "slot": slot_name,
                "box": list(box),
                "source": str(source_path),
                "alpha": str(alpha_path),
                "rgba": str(crop_rgba_path),
                "size": list(source_crop.size),
                "occupancy": round(occupancy(source_crop), 6),
            }
        )

    peak_memory = None
    if device.type == "cuda":
        peak_memory = round(torch.cuda.max_memory_allocated(device) / (1024 * 1024), 2)
    return {
        "name": name,
        "input": str(input_path),
        "size": list(original.size),
        "base_seconds": round(base_seconds, 4),
        "refiner_seconds": round(refiner_seconds, 4),
        "total_seconds": round(base_seconds + refiner_seconds, 4),
        "peak_memory_mb": peak_memory,
        "rgba": str(full_rgba_path),
        "crops": crop_rows,
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--input-size", type=int, default=1024)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    torch.set_float32_matmul_precision("high")
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    use_half = device.type == "cuda"
    args.output_dir.mkdir(parents=True, exist_ok=True)
    full_dir = args.output_dir / "full_pass"
    crop_dir = args.output_dir / "grid_crops"
    full_dir.mkdir(parents=True, exist_ok=True)
    crop_dir.mkdir(parents=True, exist_ok=True)

    load_started = time.perf_counter()
    birefnet = AutoModelForImageSegmentation.from_pretrained(
        str(args.model_dir),
        trust_remote_code=True,
        local_files_only=True,
    ).to(device)
    birefnet.eval()
    if use_half:
        birefnet.half()

    checkpoint = torch.load(args.checkpoint, map_location="cpu", weights_only=True)
    refiner = Refiner().to(device)
    refiner.load_state_dict(checkpoint["model"] if isinstance(checkpoint, dict) and "model" in checkpoint else checkpoint)
    refiner.eval()
    model_load_seconds = time.perf_counter() - load_started

    input_paths = [
        args.input_dir / "01_gap.jpg",
        args.input_dir / "02_no_gap.jpg",
        args.input_dir / "03_empty_slot.jpg",
        args.input_dir / "04_full_grid.jpg",
    ]
    missing = [str(path) for path in input_paths if not path.exists()]
    if missing:
        raise FileNotFoundError(f"missing inputs: {missing}")

    rows: list[dict[str, object]] = []
    all_started = time.perf_counter()
    for input_path in input_paths:
        name = input_path.stem
        print({"event": "start", "name": name}, flush=True)
        row = process_image(
            name,
            input_path,
            full_dir,
            crop_dir,
            birefnet,
            refiner,
            device,
            args.input_size,
            use_half,
        )
        rows.append(row)
        print(
            {
                "event": "done",
                "name": name,
                "total_seconds": row["total_seconds"],
                "peak_memory_mb": row["peak_memory_mb"],
            },
            flush=True,
        )

    summary = {
        "ok": True,
        "device": str(device),
        "gpu": torch.cuda.get_device_name(0) if device.type == "cuda" else None,
        "input_size": args.input_size,
        "model_dir": str(args.model_dir.resolve()),
        "checkpoint": str(args.checkpoint.resolve()),
        "model_load_seconds": round(model_load_seconds, 4),
        "full_pass_seconds": round(time.perf_counter() - all_started, 4),
        "images": rows,
    }
    summary_path = args.output_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    csv_path = args.output_dir / "summary.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["name", "width", "height", "base_seconds", "refiner_seconds", "total_seconds", "peak_memory_mb"],
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "name": row["name"],
                    "width": row["size"][0],
                    "height": row["size"][1],
                    "base_seconds": row["base_seconds"],
                    "refiner_seconds": row["refiner_seconds"],
                    "total_seconds": row["total_seconds"],
                    "peak_memory_mb": row["peak_memory_mb"],
                }
            )
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
