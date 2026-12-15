from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image, ImageDraw, ImageOps

from run_cutout_1_1_four_grid import (
    Refiner,
    birefnet_mask,
    checkerboard,
    fit_image,
    grid_boxes,
    image_tensors,
    save_l_mask,
)
from transformers import AutoModelForImageSegmentation


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--full-output-dir", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--input-size", type=int, default=1024)
    return parser.parse_args()


def rgba_preview(source: Image.Image, alpha: Image.Image) -> Image.Image:
    rgba = source.convert("RGBA")
    rgba.putalpha(alpha.resize(source.size, Image.Resampling.BILINEAR))
    background = checkerboard(source.size)
    background.paste(rgba, mask=rgba.getchannel("A"))
    return background


def binary_iou(left: np.ndarray, right: np.ndarray) -> float:
    left_bin = left >= 0.5
    right_bin = right >= 0.5
    intersection = np.logical_and(left_bin, right_bin).sum()
    union = np.logical_or(left_bin, right_bin).sum()
    return float(intersection / union) if union else 1.0


def make_compare_sheet(
    source: Image.Image,
    full_alpha: Image.Image,
    individual_alpha: Image.Image,
    path: Path,
) -> None:
    tile = (360, 360)
    label_height = 26
    full_rgba = rgba_preview(source, full_alpha)
    individual_rgba = rgba_preview(source, individual_alpha)
    diff = np.abs(
        np.asarray(full_alpha.resize(source.size), dtype=np.float32)
        - np.asarray(individual_alpha.resize(source.size), dtype=np.float32)
    ).astype(np.uint8)
    diff_image = Image.fromarray(diff, mode="L").convert("RGB")
    images = [source, full_rgba, individual_rgba, diff_image]
    labels = ["source", "full_then_crop", "individual", "alpha_abs_diff"]
    canvas = Image.new("RGB", (tile[0] * 4, tile[1] + label_height), (245, 245, 245))
    draw = ImageDraw.Draw(canvas)
    for index, (label, image) in enumerate(zip(labels, images)):
        x = index * tile[0]
        draw.text((x + 8, 5), label, fill=(0, 0, 0))
        canvas.paste(fit_image(image, tile, (255, 255, 255)), (x, label_height))
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path, quality=92)


def main() -> None:
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    use_half = device.type == "cuda"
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

    rows: list[dict[str, object]] = []
    input_paths = [
        args.input_dir / "01_gap.jpg",
        args.input_dir / "02_no_gap.jpg",
        args.input_dir / "03_empty_slot.jpg",
        args.input_dir / "04_full_grid.jpg",
    ]
    for input_path in input_paths:
        name = input_path.stem
        original = ImageOps.exif_transpose(Image.open(input_path)).convert("RGB")
        full_alpha_path = args.full_output_dir / f"{name}_cutout_1_1_full.png"
        full_alpha = Image.open(full_alpha_path).convert("L")
        for slot_name, box in grid_boxes(name, original):
            source_crop = original.crop(box)
            normalized, rgb01 = image_tensors(source_crop, args.input_size)
            normalized_batch = normalized.unsqueeze(0).to(device)
            rgb01_batch = rgb01.unsqueeze(0).to(device)
            if use_half:
                normalized_batch = normalized_batch.half()

            started = time.perf_counter()
            with torch.inference_mode():
                base = birefnet_mask(birefnet, normalized_batch)
                individual = torch.sigmoid(refiner(rgb01_batch, base.float()))[0, 0].clamp(0, 1)
            seconds = time.perf_counter() - started

            individual_alpha_1024 = save_l_mask(
                individual,
                args.output_dir / name / f"{name}_{slot_name}_individual_alpha_1024.png",
            )
            individual_alpha = individual_alpha_1024.resize(source_crop.size, Image.Resampling.BILINEAR)
            individual_alpha_path = args.output_dir / name / f"{name}_{slot_name}_individual_alpha.png"
            individual_alpha.save(individual_alpha_path)
            individual_rgba = source_crop.convert("RGBA")
            individual_rgba.putalpha(individual_alpha)
            individual_rgba_path = args.output_dir / name / f"{name}_{slot_name}_individual_rgba.png"
            individual_rgba.save(individual_rgba_path, compress_level=6)

            full_crop_alpha = full_alpha.crop(box)
            full_array = np.asarray(full_crop_alpha, dtype=np.float32) / 255.0
            individual_array = np.asarray(individual_alpha, dtype=np.float32) / 255.0
            mae = float(np.abs(full_array - individual_array).mean())
            row = {
                "name": name,
                "slot": slot_name,
                "box": list(box),
                "size": list(source_crop.size),
                "individual_seconds": round(seconds, 4),
                "alpha_mae_full_vs_individual": round(mae, 6),
                "alpha_iou_full_vs_individual": round(binary_iou(full_array, individual_array), 6),
                "full_rgba": str(
                    args.full_output_dir.parent / "grid_crops" / name / f"{name}_{slot_name}_rgba.png"
                ),
                "individual_rgba": str(individual_rgba_path),
            }
            rows.append(row)
            make_compare_sheet(
                source_crop,
                full_crop_alpha,
                individual_alpha,
                args.output_dir / name / f"{name}_{slot_name}_compare.jpg",
            )
            print({"event": "done", **row}, flush=True)

    summary = {
        "ok": True,
        "device": str(device),
        "gpu": torch.cuda.get_device_name(0) if device.type == "cuda" else None,
        "input_size": args.input_size,
        "model_load_seconds": round(model_load_seconds, 4),
        "calls": len(rows),
        "rows": rows,
        "mean_alpha_mae": round(float(np.mean([row["alpha_mae_full_vs_individual"] for row in rows])), 6),
        "mean_alpha_iou": round(float(np.mean([row["alpha_iou_full_vs_individual"] for row in rows])), 6),
    }
    (args.output_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
