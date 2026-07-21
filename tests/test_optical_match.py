from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from app.image_ops.compose import composite_foreground
from app.image_ops.optical_match import match_background_optics


def _neutral_lab(rgb: np.ndarray) -> tuple[float, float]:
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    return float(np.median(lab[:, :, 1])), float(np.median(lab[:, :, 2]))


def test_background_color_temperature_moves_toward_foreground() -> None:
    foreground = np.zeros((120, 120, 4), dtype=np.uint8)
    foreground[20:112, 38:82, :3] = (202, 178, 148)
    foreground[20:112, 38:82, 3] = 255
    background = np.full((120, 120, 3), (145, 182, 222), dtype=np.uint8)
    before_a, before_b = _neutral_lab(background)
    foreground_a, foreground_b = _neutral_lab(foreground[20:112, 38:82, :3])

    matched, metrics = match_background_optics(
        Image.fromarray(background, mode="RGB"),
        Image.fromarray(foreground, mode="RGBA"),
    )

    after_a, after_b = _neutral_lab(np.asarray(matched))
    before_gap = abs(before_a - foreground_a) + abs(before_b - foreground_b)
    after_gap = abs(after_a - foreground_a) + abs(after_b - foreground_b)
    assert after_gap < before_gap
    assert metrics.color_shift_a != 0 or metrics.color_shift_b != 0


def test_compositing_preserves_opaque_foreground_core(tmp_path: Path) -> None:
    foreground = np.zeros((140, 120, 4), dtype=np.uint8)
    foreground[20:125, 35:85, :3] = (72, 132, 194)
    foreground[20:125, 35:85, 3] = 255
    background = np.full((140, 120, 3), (224, 196, 164), dtype=np.uint8)
    foreground_path = tmp_path / "foreground.png"
    background_path = tmp_path / "background.png"
    output_path = tmp_path / "output.png"
    used_background_path = tmp_path / "used-background.png"
    Image.fromarray(foreground, mode="RGBA").save(foreground_path)
    Image.fromarray(background, mode="RGB").save(background_path)

    metrics = composite_foreground(
        foreground_path,
        background_path,
        output_path,
        used_background_path,
    )

    output = np.asarray(Image.open(output_path).convert("RGB"))
    assert np.array_equal(output[foreground[:, :, 3] == 255], foreground[:, :, :3][foreground[:, :, 3] == 255])
    assert metrics["camera_profile"] == "full_body"
