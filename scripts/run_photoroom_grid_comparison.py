from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.api_clients.photoroom import PhotoRoomClient
from app.config import settings
from app.image_ops.composite_qa import evaluate_external_composite


EVAL_ROOT = PROJECT_ROOT / "deliverables" / "production_compositing_eval_20260721"
DEFAULT_SOURCE_DIR = EVAL_ROOT / "08_four_grid_production_v3" / "cells"
DEFAULT_OUTPUT_DIR = EVAL_ROOT / "13_photoroom_real_api"
DEFAULT_BACKGROUND_MODEL = "background-studio-beta-2025-03-17"
REQUEST_POLICY = {
    "keep_existing_alpha_channel": "auto_for_rgba",
    "lighting_mode": None,
    "shadow_mode": None,
    "reason": "Preserve subject pixels; let the AI background provide scene shadows.",
}
QA_CONTRACT = (
    "output_size",
    "opaque_subject_change",
    "background_replacement",
    "screen_type",
    "edge_green_spill",
    "edge_white_fringe",
    "ground_contact",
    "contact_shadow",
    "foreground_background_sharpness",
)
CELL_SPECS = (
    (
        "01_top_left",
        "A photorealistic fashion editorial interior for a full-body front view. "
        "Eye-level camera, soft frontal daylight, visible floor plane at the existing "
        "foot height, restrained architectural details, natural depth, no text.",
    ),
    (
        "02_top_right",
        "A different photorealistic contemporary fashion interior for a full-body front "
        "view. Eye-level camera, soft frontal light, realistic floor at the existing foot "
        "height, subtle material contrast, natural depth, no text.",
    ),
    (
        "03_bottom_left",
        "A photorealistic shallow-depth fashion corridor for a half-body and legs crop. "
        "Frontal camera, no strong vanishing lines, floor continuing naturally beneath "
        "the existing shoes, soft diffuse light, no text.",
    ),
    (
        "04_bottom_right",
        "A photorealistic premium floor surface for a shoe close-up photographed from a "
        "45-degree top-down angle. Show only the floor, no horizon, fine material detail, "
        "soft directional light, no text.",
    ),
)
GRID_PROMPT = (
    "Keep this exact 2x2 layout. Generate four different photorealistic fashion backgrounds, "
    "one per quadrant. Top-left: eye-level full-body editorial interior. Top-right: a visibly "
    "different eye-level contemporary interior. Bottom-left: frontal shallow-depth corridor "
    "for legs. Bottom-right: 45-degree top-down premium floor only, no horizon. Keep every "
    "subject in its current quadrant, scale, pose, and position. Match the existing foot "
    "contact height. No text or logos."
)


def _protect_original_subject(
    source_rgba_path: Path,
    photoroom_output_path: Path,
    protected_output_path: Path,
) -> dict[str, float | int]:
    source = Image.open(source_rgba_path).convert("RGBA")
    background = Image.open(photoroom_output_path).convert("RGBA")
    if background.size != source.size:
        background = background.resize(source.size, Image.Resampling.LANCZOS)
    protected = Image.alpha_composite(background, source)
    protected_output_path.parent.mkdir(parents=True, exist_ok=True)
    protected.convert("RGB").save(protected_output_path)

    source_array = np.asarray(source, dtype=np.uint8)
    protected_array = np.asarray(protected.convert("RGB"), dtype=np.uint8)
    core = source_array[:, :, 3] >= 250
    delta = np.abs(
        protected_array.astype(np.int16) - source_array[:, :, :3].astype(np.int16)
    )[core]
    return {
        "opaque_core_mae": round(float(delta.mean()) if len(delta) else 0.0, 6),
        "opaque_core_max_abs_delta": int(delta.max(initial=0)),
    }


def _evaluate_case_outputs(
    source_rgba_path: Path,
    raw_output_path: Path,
    protected_output_path: Path,
) -> dict[str, dict[str, object]]:
    return {
        "raw": evaluate_external_composite(source_rgba_path, raw_output_path),
        "protected": evaluate_external_composite(
            source_rgba_path,
            protected_output_path,
        ),
    }


