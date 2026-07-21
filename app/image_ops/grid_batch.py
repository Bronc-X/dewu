from dataclasses import asdict, dataclass
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from app.image_ops.compose import add_contact_shadow, composite_foreground
from app.image_ops.despill import detect_screen_type_from_rgba
from app.image_ops.grounding import estimate_ground_contacts


SLOT_NAMES = ("top_left", "top_right", "bottom_left", "bottom_right")


@dataclass(frozen=True)
class GridLayout:
    boxes: tuple[tuple[int, int, int, int], ...]
    vertical_separator: tuple[int, int]
    horizontal_separator: tuple[int, int]
    has_gaps: bool


@dataclass(frozen=True)
class GridCell:
    slot: str
    box: tuple[int, int, int, int]
    occupied: bool
    alpha_coverage: float


def _runs(values: np.ndarray, threshold: float, min_length: int) -> list[tuple[int, int]]:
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


def _center_separator(
    values: np.ndarray,
    length: int,
    *,
    min_length: int,
) -> tuple[int, int] | None:
    center = length // 2
    candidates = [
        run
        for run in _runs(values, threshold=0.985, min_length=min_length)
        if length * 0.36 <= (run[0] + run[1]) / 2 <= length * 0.64
    ]
    if not candidates:
        return None
    return min(candidates, key=lambda run: abs((run[0] + run[1]) / 2 - center))


