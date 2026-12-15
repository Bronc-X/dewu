from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Sequence

import cv2
import numpy as np
from PIL import Image, ImageDraw

from app.image_ops.common import save_png
from app.image_ops.compose import add_contact_shadow, composite_foreground
from app.image_ops.composite_qa import evaluate_external_composite
from app.image_ops.despill import restore_screen_edges


def _input_id(path: Path) -> str:
    return path.stem


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _opaque_core_mask(alpha: np.ndarray) -> np.ndarray:
    near_opaque = alpha >= 250
    distance = cv2.distanceTransform(near_opaque.astype(np.uint8), cv2.DIST_L2, 5)
    return near_opaque & (distance >= 12.0)


def _preserve_opaque_rgb(
    raw_path: Path,
    processed_path: Path,
    output_path: Path,
) -> int:
    raw = np.asarray(Image.open(raw_path).convert("RGBA"), dtype=np.uint8)
    processed = np.asarray(
        Image.open(processed_path).convert("RGBA"),
        dtype=np.uint8,
    ).copy()
    if raw.shape != processed.shape:
        raise ValueError("Raw and processed Cutout images must have the same dimensions.")
    opaque_core = _opaque_core_mask(raw[:, :, 3])
    processed[opaque_core, :3] = raw[opaque_core, :3]
    promoted = opaque_core & (processed[:, :, 3] < 255)
    processed[opaque_core, 3] = 255
    save_png(Image.fromarray(processed, mode="RGBA"), output_path)
    return int(promoted.sum())


