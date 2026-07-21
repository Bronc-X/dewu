from pathlib import Path

import numpy as np
from PIL import Image

from app.image_ops.grid_batch import (
    detect_four_grid_layout,
    inspect_grid_cells,
    process_four_grid,
    split_four_grid_image,
)


def _grid_rgba(
    *,
    gap: int,
    empty_slot: int | None = None,
    separator_alpha: int = 0,
) -> Image.Image:
    cell_width = 90
    cell_height = 120
    width = cell_width * 2 + gap
    height = cell_height * 2 + gap
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    rgba[:, :, :3] = 255
    if gap:
        rgba[:, cell_width : cell_width + gap, 3] = separator_alpha
        rgba[cell_height : cell_height + gap, :, 3] = separator_alpha
    boxes = (
        (0, 0, cell_width, cell_height),
        (cell_width + gap, 0, width, cell_height),
        (0, cell_height + gap, cell_width, height),
        (cell_width + gap, cell_height + gap, width, height),
    )
    for index, (left, top, right, bottom) in enumerate(boxes):
        rgba[top:bottom, left:right, :3] = (244, 245, 247)
        if index == empty_slot:
            continue
        rgba[top + 20 : bottom - 8, left + 25 : right - 25, :3] = (184, 118, 72)
        rgba[top + 20 : bottom - 8, left + 25 : right - 25, 3] = 255
    return Image.fromarray(rgba, mode="RGBA")


def test_detects_white_gap_layout() -> None:
    image = _grid_rgba(gap=12)
    layout = detect_four_grid_layout(image)

    assert layout.has_gaps
    assert layout.vertical_separator == (90, 102)
    assert layout.horizontal_separator == (120, 132)


def test_falls_back_to_midpoint_for_no_gap_layout() -> None:
    image = _grid_rgba(gap=0)
    layout = detect_four_grid_layout(image)

    assert not layout.has_gaps
    assert layout.vertical_separator == (90, 90)
    assert layout.horizontal_separator == (120, 120)


def test_marks_empty_slot_without_dropping_other_cells() -> None:
    image = _grid_rgba(gap=10, empty_slot=2)
    layout = detect_four_grid_layout(image)
    cells = inspect_grid_cells(image, layout)

    assert [cell.occupied for cell in cells] == [True, True, False, True]


def test_process_four_grid_preserves_opaque_subject(tmp_path: Path) -> None:
    rgba = _grid_rgba(gap=10, separator_alpha=24)
    rgba_path = tmp_path / "grid.png"
    rgba.save(rgba_path)
    backgrounds = []
    for index, color in enumerate(((130, 150, 170), (165, 145, 125), (120, 155, 130), (170, 135, 155))):
        path = tmp_path / f"background-{index}.png"
        Image.new("RGB", (96, 128), color).save(path)
        backgrounds.append(path)

    summary = process_four_grid(rgba_path, backgrounds, tmp_path / "output")

    assert summary["model_calls_before_split"] == 1
    assert summary["background_generation_calls"] == 4
    assert summary["model_call_accounting"] == {
        "cutout": 1,
        "background_generation": 4,
        "total": 5,
    }
    assert len(summary["cells"]) == 4
    assert all(cell["opaque_core_max_abs_delta"] <= 4 for cell in summary["cells"])
    assert summary["layout"]["separator_alpha_ratio_before"] > 0
    assert summary["layout"]["separator_alpha_ratio_after"] == 0
    assert summary["repairs"] == ["separator_alpha_cleared"]
    assert summary["risk_tags"] == []
    assert (tmp_path / "output" / "cleaned_grid_rgba.png").exists()
    assert (tmp_path / "output" / "reassembled_preview.png").exists()


def test_splits_one_generated_background_grid_into_four_cells(tmp_path: Path) -> None:
    gap = 8
    cell_width = 60
    cell_height = 70
    width = cell_width * 2 + gap
    height = cell_height * 2 + gap
    image = np.full((height, width, 3), 255, dtype=np.uint8)
    colors = ((90, 110, 130), (140, 120, 100), (100, 135, 110), (150, 105, 125))
    boxes = (
        (0, 0, cell_width, cell_height),
        (cell_width + gap, 0, width, cell_height),
        (0, cell_height + gap, cell_width, height),
        (cell_width + gap, cell_height + gap, width, height),
    )
    for color, (left, top, right, bottom) in zip(colors, boxes):
        image[top:bottom, left:right] = color
    grid_path = tmp_path / "background-grid.png"
    Image.fromarray(image, mode="RGB").save(grid_path)

    output_paths, summary = split_four_grid_image(grid_path, tmp_path / "split")

    assert len(output_paths) == 4
    assert summary["input_size"] == [width, height]
    assert summary["layout"]["has_gaps"]
    for path, cell_summary, color in zip(output_paths, summary["cells"], colors):
        cell = np.asarray(Image.open(path).convert("RGB"))
        assert cell_summary["size"] == [cell_width, cell_height]
        assert tuple(cell[cell.shape[0] // 2, cell.shape[1] // 2]) == color


def test_flags_background_cells_that_require_extreme_upscale(tmp_path: Path) -> None:
    rgba = _grid_rgba(gap=10)
    rgba_path = tmp_path / "grid.png"
    rgba.save(rgba_path)
    backgrounds = []
    for index in range(4):
        path = tmp_path / f"tiny-background-{index}.png"
        Image.new("RGB", (16, 16), (120, 140, 160)).save(path)
        backgrounds.append(path)

    summary = process_four_grid(
        rgba_path,
        backgrounds,
        tmp_path / "output",
        background_generation_calls=1,
        background_source="single_four_grid_image",
    )

    assert summary["status"] == "fail"
    assert summary["risk_tags"] == ["background_resolution_insufficient"]
    for cell in summary["cells"]:
        assert cell["background_preflight"]["status"] == "fail"
        assert cell["background_preflight"]["upscale_factor"] > 4.0
        assert "background_requires_extreme_upscale" in cell["risk_tags"]
