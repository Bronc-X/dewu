from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from app.image_ops.compose import composite_foreground
from app.workflows.local_composite_batch import run_local_composite_batch


def _subject(path: Path, color: tuple[int, int, int]) -> None:
    rgba = np.zeros((100, 80, 4), dtype=np.uint8)
    rgba[:, :, :3] = (24, 35, 48)
    rgba[18:88, 25:55, :3] = color
    rgba[18:88, 25:55, 3] = 255
    rgba[84:94, 19:61, :3] = color
    rgba[84:94, 19:61, 3] = 255
    Image.fromarray(rgba, mode="RGBA").save(path)


def _background(path: Path, color: tuple[int, int, int]) -> None:
    Image.new("RGB", (80, 100), color).save(path)


def _inputs(tmp_path: Path) -> tuple[list[Path], list[Path]]:
    subjects = []
    backgrounds = []
    for index in range(10):
        subject_path = tmp_path / f"subject_{index:02d}.png"
        background_path = tmp_path / f"background_{index:02d}.png"
        _subject(subject_path, (180 + index, 110, 90))
        _background(background_path, (90 + index, 125, 155))
        subjects.append(subject_path)
        backgrounds.append(background_path)
    return subjects, backgrounds


def test_requires_exactly_ten_subjects_and_backgrounds(tmp_path: Path) -> None:
    subjects, backgrounds = _inputs(tmp_path)

    with pytest.raises(ValueError, match="exactly 10"):
        run_local_composite_batch(
            subjects[:9],
            backgrounds[:9],
            tmp_path / "output",
        )


def test_writes_one_auditable_result_per_input_and_preserves_subject(
    tmp_path: Path,
) -> None:
    subjects, backgrounds = _inputs(tmp_path)

    manifest = run_local_composite_batch(
        subjects,
        backgrounds,
        tmp_path / "output",
        background_generation_calls=10,
        background_source="codex_image_gen",
    )

    assert manifest["status"] in {"pass", "review"}
    assert manifest["model_call_accounting"] == {
        "cutout": 0,
        "background_generation": 10,
        "total": 10,
    }
    assert len(manifest["items"]) == 10
    assert all(item["final"] for item in manifest["items"])
    assert all(item["qa"]["opaque_core_max_abs_delta"] <= 4 for item in manifest["items"])
    assert (tmp_path / "output" / "manifest.json").exists()
    assert (tmp_path / "output" / "review_contact_sheet.jpg").exists()


def test_manifest_orders_items_by_input_name(tmp_path: Path) -> None:
    subjects, backgrounds = _inputs(tmp_path)
    subjects = list(reversed(subjects))
    backgrounds = list(reversed(backgrounds))

    manifest = run_local_composite_batch(
        subjects,
        backgrounds,
        tmp_path / "output",
    )

    assert [item["input_id"] for item in manifest["items"]] == [
        f"subject_{index:02d}" for index in range(10)
    ]


def test_promotes_nearly_opaque_cutout_core_before_compositing(
    tmp_path: Path,
) -> None:
    subjects, backgrounds = _inputs(tmp_path)
    for subject_path in subjects:
        rgba = np.asarray(Image.open(subject_path).convert("RGBA"), dtype=np.uint8).copy()
        rgba[rgba[:, :, 3] == 255, 3] = 254
        rgba[42:64, 32:48, 3] = 255
        Image.fromarray(rgba, mode="RGBA").save(subject_path)

    manifest = run_local_composite_batch(
        subjects,
        backgrounds,
        tmp_path / "output",
    )

    assert manifest["status"] in {"pass", "review"}
    assert all(
        item["qa"]["raw_opaque_core_max_abs_delta"] <= 4
        for item in manifest["items"]
    )
    for item in manifest["items"]:
        source = np.asarray(
            Image.open(item["source_rgba"]).convert("RGBA"),
            dtype=np.uint8,
        )
        assert int(source[:, :, 3].max()) == 255
        assert int(source[18, 25, 3]) < 255
        assert int(source[50, 40, 3]) == 255


def test_high_resolution_edge_wrap_reduces_nearly_opaque_blue_fringe(
    tmp_path: Path,
) -> None:
    height, width = 900, 600
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    rgba[138:792, 168:432, :3] = (70, 155, 245)
    rgba[138:792, 168:432, 3] = 252
    rgba[150:780, 180:420, :3] = (32, 36, 42)
    rgba[150:780, 180:420, 3] = 255
    source_path = tmp_path / "blue-fringe.png"
    Image.fromarray(rgba, mode="RGBA").save(source_path)

    background_rgb = np.full((height, width, 3), (184, 164, 146), dtype=np.uint8)
    background_path = tmp_path / "background.png"
    Image.fromarray(background_rgb, mode="RGB").save(background_path)

    alpha = rgba[:, :, 3].astype(np.float32) / 255.0
    naive = (
        rgba[:, :, :3].astype(np.float32) * alpha[:, :, None]
        + background_rgb.astype(np.float32) * (1.0 - alpha[:, :, None])
    )
    fringe = np.zeros((height, width), dtype=bool)
    fringe[138:792, 168:432] = True
    fringe[150:780, 180:420] = False
    naive_blue = np.maximum(
        naive[:, :, 2] - np.maximum(naive[:, :, 0], naive[:, :, 1]),
        0,
    )[fringe].mean()

    output_path = tmp_path / "composite.png"
    composite_foreground(
        source_path,
        background_path,
        output_path,
        tmp_path / "matched-background.png",
    )
    output = np.asarray(Image.open(output_path).convert("RGB"), dtype=np.float32)
    output_blue = np.maximum(
        output[:, :, 2] - np.maximum(output[:, :, 0], output[:, :, 1]),
        0,
    )[fringe].mean()

    assert output_blue < naive_blue * 0.80