def _contact_sheet(items: list[dict[str, object]], output_path: Path) -> None:
    thumb_size = (280, 420)
    label_height = 34
    columns = 2
    rows = max(1, (len(items) + columns - 1) // columns)
    cell_width = thumb_size[0]
    cell_height = thumb_size[1] + label_height
    sheet = Image.new(
        "RGB",
        (cell_width * columns, cell_height * rows),
        (27, 29, 33),
    )
    draw = ImageDraw.Draw(sheet)

    for index, item in enumerate(items):
        left = (index % columns) * cell_width
        top = (index // columns) * cell_height
        label = f"{item['input_id']}  {item['qa']['status']}"
        draw.text((left + 8, top + 8), label, fill=(241, 242, 245))
        final_value = item.get("final")
        final_path = Path(str(final_value)) if final_value else None
        try:
            if final_path is None:
                raise OSError("final image unavailable")
            image = Image.open(final_path).convert("RGB")
            image.thumbnail(thumb_size, Image.Resampling.LANCZOS)
            x = left + (cell_width - image.width) // 2
            y = top + label_height + (thumb_size[1] - image.height) // 2
            sheet.paste(image, (x, y))
        except (OSError, KeyError):
            draw.text(
                (left + 8, top + label_height + 12),
                "final image unavailable",
                fill=(255, 178, 178),
            )

    save_png(sheet, output_path)


def _validate_inputs(
    subjects: Sequence[Path],
    backgrounds: Sequence[Path],
) -> list[tuple[Path, Path]]:
    if len(subjects) != 10 or len(backgrounds) != 10:
        raise ValueError(
            "Local composite batch requires exactly 10 subjects and exactly 10 backgrounds."
        )
    pairs = sorted(zip(map(Path, subjects), map(Path, backgrounds)), key=lambda pair: _input_id(pair[0]))
    for subject, background in pairs:
        if not subject.is_file():
            raise FileNotFoundError(f"Subject does not exist: {subject}")
        if not background.is_file():
            raise FileNotFoundError(f"Background does not exist: {background}")
    return pairs


def _run_item(
    subject_path: Path,
    background_path: Path,
    output_root: Path,
) -> dict[str, object]:
    input_id = _input_id(subject_path)
    item_dir = output_root / input_id
    item_dir.mkdir(parents=True, exist_ok=True)
    raw_path = item_dir / "cutout11_source_rgba.png"
    restored_path = item_dir / "edge_restored_rgba.png"
    source_path = item_dir / "source_rgba.png"
    alpha_path = item_dir / "alpha.png"
    matched_background_path = item_dir / "matched_background.png"
    composite_path = item_dir / "composite.png"
    final_path = item_dir / "final.png"

    raw = Image.open(subject_path).convert("RGBA")
    save_png(raw, raw_path)
    edge_metrics = restore_screen_edges(subject_path, restored_path, screen_type="auto")
    promoted_pixels = _preserve_opaque_rgb(raw_path, restored_path, source_path)
    edge_metrics["opaque_alpha_promoted_pixels"] = promoted_pixels
    source = Image.open(source_path).convert("RGBA")
    source.getchannel("A").save(alpha_path)

    optical_metrics = composite_foreground(
        source_path,
        background_path,
        composite_path,
        matched_background_path,
    )
    add_contact_shadow(composite_path, alpha_path, final_path)
    qa = evaluate_external_composite(source_path, final_path)

    raw_array = np.asarray(raw, dtype=np.uint8)
    final_array = np.asarray(Image.open(final_path).convert("RGB"), dtype=np.uint8)
    raw_core = _opaque_core_mask(raw_array[:, :, 3])
    raw_core_delta = np.abs(
        final_array.astype(np.int16) - raw_array[:, :, :3].astype(np.int16)
    )[raw_core]
    qa["raw_opaque_core_max_abs_delta"] = int(raw_core_delta.max(initial=0))
    qa["raw_opaque_core_mae"] = round(
        float(raw_core_delta.mean()) if len(raw_core_delta) else 0.0,
        6,
    )
    if qa["raw_opaque_core_max_abs_delta"] > 4:
        qa["risk_tags"] = list(dict.fromkeys([*qa["risk_tags"], "raw_subject_changed"]))
        qa["status"] = "fail"
    elif "opaque_subject_changed" in qa["risk_tags"]:
        qa["risk_tags"] = [
            tag for tag in qa["risk_tags"] if tag != "opaque_subject_changed"
        ]
        qa["status"] = "review" if qa["risk_tags"] else "pass"

    item = {
        "input_id": input_id,
        "subject": str(subject_path.resolve()),
        "background": str(background_path.resolve()),
        "source_sha256": _sha256(subject_path),
        "background_sha256": _sha256(background_path),
        "cutout11_source": str(raw_path.resolve()),
        "edge_restored": str(restored_path.resolve()),
        "source_rgba": str(source_path.resolve()),
        "alpha": str(alpha_path.resolve()),
        "matched_background": str(matched_background_path.resolve()),
        "composite": str(composite_path.resolve()),
        "final": str(final_path.resolve()),
        "edge_metrics": edge_metrics,
        "optical_metrics": optical_metrics,
        "qa": qa,
    }
    (item_dir / "qa.json").write_text(
        json.dumps(item, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return item


def run_local_composite_batch(
    subjects: Sequence[Path],
    backgrounds: Sequence[Path],
    output_dir: Path,
    *,
    background_generation_calls: int = 10,
    background_source: str = "codex_image_gen",
) -> dict[str, object]:
    if background_generation_calls < 0:
        raise ValueError("background_generation_calls cannot be negative.")
    pairs = _validate_inputs(subjects, backgrounds)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    items: list[dict[str, object]] = []
    for subject_path, background_path in pairs:
        try:
            items.append(_run_item(subject_path, background_path, output_dir))
        except Exception as exc:
            input_id = _input_id(subject_path)
            error = {
                "input_id": input_id,
                "subject": str(subject_path.resolve()),
                "background": str(background_path.resolve()),
                "status": "fail",
                "error_type": type(exc).__name__,
                "error": str(exc),
            }
            item_dir = output_dir / input_id
            item_dir.mkdir(parents=True, exist_ok=True)
            (item_dir / "error.json").write_text(
                json.dumps(error, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
            items.append({**error, "qa": {"status": "fail", "risk_tags": ["item_error"]}})

    statuses = [str(item["qa"]["status"]) for item in items]
    batch_status = "fail" if "fail" in statuses else ("review" if "review" in statuses else "pass")
    manifest: dict[str, object] = {
        "workflow": "local_cutout11_background_composite",
        "status": batch_status,
        "input_count": len(items),
        "background_source": background_source,
        "background_generation_calls": background_generation_calls,
        "model_call_accounting": {
            "cutout": 0,
            "background_generation": background_generation_calls,
            "total": background_generation_calls,
        },
        "items": items,
    }
    _contact_sheet(items, output_dir / "review_contact_sheet.jpg")
    manifest["review_contact_sheet"] = str(
        (output_dir / "review_contact_sheet.jpg").resolve()
    )
    (output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    return manifest
