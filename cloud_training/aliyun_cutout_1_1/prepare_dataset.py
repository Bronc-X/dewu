from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import random
import shutil
import tarfile
import time
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps


SUPPORTED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
MANUAL_EXCLUDE_IDS = {
    "CUTOUT_000001",
    "CUTOUT_000002",
    "CUTOUT_000053",
    "CUTOUT_000054",
    "CUTOUT_000055",
}


@dataclass
class PreparedRow:
    id: str
    source_id: str
    index: int
    image: str
    mask: str
    base_mask: str
    screen_type: str
    screen_origin: str
    split: str
    status: str
    reason: str
    weight: float
    original_width: int
    original_height: int
    mask_width: int
    mask_height: int
    mask_min: int
    mask_max: int
    alpha_coverage: float
    border_r: float
    border_g: float
    border_b: float
    green_score: float


def _relative(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def _screen_metrics(image: Image.Image) -> dict[str, float | str]:
    preview = image.copy()
    preview.thumbnail((420, 420), Image.Resampling.BILINEAR)
    rgb = np.asarray(preview, dtype=np.float32)
    height, width, _ = rgb.shape
    border = max(8, round(min(height, width) * 0.08))
    border_pixels = np.concatenate(
        (
            rgb[:border, :, :].reshape(-1, 3),
            rgb[-border:, :, :].reshape(-1, 3),
            rgb[:, :border, :].reshape(-1, 3),
            rgb[:, -border:, :].reshape(-1, 3),
        ),
        axis=0,
    )

    red = rgb[..., 0]
    green = rgb[..., 1]
    blue = rgb[..., 2]
    green_excess = green - np.maximum(red, blue)
    green_like = (
        (green > 70)
        & (green_excess > 22)
        & (green > red * 1.10)
        & (green > blue * 1.08)
    )
    border_green_like = np.concatenate(
        (
            green_like[:border, :].reshape(-1),
            green_like[-border:, :].reshape(-1),
            green_like[:, :border].reshape(-1),
            green_like[:, -border:].reshape(-1),
        )
    )
    positive_excess = green_excess[green_like]
    mean_green_excess = (
        float(positive_excess.mean()) if positive_excess.size else 0.0
    )
    border_green_fraction = float(border_green_like.mean())
    full_green_fraction = float(green_like.mean())
    green_score = (
        border_green_fraction * 0.58
        + full_green_fraction * 0.32
        + min(mean_green_excess / 64.0, 1.0) * 0.10
    )

    screen = np.median(border_pixels, axis=0)
    screen_mean = float(screen.mean())
    screen_spread = float(screen.max() - screen.min())
    if (
        border_green_fraction >= 0.30
        and full_green_fraction >= 0.12
        and mean_green_excess >= 22.0
    ):
        screen_type = "green"
    elif screen_mean > 195.0 and screen_spread < 48.0:
        screen_type = "white"
    else:
        screen_type = "neutral"

    return {
        "screen_type": screen_type,
        "border_r": round(float(screen[0]), 3),
        "border_g": round(float(screen[1]), 3),
        "border_b": round(float(screen[2]), 3),
        "green_score": round(float(green_score), 6),
    }


def _real_row_worker(task: dict[str, object]) -> dict[str, object]:
    source_root = Path(str(task["source_root"]))
    output_root = Path(str(task["output_root"]))
    mask_path = Path(str(task["mask_path"]))
    size = int(task["size"])
    quality = int(task["quality"])
    sid = mask_path.stem
    index = int(sid.rsplit("_", 1)[-1])
    original_path = source_root / "originals" / f"{sid}.jpg"
    output_image = output_root / "data" / "images" / f"{sid}.jpg"
    output_mask = output_root / "data" / "masks" / f"{sid}.png"
    output_base = output_root / "data" / "base_masks" / f"{sid}.png"

    if not original_path.exists():
        return {
            "id": sid,
            "source_id": sid,
            "index": index,
            "status": "exclude",
            "reason": "missing_original",
        }

    with Image.open(mask_path) as raw_mask:
        mask = raw_mask.convert("L")
        mask_width, mask_height = mask.size
        mask_min, mask_max = mask.getextrema()
        coverage_preview = mask.resize(
            (128, 128),
            Image.Resampling.BILINEAR,
        )
        coverage = float(
            (np.asarray(coverage_preview, dtype=np.uint8) >= 128).mean()
        )

    reasons: list[str] = []
    if sid in MANUAL_EXCLUDE_IDS:
        reasons.append("manual_exclude_or_placeholder")
    if mask_min == mask_max:
        reasons.append(f"solid_mask_{mask_min}")
    if coverage < 0.002 or coverage > 0.998:
        reasons.append("invalid_alpha_coverage")

    with Image.open(original_path) as raw_original:
        original = ImageOps.exif_transpose(raw_original).convert("RGB")
        original_width, original_height = original.size
        screen = _screen_metrics(original)
        if not reasons:
            resized = original.resize(
                (size, size),
                Image.Resampling.BICUBIC,
            )
            output_image.parent.mkdir(parents=True, exist_ok=True)
            resized.save(
                output_image,
                format="JPEG",
                quality=quality,
                optimize=True,
                progressive=True,
                subsampling=2,
            )

    if not reasons:
        with Image.open(mask_path) as raw_mask:
            resized_mask = raw_mask.convert("L").resize(
                (size, size),
                Image.Resampling.BILINEAR,
            )
            output_mask.parent.mkdir(parents=True, exist_ok=True)
            resized_mask.save(output_mask, format="PNG", optimize=True)

    if reasons:
        return {
            "id": sid,
            "source_id": sid,
            "index": index,
            "image": "",
            "mask": "",
            "base_mask": "",
            "screen_type": str(screen["screen_type"]),
            "screen_origin": "real",
            "split": "none",
            "status": "exclude",
            "reason": ";".join(reasons),
            "weight": 0.0,
            "original_width": original_width,
            "original_height": original_height,
            "mask_width": mask_width,
            "mask_height": mask_height,
            "mask_min": mask_min,
            "mask_max": mask_max,
            "alpha_coverage": round(coverage, 6),
            "border_r": screen["border_r"],
            "border_g": screen["border_g"],
            "border_b": screen["border_b"],
            "green_score": screen["green_score"],
        }

    weights = {"green": 8.0, "white": 1.0, "neutral": 0.25}
    return {
        "id": sid,
        "source_id": sid,
        "index": index,
        "image": _relative(output_image, output_root),
        "mask": _relative(output_mask, output_root),
        "base_mask": _relative(output_base, output_root),
        "screen_type": str(screen["screen_type"]),
        "screen_origin": "real",
        "split": "",
        "status": "train",
        "reason": "",
        "weight": weights[str(screen["screen_type"])],
        "original_width": original_width,
        "original_height": original_height,
        "mask_width": mask_width,
        "mask_height": mask_height,
        "mask_min": mask_min,
        "mask_max": mask_max,
        "alpha_coverage": round(coverage, 6),
        "border_r": screen["border_r"],
        "border_g": screen["border_g"],
        "border_b": screen["border_b"],
        "green_score": screen["green_score"],
    }


def _assign_stratified_splits(
    rows: list[dict[str, object]],
    val_ratio: float,
    seed: int,
) -> None:
    grouped: dict[str, list[dict[str, object]]] = defaultdict(list)
    for row in rows:
        if row["status"] == "train":
            grouped[str(row["screen_type"])].append(row)

    for screen_type, group in grouped.items():
        rng = random.Random(f"{seed}:{screen_type}")
        rng.shuffle(group)
        val_count = max(1, int(round(len(group) * val_ratio)))
        if len(group) >= 4:
            val_count = max(2, val_count)
        val_count = min(val_count, max(1, len(group) - 1))
        val_ids = {str(row["id"]) for row in group[:val_count]}
        for row in group:
            row["split"] = "val" if str(row["id"]) in val_ids else "train"


def _green_background(
    size: int,
    rng: np.random.Generator,
) -> np.ndarray:
    palette = np.array(
        [
            [35, 170, 45],
            [48, 190, 58],
            [65, 205, 72],
            [42, 150, 55],
            [70, 180, 62],
        ],
        dtype=np.float32,
    )
    base = palette[int(rng.integers(0, len(palette)))]
    y, x = np.mgrid[0:size, 0:size].astype(np.float32)
    x = x / max(size - 1, 1)
    y = y / max(size - 1, 1)
    linear = (
        (x - 0.5) * float(rng.uniform(-30.0, 30.0))
        + (y - 0.5) * float(rng.uniform(-34.0, 34.0))
    )
    folds = (
        np.sin(x * float(rng.uniform(3.0, 7.0)) * math.pi)
        * float(rng.uniform(1.0, 7.0))
    )
    vignette = (
        ((x - 0.5) ** 2 + (y - 0.5) ** 2)
        * float(rng.uniform(-12.0, 8.0))
    )
    field = base[None, None, :] + linear[..., None] + folds[..., None] + vignette[..., None]
    noise = rng.normal(0.0, float(rng.uniform(0.8, 2.8)), field.shape)
    return np.clip(field + noise, 0.0, 255.0).astype(np.uint8)


def _synthetic_green_worker(task: dict[str, object]) -> dict[str, object]:
    cutout_path = Path(str(task["cutout_path"]))
    output_root = Path(str(task["output_root"]))
    output_path = Path(str(task["output_path"]))
    mask_relative = str(task["mask_relative"])
    base_relative = str(task["base_relative"])
    size = int(task["size"])
    quality = int(task["quality"])
    seed = int(task["seed"])

    with Image.open(cutout_path) as raw_cutout:
        cutout = raw_cutout.convert("RGBA").resize(
            (size, size),
            Image.Resampling.LANCZOS,
        )
    rgba = np.asarray(cutout, dtype=np.uint8)
    foreground = rgba[..., :3].astype(np.float32)
    alpha = rgba[..., 3:4].astype(np.float32) / 255.0
    rng = np.random.default_rng(seed)
    background = _green_background(size, rng).astype(np.float32)
    composite = np.clip(
        foreground * alpha + background * (1.0 - alpha),
        0.0,
        255.0,
    ).astype(np.uint8)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(composite, mode="RGB").save(
        output_path,
        format="JPEG",
        quality=quality,
        optimize=True,
        progressive=True,
        subsampling=2,
    )

    return {
        "id": str(task["id"]),
        "source_id": str(task["source_id"]),
        "index": int(task["index"]),
        "image": _relative(output_path, output_root),
        "mask": mask_relative,
        "base_mask": base_relative,
        "screen_type": "green",
        "screen_origin": "synthetic",
        "split": str(task["split"]),
        "status": "train",
        "reason": "synthetic_green_from_photoroom_rgba",
        "weight": 2.0,
        "original_width": size,
        "original_height": size,
        "mask_width": size,
        "mask_height": size,
        "mask_min": 0,
        "mask_max": 255,
        "alpha_coverage": float(task["alpha_coverage"]),
        "border_r": 48.0,
        "border_g": 180.0,
        "border_b": 58.0,
        "green_score": 1.0,
    }


def _synthetic_tasks(
    real_rows: list[dict[str, object]],
    source_root: Path,
    output_root: Path,
    count: int,
    val_count: int,
    size: int,
    quality: int,
    seed: int,
) -> list[dict[str, object]]:
    by_split: dict[str, list[dict[str, object]]] = defaultdict(list)
    for row in real_rows:
        if row["status"] != "train":
            continue
        cutout = source_root / "photoroom_cutouts" / f"{row['id']}.png"
        if cutout.exists():
            by_split[str(row["split"])].append(row)

    tasks: list[dict[str, object]] = []
    specs = (("train", count), ("val", val_count))
    for split, requested in specs:
        candidates = by_split[split]
        if not candidates or requested <= 0:
            continue
        rng = random.Random(f"{seed}:synthetic:{split}")
        rng.shuffle(candidates)
        for ordinal in range(requested):
            source = candidates[ordinal % len(candidates)]
            if ordinal > 0 and ordinal % len(candidates) == 0:
                rng.shuffle(candidates)
            source_id = str(source["id"])
            synthetic_id = f"{source_id}_GREEN_SYN_{ordinal + 1:04d}"
            output_path = (
                output_root
                / "data"
                / "images"
                / "synthetic_green"
                / f"{synthetic_id}.jpg"
            )
            base_path = (
                output_root
                / "data"
                / "base_masks"
                / "synthetic_green"
                / f"{synthetic_id}.png"
            )
            tasks.append(
                {
                    "id": synthetic_id,
                    "source_id": source_id,
                    "index": int(source["index"]),
                    "cutout_path": str(
                        source_root / "photoroom_cutouts" / f"{source_id}.png"
                    ),
                    "output_root": str(output_root),
                    "output_path": str(output_path),
                    "mask_relative": str(source["mask"]),
                    "base_relative": _relative(base_path, output_root),
                    "split": split,
                    "size": size,
                    "quality": quality,
                    "seed": seed + ordinal + (0 if split == "train" else 100_000),
                    "alpha_coverage": float(source["alpha_coverage"]),
                }
            )
    return tasks


def _extract_existing_caches(
    cache_tar: Path | None,
    output_root: Path,
    real_ids: set[str],
) -> dict[str, int]:
    if cache_tar is None:
        return {"found": 0, "extracted": 0}
    if not cache_tar.exists():
        raise FileNotFoundError(f"cache tar not found: {cache_tar}")

    target_dir = output_root / "data" / "base_masks"
    target_dir.mkdir(parents=True, exist_ok=True)
    found = extracted = 0
    with tarfile.open(cache_tar, "r:*") as archive:
        for member in archive:
            path = Path(member.name)
            if (
                not member.isfile()
                or ".birefnet_cache_1024" not in path.parts
                or path.suffix.lower() != ".png"
                or path.stem not in real_ids
            ):
                continue
            found += 1
            target = target_dir / f"{path.stem}.png"
            if target.exists() and target.stat().st_size > 0:
                continue
            source = archive.extractfile(member)
            if source is None:
                continue
            with source, target.open("wb") as destination:
                shutil.copyfileobj(source, destination)
            extracted += 1
    return {"found": found, "extracted": extracted}


def _write_manifest(rows: list[dict[str, object]], path: Path) -> None:
    fields = [field.name for field in PreparedRow.__dataclass_fields__.values()]
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            normalized = asdict(PreparedRow(**{field: row.get(field, "") for field in fields}))
            writer.writerow(normalized)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Prepare the compact Cutout 1.1 Alibaba DSW training dataset."
    )
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--cache-tar", type=Path)
    parser.add_argument("--size", type=int, default=1024)
    parser.add_argument("--jpeg-quality", type=int, default=90)
    parser.add_argument("--workers", type=int, default=max(1, min(8, os.cpu_count() or 1)))
    parser.add_argument("--val-ratio", type=float, default=0.10)
    parser.add_argument("--synthetic-green-count", type=int, default=600)
    parser.add_argument("--synthetic-green-val-count", type=int, default=64)
    parser.add_argument("--seed", type=int, default=20260811)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    started = time.time()
    source_root = args.source_root.resolve()
    output_root = args.output_root.resolve()
    mask_dir = source_root / "gt_masks"
    if not mask_dir.is_dir():
        raise FileNotFoundError(f"gt_masks directory not found: {mask_dir}")
    if not (source_root / "originals").is_dir():
        raise FileNotFoundError(f"originals directory not found: {source_root / 'originals'}")

    output_root.mkdir(parents=True, exist_ok=True)
    masks = sorted(
        path
        for path in mask_dir.iterdir()
        if path.is_file() and path.suffix.lower() in SUPPORTED_IMAGE_SUFFIXES
    )
    tasks = [
        {
            "source_root": str(source_root),
            "output_root": str(output_root),
            "mask_path": str(path),
            "size": args.size,
            "quality": args.jpeg_quality,
        }
        for path in masks
    ]
    print(
        json.dumps(
            {
                "stage": "prepare_real_pairs",
                "pairs": len(tasks),
                "workers": args.workers,
                "output_root": str(output_root),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    with ProcessPoolExecutor(max_workers=args.workers) as executor:
        real_rows = list(executor.map(_real_row_worker, tasks, chunksize=4))
    real_rows.sort(key=lambda row: int(row["index"]))
    _assign_stratified_splits(real_rows, args.val_ratio, args.seed)

    synthetic = _synthetic_tasks(
        real_rows,
        source_root,
        output_root,
        args.synthetic_green_count,
        args.synthetic_green_val_count,
        args.size,
        args.jpeg_quality,
        args.seed,
    )
    print(
        json.dumps(
            {
                "stage": "prepare_synthetic_green",
                "pairs": len(synthetic),
                "workers": args.workers,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    with ProcessPoolExecutor(max_workers=args.workers) as executor:
        synthetic_rows = list(
            executor.map(_synthetic_green_worker, synthetic, chunksize=2)
        )

    valid_real_ids = {
        str(row["id"]) for row in real_rows if row["status"] == "train"
    }
    cache_stats = _extract_existing_caches(
        args.cache_tar.resolve() if args.cache_tar else None,
        output_root,
        valid_real_ids,
    )

    rows = real_rows + synthetic_rows
    rows.sort(
        key=lambda row: (
            int(row["index"]),
            0 if row.get("screen_origin", "real") == "real" else 1,
            str(row["id"]),
        )
    )
    manifest_path = output_root / "data" / "manifest.csv"
    _write_manifest(rows, manifest_path)

    status_counts = Counter(str(row["status"]) for row in rows)
    screen_counts = Counter(
        f"{row['screen_type']}:{row['screen_origin']}"
        for row in rows
        if row["status"] == "train"
    )
    split_counts = Counter(
        f"{row['split']}:{row['screen_type']}:{row['screen_origin']}"
        for row in rows
        if row["status"] == "train"
    )
    excluded = [
        {"id": row["id"], "reason": row["reason"]}
        for row in rows
        if row["status"] == "exclude"
    ]
    missing_cache = sum(
        1
        for row in rows
        if row["status"] == "train"
        and not (output_root / str(row["base_mask"])).exists()
    )
    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "source_root": str(source_root),
        "output_root": str(output_root),
        "input_mask_count": len(masks),
        "row_count": len(rows),
        "status_counts": dict(status_counts),
        "screen_counts": dict(screen_counts),
        "split_counts": dict(split_counts),
        "excluded": excluded,
        "cache": {
            **cache_stats,
            "missing_after_extract": missing_cache,
        },
        "image_size": args.size,
        "synthetic_green": {
            "train_requested": args.synthetic_green_count,
            "val_requested": args.synthetic_green_val_count,
            "generated": len(synthetic_rows),
        },
        "manifest": str(manifest_path),
        "manifest_sha256": _sha256(manifest_path),
        "elapsed_seconds": round(time.time() - started, 2),
    }
    summary_path = output_root / "data" / "dataset_summary.json"
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
