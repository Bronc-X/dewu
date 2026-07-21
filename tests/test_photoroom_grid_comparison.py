from pathlib import Path

import numpy as np
from PIL import Image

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
