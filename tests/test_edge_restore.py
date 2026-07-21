from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from app.image_ops.despill import restore_screen_edges


def _synthetic_cutout(
    path: Path,
    *,
    screen: tuple[int, int, int],
    subject: tuple[int, int, int],
) -> np.ndarray:
    size = 96
    alpha = np.zeros((size, size), dtype=np.float32)
    alpha[20:76, 24:72] = 1.0
    alpha = cv2.GaussianBlur(alpha, (0, 0), sigmaX=2.2, sigmaY=2.2)
    alpha = np.clip(alpha, 0.0, 1.0)
    screen_rgb = np.asarray(screen, dtype=np.float32) / 255.0
    subject_rgb = np.asarray(subject, dtype=np.float32) / 255.0
    rgb = (
        subject_rgb.reshape(1, 1, 3) * alpha[..., None]
        + screen_rgb.reshape(1, 1, 3) * (1.0 - alpha[..., None])
    )
    rgba = np.dstack((rgb, alpha))
    Image.fromarray(np.round(rgba * 255.0).astype(np.uint8), "RGBA").save(path)
    return alpha


def test_green_restore_reduces_spill_and_preserves_core(tmp_path: Path) -> None:
    source = tmp_path / "green.png"
    output = tmp_path / "green-restored.png"
    alpha = _synthetic_cutout(
        source,
        screen=(20, 210, 35),
        subject=(170, 92, 82),
    )

    metrics = restore_screen_edges(source, output)
    before = np.asarray(Image.open(source).convert("RGBA"))
    after = np.asarray(Image.open(output).convert("RGBA"))
    core = alpha > 0.999

    assert metrics["screen_type"] == "green"
    assert metrics["green_residue_after"] < metrics["green_residue_before"] * 0.55
    assert metrics["alpha_area_ratio"] > 0.97
    assert np.array_equal(before[core, :3], after[core, :3])


def test_white_restore_removes_bright_fringe_without_changing_alpha(tmp_path: Path) -> None:
    source = tmp_path / "white.png"
    output = tmp_path / "white-restored.png"
    alpha = _synthetic_cutout(
        source,
        screen=(246, 244, 240),
        subject=(72, 108, 158),
    )

    metrics = restore_screen_edges(source, output)
    before = np.asarray(Image.open(source).convert("RGBA"))
    after = np.asarray(Image.open(output).convert("RGBA"))
    transition = (alpha > 0.12) & (alpha < 0.82)
    core = alpha > 0.999

    assert metrics["screen_type"] == "white"
    assert after[transition, :3].mean() < before[transition, :3].mean()
    assert after[..., 3].sum() < before[..., 3].sum()
    assert metrics["white_fringe_after"] < metrics["white_fringe_before"] * 0.8
    assert metrics["alpha_area_ratio"] > 0.97
    assert np.array_equal(before[core, :3], after[core, :3])
    assert np.array_equal(before[core, 3], after[core, 3])


def test_white_restore_preserves_dark_translucent_detail(tmp_path: Path) -> None:
    source = tmp_path / "white-dark-detail.png"
    output = tmp_path / "white-dark-detail-restored.png"
    alpha = _synthetic_cutout(
        source,
        screen=(246, 244, 240),
        subject=(72, 108, 158),
    )
    image = np.asarray(Image.open(source).convert("RGBA")).copy()
    image[14:24, 46:50, :3] = (35, 24, 28)
    image[14:24, 46:50, 3] = 42
    Image.fromarray(image, "RGBA").save(source)

    restore_screen_edges(source, output)

    after = np.asarray(Image.open(output).convert("RGBA"))
    assert after[14:24, 46:50, 3].mean() >= 38
