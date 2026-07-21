import asyncio
from pathlib import Path

import numpy as np
from PIL import Image

import scripts.run_photoroom_grid_comparison as photoroom_comparison
from scripts.run_photoroom_grid_comparison import (
    DEFAULT_BACKGROUND_MODEL,
    _protect_original_subject,
)


def test_comparison_defaults_to_photoroom_studio_model() -> None:
    assert DEFAULT_BACKGROUND_MODEL == "background-studio-beta-2025-03-17"


def test_protected_overlay_preserves_opaque_subject_pixels(tmp_path: Path) -> None:
    source = np.zeros((40, 30, 4), dtype=np.uint8)
    source[8:34, 10:22, :3] = (220, 150, 90)
    source[8:34, 10:22, 3] = 255
    source_path = tmp_path / "source.png"
    raw_path = tmp_path / "raw.png"
    output_path = tmp_path / "protected.png"
    Image.fromarray(source, mode="RGBA").save(source_path)
    Image.new("RGB", (30, 40), (40, 80, 120)).save(raw_path)

    metrics = _protect_original_subject(source_path, raw_path, output_path)

    assert metrics["opaque_core_mae"] == 0.0
    assert metrics["opaque_core_max_abs_delta"] == 0
    output = np.asarray(Image.open(output_path).convert("RGB"))
    assert tuple(output[20, 15]) == (220, 150, 90)


def test_case_output_qa_compares_raw_and_protected_subject(tmp_path: Path) -> None:
    source = np.zeros((80, 60, 4), dtype=np.uint8)
    source[12:68, 18:42, :3] = (220, 150, 90)
    source[12:68, 18:42, 3] = 255
    source_path = tmp_path / "source.png"
    raw_path = tmp_path / "raw.png"
    protected_path = tmp_path / "protected.png"
    Image.fromarray(source, mode="RGBA").save(source_path)
    Image.new("RGB", (60, 80), (40, 80, 120)).save(raw_path)
    _protect_original_subject(source_path, raw_path, protected_path)

    evaluator = getattr(photoroom_comparison, "_evaluate_case_outputs", None)
    assert callable(evaluator), "_evaluate_case_outputs is not implemented"
    qa = evaluator(source_path, raw_path, protected_path)

    assert qa["raw"]["opaque_core_max_abs_delta"] > 4
    assert qa["protected"]["opaque_core_max_abs_delta"] == 0
    assert qa["raw"]["status"] == "fail"


def test_protected_qa_inherits_cutout_white_fringe_risk(tmp_path: Path) -> None:
    source = np.zeros((80, 60, 4), dtype=np.uint8)
    source[:, :, :3] = (248, 248, 248)
    source[8:72, 14:46, 3] = 64
    source[12:68, 18:42, :3] = (220, 150, 90)
    source[12:68, 18:42, 3] = 255
    source_path = tmp_path / "source.png"
    raw_path = tmp_path / "raw.png"
    protected_path = tmp_path / "protected.png"
    Image.fromarray(source, mode="RGBA").save(source_path)
    Image.new("RGB", (60, 80), (40, 80, 120)).save(raw_path)
    _protect_original_subject(source_path, raw_path, protected_path)

    qa = photoroom_comparison._evaluate_case_outputs(
        source_path,
        raw_path,
        protected_path,
    )

    assert qa["protected"]["screen_type"] == "white"
    assert "edge_white_fringe" in qa["protected"]["risk_tags"]
    assert qa["protected"]["status"] == "review"


def test_strict_ai_background_case_avoids_subject_altering_edits(
    tmp_path: Path,
) -> None:
    source = np.zeros((40, 30, 4), dtype=np.uint8)
    source[8:34, 10:22, :3] = (220, 150, 90)
    source[8:34, 10:22, 3] = 255
    source_path = tmp_path / "source.png"
    Image.fromarray(source, mode="RGBA").save(source_path)
    calls: list[dict[str, object]] = []

    class CapturingClient:
        async def edit_image(
            self,
            image_path: Path,
            output_path: Path,
            **kwargs: object,
        ) -> dict[str, object]:
            calls.append(kwargs)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (30, 40), (40, 80, 120)).save(output_path)
            return {"input": str(image_path), **kwargs}

    asyncio.run(
        photoroom_comparison._run_case(
            CapturingClient(),
            key="case",
            source_path=source_path,
            prompt="A realistic studio background.",
            output_dir=tmp_path / "outputs",
        )
    )

    assert calls[0]["remove_background"] is True
    assert calls[0].get("lighting_mode") is None
    assert calls[0].get("shadow_mode") is None


def test_qa_summary_prefers_independent_cells_when_grid_fails() -> None:
    results = [
        {
            "key": f"independent_0{index}",
            "qa": {
                "raw": {"status": "fail"},
                "protected": {"status": "pass"},
            },
        }
        for index in range(1, 5)
    ]
    results.append(
        {
            "key": "single_four_grid",
            "qa": {
                "raw": {"status": "fail"},
                "protected": {"status": "fail"},
            },
        }
    )

    summarizer = getattr(photoroom_comparison, "_summarize_case_results", None)
    assert callable(summarizer), "_summarize_case_results is not implemented"
    summary = summarizer(results)

    assert summary["independent_protected_statuses"] == [
        "pass",
        "pass",
        "pass",
        "pass",
    ]
    assert summary["single_grid_protected_status"] == "fail"
    assert summary["raw_failures"] == 5
    assert summary["recommended_route"] == "independent_cells"