def detect_four_grid_layout(image: Image.Image) -> GridLayout:
    rgb = np.asarray(image.convert("RGB"), dtype=np.uint8)
    height, width = rgb.shape[:2]
    near_white = (rgb >= 248).all(axis=2)
    vertical = _center_separator(
        near_white.mean(axis=0),
        width,
        min_length=max(4, width // 500),
    )
    horizontal = _center_separator(
        near_white.mean(axis=1),
        height,
        min_length=max(4, height // 500),
    )
    has_gaps = vertical is not None and horizontal is not None
    if vertical is None:
        vertical = (width // 2, width // 2)
    if horizontal is None:
        horizontal = (height // 2, height // 2)

    center_left, center_right = vertical
    center_top, center_bottom = horizontal
    boxes = (
        (0, 0, center_left, center_top),
        (center_right, 0, width, center_top),
        (0, center_bottom, center_left, height),
        (center_right, center_bottom, width, height),
    )
    if any(right - left < 8 or bottom - top < 8 for left, top, right, bottom in boxes):
        raise ValueError("Detected four-grid cells are too small to process.")
    return GridLayout(
        boxes=boxes,
        vertical_separator=vertical,
        horizontal_separator=horizontal,
        has_gaps=has_gaps,
    )


def inspect_grid_cells(rgba: Image.Image, layout: GridLayout) -> tuple[GridCell, ...]:
    alpha = rgba.convert("RGBA").getchannel("A")
    cells: list[GridCell] = []
    for slot, box in zip(SLOT_NAMES, layout.boxes):
        cell_alpha = np.asarray(alpha.crop(box), dtype=np.float32) / 255.0
        coverage = float((cell_alpha > 0.05).mean())
        cells.append(
            GridCell(
                slot=slot,
                box=box,
                occupied=coverage >= 0.002,
                alpha_coverage=round(coverage, 6),
            )
        )
    return tuple(cells)


def split_four_grid_image(
    image_path: Path,
    output_dir: Path,
) -> tuple[list[Path], dict[str, object]]:
    image = Image.open(image_path).convert("RGB")
    layout = detect_four_grid_layout(image)
    output_dir.mkdir(parents=True, exist_ok=True)
    output_paths: list[Path] = []
    cells: list[dict[str, object]] = []
    for index, (slot, box) in enumerate(zip(SLOT_NAMES, layout.boxes), start=1):
        output_path = output_dir / f"{index:02d}_{slot}.png"
        image.crop(box).save(output_path)
        output_paths.append(output_path)
        cells.append(
            {
                "slot": slot,
                "box": box,
                "size": [box[2] - box[0], box[3] - box[1]],
                "output": str(output_path),
            }
        )

    summary = {
        "input": str(image_path),
        "input_size": list(image.size),
        "layout": asdict(layout),
        "cells": cells,
    }
    (output_dir / "split_summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return output_paths, summary


def _separator_alpha_ratio(alpha: Image.Image, layout: GridLayout) -> float:
    alpha_array = np.asarray(alpha.convert("L"), dtype=np.float32) / 255.0
    height, width = alpha_array.shape
    x0, x1 = layout.vertical_separator
    y0, y1 = layout.horizontal_separator
    bands = []
    if x1 > x0:
        bands.append(alpha_array[:, max(0, x0) : min(width, x1)])
    if y1 > y0:
        bands.append(alpha_array[max(0, y0) : min(height, y1), :])
    if not bands:
        return 0.0
    values = np.concatenate([band.reshape(-1) for band in bands])
    return float((values > 0.05).mean())


def _clear_separator_alpha(
    rgba: Image.Image,
    layout: GridLayout,
) -> tuple[Image.Image, int]:
    array = np.asarray(rgba.convert("RGBA"), dtype=np.uint8).copy()
    height, width = array.shape[:2]
    x0, x1 = layout.vertical_separator
    y0, y1 = layout.horizontal_separator
    before = array[:, :, 3].copy()
    if x1 > x0:
        array[:, max(0, x0) : min(width, x1), 3] = 0
    if y1 > y0:
        array[max(0, y0) : min(height, y1), :, 3] = 0
    cleared = int(((before > 0) & (array[:, :, 3] == 0)).sum())
    return Image.fromarray(array, mode="RGBA"), cleared


def _green_spill_score(rgba: np.ndarray) -> float:
    alpha = rgba[:, :, 3].astype(np.float32) / 255.0
    edge = (alpha > 0.04) & (alpha < 0.94)
    if edge.sum() < 20:
        return 0.0
    rgb = rgba[:, :, :3].astype(np.float32)
    residue = rgb[:, :, 1] - np.maximum(rgb[:, :, 0], rgb[:, :, 2])
    return float(np.maximum(residue[edge], 0).mean())


def _white_fringe_score(rgba: np.ndarray) -> float:
    rgb = rgba[:, :, :3].astype(np.float32) / 255.0
    alpha = rgba[:, :, 3].astype(np.float32) / 255.0
    low_alpha = (alpha > 0.02) & (alpha < 0.45)
    if low_alpha.sum() < 20:
        return 0.0
    brightness = rgb.mean(axis=2)
    channel_spread = rgb.max(axis=2) - rgb.min(axis=2)
    bright_neutral = (
        (brightness > 0.78)
        & (channel_spread < 0.13)
        & low_alpha
    )
    return float(bright_neutral.sum() / low_alpha.sum())


def _background_resolution_preflight(
    background_path: Path,
    target_size: tuple[int, int],
) -> dict[str, object]:
    with Image.open(background_path) as background:
        background_width, background_height = background.size
    target_width, target_height = target_size
    cover_scale = max(
        target_width / max(background_width, 1),
        target_height / max(background_height, 1),
    )
    upscale_factor = max(1.0, cover_scale)
    source_pixel_ratio = min(1.0, 1.0 / (upscale_factor * upscale_factor))

    risk_tags: list[str] = []
    if upscale_factor > 4.0:
        risk_tags.append("background_requires_extreme_upscale")
    elif upscale_factor > 3.0:
        risk_tags.append("background_requires_heavy_upscale")

    status = (
        "fail"
        if "background_requires_extreme_upscale" in risk_tags
        else ("review" if risk_tags else "pass")
    )
    return {
        "status": status,
        "risk_tags": risk_tags,
        "input_size": [background_width, background_height],
        "target_size": [target_width, target_height],
        "cover_scale": round(float(cover_scale), 4),
        "upscale_factor": round(float(upscale_factor), 4),
        "source_pixel_ratio": round(float(source_pixel_ratio), 6),
    }


def _cell_quality(
    *,
    source_rgba: Image.Image,
    final_path: Path,
    optical_metrics: dict[str, float | str],
) -> dict[str, object]:
    source = np.asarray(source_rgba.convert("RGBA"), dtype=np.uint8)
    final = np.asarray(Image.open(final_path).convert("RGB"), dtype=np.uint8)
    alpha = source[:, :, 3]
    core = alpha >= 250
    core_delta = np.abs(final.astype(np.int16) - source[:, :, :3].astype(np.int16))[core]
    analysis = estimate_ground_contacts(alpha)
    sharpness_target = max(float(optical_metrics["target_background_sharpness"]), 1.0)
    sharpness_ratio = float(optical_metrics["background_sharpness_after"]) / sharpness_target
    transition_ratio = float(((alpha > 8) & (alpha < 245)).mean())
    green_spill = _green_spill_score(source)
    normalized_rgb = source[:, :, :3].astype(np.float32) / 255.0
    normalized_alpha = alpha.astype(np.float32) / 255.0
    screen_type = detect_screen_type_from_rgba(normalized_rgb, normalized_alpha)
    white_fringe = _white_fringe_score(source)

    risk_tags: list[str] = []
    if int(core_delta.max(initial=0)) > 4:
        risk_tags.append("opaque_subject_changed")
    if not analysis.contacts:
        risk_tags.append("missing_ground_contact")
    if sharpness_ratio < 0.12:
        risk_tags.append("background_severely_too_soft")
    elif sharpness_ratio < 0.22:
        risk_tags.append("background_too_soft")
    if transition_ratio > 0.10:
        risk_tags.append("alpha_transition_too_wide")
    if green_spill > 8.0:
        risk_tags.append("edge_green_spill")
    if screen_type == "white" and white_fringe > 0.48:
        risk_tags.append("edge_white_fringe")

    fatal = {"opaque_subject_changed", "background_severely_too_soft"}
    status = "fail" if fatal.intersection(risk_tags) else ("review" if risk_tags else "pass")
    return {
        "status": status,
        "risk_tags": risk_tags,
        "opaque_core_mae": round(float(core_delta.mean()) if len(core_delta) else 0.0, 5),
        "opaque_core_max_abs_delta": int(core_delta.max(initial=0)),
        "contact_count": len(analysis.contacts),
        "contact_confidence": round(
            float(np.mean([contact.confidence for contact in analysis.contacts]))
            if analysis.contacts
            else 0.0,
            4,
        ),
        "alpha_transition_ratio": round(transition_ratio, 6),
        "screen_type": screen_type,
        "green_spill_score": round(green_spill, 4),
        "white_fringe_score": round(white_fringe, 4),
        "background_sharpness_ratio": round(sharpness_ratio, 4),
    }


def process_four_grid(
    rgba_path: Path,
    background_paths: list[Path],
    output_dir: Path,
    *,
    background_generation_calls: int = 4,
    background_source: str = "independent_images",
) -> dict[str, object]:
    if len(background_paths) != 4:
        raise ValueError("Four-grid processing requires exactly four background paths.")
    if background_generation_calls < 0:
        raise ValueError("Background generation calls cannot be negative.")
    source_rgba = Image.open(rgba_path).convert("RGBA")
    layout = detect_four_grid_layout(source_rgba)
    separator_alpha_before = _separator_alpha_ratio(source_rgba.getchannel("A"), layout)
    rgba, separator_pixels_cleared = _clear_separator_alpha(source_rgba, layout)
    output_dir.mkdir(parents=True, exist_ok=True)
    cleaned_input_path = output_dir / "cleaned_grid_rgba.png"
    rgba.save(cleaned_input_path)
    cells = inspect_grid_cells(rgba, layout)
    preview = Image.new("RGB", rgba.size, "white")
    results: list[dict[str, object]] = []

    for index, (cell, background_path) in enumerate(zip(cells, background_paths), start=1):
        cell_dir = output_dir / f"{index:02d}_{cell.slot}"
        cell_dir.mkdir(parents=True, exist_ok=True)
        source_rgba = rgba.crop(cell.box)
        source_path = cell_dir / "source_rgba.png"
        alpha_path = cell_dir / "alpha.png"
        source_rgba.save(source_path)
        source_rgba.getchannel("A").save(alpha_path)

        result: dict[str, object] = {
            **asdict(cell),
            "background": str(background_path),
        }
        if not cell.occupied:
            result.update({"status": "empty", "risk_tags": []})
            results.append(result)
            continue

        background_preflight = _background_resolution_preflight(
            background_path,
            source_rgba.size,
        )
        composite_path = cell_dir / "composite.png"
        matched_background_path = cell_dir / "matched_background.png"
        final_path = cell_dir / "final.png"
        optical_metrics = composite_foreground(
            source_path,
            background_path,
            composite_path,
            matched_background_path,
        )
        add_contact_shadow(composite_path, alpha_path, final_path)
        quality = _cell_quality(
            source_rgba=source_rgba,
            final_path=final_path,
            optical_metrics=optical_metrics,
        )
        quality["risk_tags"] = list(
            dict.fromkeys(
                [
                    *background_preflight["risk_tags"],
                    *quality["risk_tags"],
                ]
            )
        )
        if background_preflight["status"] == "fail":
            quality["status"] = "fail"
        elif background_preflight["status"] == "review" and quality["status"] == "pass":
            quality["status"] = "review"
        result.update(
            {
                **quality,
                "background_preflight": background_preflight,
                "optical_metrics": optical_metrics,
                "final": str(final_path),
            }
        )
        results.append(result)
        preview.paste(Image.open(final_path).convert("RGB"), cell.box[:2])

    separator_alpha_after = _separator_alpha_ratio(rgba.getchannel("A"), layout)
    repairs = (
        ["separator_alpha_cleared"]
        if separator_alpha_before > 0.002 and separator_pixels_cleared
        else []
    )
    batch_risks = (
        ["separator_alpha_contamination"]
        if separator_alpha_after > 0.002
        else []
    )
    preflight_risks = {
        risk
        for result in results
        for risk in result.get("background_preflight", {}).get("risk_tags", [])
    }
    if "background_requires_extreme_upscale" in preflight_risks:
        batch_risks.append("background_resolution_insufficient")
    elif "background_requires_heavy_upscale" in preflight_risks:
        batch_risks.append("background_resolution_requires_review")
    statuses = [str(result["status"]) for result in results if result["status"] != "empty"]
    batch_status = "fail" if "fail" in statuses else ("review" if "review" in statuses or batch_risks else "pass")
    preview_path = output_dir / "reassembled_preview.png"
    preview.save(preview_path)
    summary = {
        "input": str(rgba_path),
        "working_input": str(cleaned_input_path),
        "model_calls_before_split": 1,
        "background_generation_calls": background_generation_calls,
        "background_source": background_source,
        "model_call_accounting": {
            "cutout": 1,
            "background_generation": background_generation_calls,
            "total": 1 + background_generation_calls,
        },
        "layout": {
            **asdict(layout),
            "separator_alpha_ratio_before": round(separator_alpha_before, 6),
            "separator_alpha_ratio_after": round(separator_alpha_after, 6),
            "separator_alpha_pixels_cleared": separator_pixels_cleared,
        },
        "status": batch_status,
        "risk_tags": batch_risks,
        "repairs": repairs,
        "cells": results,
        "preview": str(preview_path),
    }
    (output_dir / "summary.json").write_text(
        json.dumps(summary, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return summary