def _summarize_case_results(
    results: list[dict[str, object]],
) -> dict[str, object]:
    independent_statuses = [
        str(result["qa"]["protected"]["status"])
        for result in results
        if str(result["key"]).startswith("independent_")
    ]
    single_result = next(
        (
            result
            for result in results
            if result["key"] == "single_four_grid"
        ),
        None,
    )
    single_status = (
        str(single_result["qa"]["protected"]["status"])
        if single_result
        else "missing"
    )
    raw_failures = sum(
        str(result["qa"]["raw"]["status"]) == "fail"
        for result in results
    )
    status_score = {"pass": 0, "review": 1, "fail": 2, "missing": 3}
    independent_score = max(
        (status_score.get(status, 3) for status in independent_statuses),
        default=3,
    )
    single_score = status_score.get(single_status, 3)
    if independent_score < single_score:
        recommended_route = "independent_cells"
    elif single_score < independent_score:
        recommended_route = "single_four_grid"
    else:
        recommended_route = "manual_review"

    return {
        "independent_protected_statuses": independent_statuses,
        "single_grid_protected_status": single_status,
        "raw_failures": raw_failures,
        "recommended_route": recommended_route,
    }


async def _run_case(
    client: PhotoRoomClient,
    *,
    key: str,
    source_path: Path,
    prompt: str,
    output_dir: Path,
) -> dict[str, object]:
    case_dir = output_dir / key
    raw_output = case_dir / "photoroom_raw.png"
    protected_output = case_dir / "protected_original_subject.png"
    call = await client.edit_image(
        source_path,
        raw_output,
        background_prompt=prompt,
        remove_background=True,
        reference_box="originalImage",
        padding=0.0,
    )
    protection_metrics = _protect_original_subject(
        source_path,
        raw_output,
        protected_output,
    )
    qa = _evaluate_case_outputs(source_path, raw_output, protected_output)
    return {
        "key": key,
        "input": str(source_path),
        "prompt": prompt,
        "raw_output": str(raw_output),
        "protected_output": str(protected_output),
        "protection_metrics": protection_metrics,
        "qa": qa,
        "call": call,
    }


async def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run a real PhotoRoom comparison: four independent calls versus one grid call.",
    )
    parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE_DIR)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument(
        "--background-model",
        default=settings.photoroom_ai_background_model or DEFAULT_BACKGROUND_MODEL,
        help="PhotoRoom AI background model version sent in the request header.",
    )
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    settings.photoroom_ai_background_model = args.background_model

    client = PhotoRoomClient()
    if not client.configured():
        blocked = {
            "status": "blocked",
            "reason": "PHOTOROOM_API_KEY is required for PhotoRoom calls.",
            "background_model": args.background_model,
            "planned_real_calls": {
                "independent_cells": 4,
                "single_four_grid": 1,
                "total": 5,
            },
            "request_policy": REQUEST_POLICY,
            "qa_contract": QA_CONTRACT,
            "mock_used": False,
        }
        (args.output_dir / "blocked.json").write_text(
            json.dumps(blocked, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        print(json.dumps(blocked, indent=2, ensure_ascii=False))
        return 2

    results: list[dict[str, object]] = []
    for key, prompt in CELL_SPECS:
        results.append(
            await _run_case(
                client,
                key=f"independent_{key}",
                source_path=args.source_dir / key / "source_rgba.png",
                prompt=prompt,
                output_dir=args.output_dir,
            )
        )

    results.append(
        await _run_case(
            client,
            key="single_four_grid",
            source_path=args.source_dir / "cleaned_grid_rgba.png",
            prompt=GRID_PROMPT,
            output_dir=args.output_dir,
        )
    )
    manifest = {
        "status": "completed",
        "mock_used": False,
        "background_model": args.background_model,
        "real_api_calls": 5,
        "request_policy": REQUEST_POLICY,
        "qa_contract": QA_CONTRACT,
        "cases": results,
        "qa_summary": _summarize_case_results(results),
    }
    (args.output_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(json.dumps(manifest, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
