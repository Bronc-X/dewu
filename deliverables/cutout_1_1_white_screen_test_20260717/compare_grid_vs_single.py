from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps


GRID_SLUGS = (
    "grid_01_full_4",
    "grid_02_gap_4",
    "grid_03_gap_2",
    "grid_04_full_2",
)


def white_runs(values: np.ndarray, threshold: float = 0.985, min_length: int = 4) -> list[tuple[int, int]]:
    indices = np.flatnonzero(values >= threshold)
    if not len(indices):
        return []
    runs: list[tuple[int, int]] = []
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


def grid_boxes(slug: str, image: Image.Image) -> list[tuple[int, int, int, int]]:
    width, height = image.size
    if slug == "grid_01_full_4":
        return [
            (0, 0, width // 2, height // 2),
            (width // 2, 0, width, height // 2),
            (0, height // 2, width // 2, height),
            (width // 2, height // 2, width, height),
        ]
    if slug == "grid_04_full_2":
        return [(0, 0, width // 2, height), (width // 2, 0, width, height)]

    rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
    pure_white = (rgb >= 250).all(axis=2)
    column_runs = white_runs(pure_white.mean(axis=0))
    center_columns = [run for run in column_runs if run[0] < width // 2 < run[1]]
    if not center_columns:
        center_columns = sorted(
            column_runs,
            key=lambda run: abs((run[0] + run[1]) / 2 - width / 2),
        )[:1]
    if not center_columns:
        raise RuntimeError(f"no vertical separator found for {slug}")
    center_left, center_right = center_columns[0]

    if slug == "grid_03_gap_2":
        return [(0, 0, center_left, height), (center_right, 0, width, height)]

    row_runs = white_runs(pure_white.mean(axis=1))
    center_rows = [run for run in row_runs if run[0] < height // 2 < run[1]]
    if not center_rows:
        center_rows = sorted(
            row_runs,
            key=lambda run: abs((run[0] + run[1]) / 2 - height / 2),
        )[:1]
    if not center_rows:
        raise RuntimeError(f"no horizontal separator found for {slug}")
    center_top, center_bottom = center_rows[0]
    return [
        (0, 0, center_left, center_top),
        (center_right, 0, width, center_top),
        (0, center_bottom, center_left, height),
        (center_right, center_bottom, width, height),
    ]


def fit_array(image: Image.Image, size: tuple[int, int], mode: str) -> np.ndarray:
    resampling = Image.Resampling.LANCZOS if mode == "RGB" else Image.Resampling.BILINEAR
    fitted = ImageOps.fit(image.convert(mode), size, resampling)
    return np.asarray(fitted, dtype=np.float32)


def matching_mse(cell: Image.Image, single: Image.Image) -> float:
    cell_array = fit_array(cell, (192, 288), "RGB") / 255.0
    single_array = fit_array(single, (192, 288), "RGB") / 255.0
    return float(np.mean((cell_array - single_array) ** 2))


def comparison_size(image: Image.Image, max_side: int) -> tuple[int, int]:
    scale = max_side / max(image.size)
    return max(1, round(image.width * scale)), max(1, round(image.height * scale))


def align_single_to_cell(
    source_cell: Image.Image,
    single_source: Image.Image,
    single_alpha: Image.Image,
    size: tuple[int, int],
    should_align: bool,
) -> tuple[Image.Image, Image.Image, list[list[float]], float]:
    cell_array = np.asarray(
        source_cell.resize(size, Image.Resampling.LANCZOS),
        dtype=np.uint8,
    )
    single_array = np.asarray(
        single_source.resize(size, Image.Resampling.LANCZOS),
        dtype=np.uint8,
    )
    single_alpha_array = np.asarray(
        single_alpha.resize(size, Image.Resampling.BILINEAR),
        dtype=np.uint8,
    )
    warp = np.eye(2, 3, dtype=np.float32)
    if should_align:
        cell_gray = cv2.cvtColor(cell_array, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
        single_gray = cv2.cvtColor(single_array, cv2.COLOR_RGB2GRAY).astype(np.float32) / 255.0
        cell_feature = cv2.GaussianBlur(1.0 - cell_gray, (0, 0), sigmaX=1.2)
        single_feature = cv2.GaussianBlur(1.0 - single_gray, (0, 0), sigmaX=1.2)
        criteria = (
            cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT,
            160,
            1e-6,
        )
        try:
            cv2.findTransformECC(
                cell_feature,
                single_feature,
                warp,
                cv2.MOTION_AFFINE,
                criteria,
                None,
                5,
            )
        except cv2.error:
            warp = np.eye(2, 3, dtype=np.float32)

    border_rgb = np.median(
        np.concatenate(
            (
                cell_array[:8, :, :].reshape(-1, 3),
                cell_array[-8:, :, :].reshape(-1, 3),
                cell_array[:, :8, :].reshape(-1, 3),
                cell_array[:, -8:, :].reshape(-1, 3),
            ),
            axis=0,
        ),
        axis=0,
    )
    aligned_source = cv2.warpAffine(
        single_array,
        warp,
        size,
        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=tuple(float(value) for value in border_rgb),
    )
    aligned_alpha = cv2.warpAffine(
        single_alpha_array,
        warp,
        size,
        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    aligned_mse = float(
        np.mean(
            (
                cell_array.astype(np.float32) / 255.0
                - aligned_source.astype(np.float32) / 255.0
            )
            ** 2
        )
    )
    return (
        Image.fromarray(aligned_source, "RGB"),
        Image.fromarray(aligned_alpha, "L"),
        [[round(float(value), 7) for value in row] for row in warp.tolist()],
        aligned_mse,
    )


def boundary_f1(grid_alpha: np.ndarray, single_alpha: np.ndarray, tolerance: int = 3) -> float:
    kernel = np.ones((3, 3), dtype=np.uint8)
    grid_hard = (grid_alpha >= 0.5).astype(np.uint8)
    single_hard = (single_alpha >= 0.5).astype(np.uint8)
    grid_boundary = cv2.morphologyEx(grid_hard, cv2.MORPH_GRADIENT, kernel) > 0
    single_boundary = cv2.morphologyEx(single_hard, cv2.MORPH_GRADIENT, kernel) > 0
    if not bool(grid_boundary.any()) or not bool(single_boundary.any()):
        return 0.0
    distance_to_single = cv2.distanceTransform((~single_boundary).astype(np.uint8), cv2.DIST_L2, 5)
    distance_to_grid = cv2.distanceTransform((~grid_boundary).astype(np.uint8), cv2.DIST_L2, 5)
    precision = float((distance_to_single[grid_boundary] <= tolerance).mean())
    recall = float((distance_to_grid[single_boundary] <= tolerance).mean())
    return 2.0 * precision * recall / max(precision + recall, 1e-6)


def alpha_metrics(grid_alpha: np.ndarray, single_alpha: np.ndarray) -> dict[str, float]:
    grid_hard = grid_alpha >= 0.5
    single_hard = single_alpha >= 0.5
    intersection = float((grid_hard & single_hard).sum())
    union = float((grid_hard | single_hard).sum())
    single_area = float(single_alpha.sum())
    return {
        "alpha_mae": round(float(np.abs(grid_alpha - single_alpha).mean()), 6),
        "iou_0_5": round(intersection / max(union, 1.0), 6),
        "alpha_area_ratio": round(float(grid_alpha.sum()) / max(single_area, 1e-6), 6),
        "boundary_f1_tolerance_3": round(boundary_f1(grid_alpha, single_alpha), 6),
        "grid_soft_transition_area": round(float(((grid_alpha > 0.05) & (grid_alpha < 0.95)).mean()), 6),
        "single_soft_transition_area": round(
            float(((single_alpha > 0.05) & (single_alpha < 0.95)).mean()),
            6,
        ),
    }


def solid_composite(rgb: Image.Image, alpha: Image.Image, color: tuple[int, int, int]) -> Image.Image:
    rgba = rgb.convert("RGBA")
    rgba.putalpha(alpha)
    background = Image.new("RGBA", rgb.size, color + (255,))
    background.alpha_composite(rgba)
    return background.convert("RGB")


def make_visual(
    source_cell: Image.Image,
    grid_alpha: Image.Image,
    single_source: Image.Image,
    single_alpha: Image.Image,
    output_path: Path,
) -> None:
    size = comparison_size(source_cell, 1024)
    source_cell = source_cell.resize(size, Image.Resampling.LANCZOS)
    grid_alpha = grid_alpha.resize(size, Image.Resampling.BILINEAR)
    single_source = single_source.resize(size, Image.Resampling.LANCZOS)
    single_alpha = single_alpha.resize(size, Image.Resampling.BILINEAR)
    difference = Image.fromarray(
        np.abs(
            np.asarray(grid_alpha, dtype=np.int16)
            - np.asarray(single_alpha, dtype=np.int16)
        ).astype(np.uint8),
        "L",
    )
    images = {
        "grid cell source": source_cell,
        "grid alpha": grid_alpha,
        "single alpha": single_alpha,
        "alpha absolute diff": difference,
        "grid on black": solid_composite(source_cell, grid_alpha, (0, 0, 0)),
        "single on black": solid_composite(single_source, single_alpha, (0, 0, 0)),
    }
    tile = (420, 420)
    label_height = 28
    canvas = Image.new("RGB", (tile[0] * 3, (tile[1] + label_height) * 2), (230, 230, 230))
    draw = ImageDraw.Draw(canvas)
    for index, (label, image) in enumerate(images.items()):
        fitted = ImageOps.contain(image.convert("RGB"), tile, Image.Resampling.LANCZOS)
        x = (index % 3) * tile[0] + (tile[0] - fitted.width) // 2
        y = (index // 3) * (tile[1] + label_height) + label_height + (tile[1] - fitted.height) // 2
        canvas.paste(fitted, (x, y))
        draw.text(
            ((index % 3) * tile[0] + 8, (index // 3) * (tile[1] + label_height) + 7),
            label,
            fill=(0, 0, 0),
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, quality=94, subsampling=0)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline-summary", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--max-side", type=int, default=1024)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    summary = json.loads(args.baseline_summary.read_text(encoding="utf-8"))
    rows = {row["slug"]: row for row in summary["images"]}
    single_slugs = sorted(slug for slug in rows if slug.startswith("single_"))
    single_sources = {
        slug: ImageOps.exif_transpose(Image.open(rows[slug]["source"])).convert("RGB")
        for slug in single_slugs
    }
    single_alphas = {
        slug: Image.open(rows[slug]["alpha"]).convert("L")
        for slug in single_slugs
    }

    results: list[dict[str, object]] = []
    for grid_slug in GRID_SLUGS:
        grid_source = ImageOps.exif_transpose(Image.open(rows[grid_slug]["source"])).convert("RGB")
        grid_alpha = Image.open(rows[grid_slug]["alpha"]).convert("L")
        for slot, box in enumerate(grid_boxes(grid_slug, grid_source), start=1):
            source_cell = grid_source.crop(box)
            alpha_cell = grid_alpha.crop(box)
            matches = sorted(
                (
                    matching_mse(source_cell, single_sources[single_slug]),
                    single_slug,
                )
                for single_slug in single_slugs
            )
            match_mse, matched_slug = matches[0]
            size = comparison_size(source_cell, args.max_side)
            aligned_source, aligned_alpha, warp, aligned_source_mse = align_single_to_cell(
                source_cell,
                single_sources[matched_slug],
                single_alphas[matched_slug],
                size,
                should_align=match_mse > 0.0006,
            )
            grid_array = np.asarray(
                alpha_cell.resize(size, Image.Resampling.BILINEAR),
                dtype=np.float32,
            ) / 255.0
            single_array = np.asarray(
                aligned_alpha,
                dtype=np.float32,
            ) / 255.0
            row = {
                "grid": grid_slug,
                "slot": slot,
                "box": list(box),
                "matched_single": matched_slug,
                "source_match_mse": round(match_mse, 8),
                "aligned_source_mse": round(aligned_source_mse, 8),
                "alignment_applied": match_mse > 0.0006,
                "alignment_warp": warp,
                "comparison_size": list(size),
                "metrics": alpha_metrics(grid_array, single_array),
            }
            results.append(row)
            make_visual(
                source_cell,
                alpha_cell,
                aligned_source,
                aligned_alpha,
                args.output_dir / "visuals" / f"{grid_slug}_slot_{slot}_{matched_slug}.jpg",
            )

    by_grid: dict[str, dict[str, float]] = {}
    for grid_slug in GRID_SLUGS:
        rows_for_grid = [row for row in results if row["grid"] == grid_slug]
        by_grid[grid_slug] = {}
        for metric_name in (
            "alpha_mae",
            "iou_0_5",
            "alpha_area_ratio",
            "boundary_f1_tolerance_3",
            "grid_soft_transition_area",
            "single_soft_transition_area",
        ):
            by_grid[grid_slug][metric_name] = round(
                float(np.mean([float(row["metrics"][metric_name]) for row in rows_for_grid])),
                6,
            )

    output = {
        "ok": True,
        "baseline_summary": str(args.baseline_summary.resolve()),
        "comparison_max_side": args.max_side,
        "comparisons": results,
        "aggregate_by_grid": by_grid,
    }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "summary.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(output, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
