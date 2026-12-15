from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from app.image_ops.despill import detect_screen_type_from_rgba, restore_screen_edges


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


def test_white_restore_reduces_nearly_opaque_blue_halo(
    tmp_path: Path,
) -> None:
    height, width = 900, 600
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    rgba[:, :, :3] = (220, 240, 255)
    rgba[138:792, 168:432, :3] = (70, 155, 245)
    rgba[138:792, 168:432, 3] = 252
    rgba[150:780, 180:420, :3] = (32, 36, 42)
    rgba[150:780, 180:420, 3] = 255

    source = tmp_path / "white-blue-halo.png"
    output = tmp_path / "white-blue-halo-restored.png"
    Image.fromarray(rgba, mode="RGBA").save(source)

    metrics = restore_screen_edges(source, output)
    after = np.asarray(Image.open(output).convert("RGBA"), dtype=np.uint8)
    fringe = np.zeros((height, width), dtype=bool)
    fringe[138:792, 168:432] = True
    fringe[150:780, 180:420] = False
    before_blue = np.maximum(
        rgba[:, :, 2].astype(np.float32)
        - np.maximum(
            rgba[:, :, 0].astype(np.float32),
            rgba[:, :, 1].astype(np.float32),
        ),
        0,
    )[fringe].mean()
    after_blue = np.maximum(
        after[:, :, 2].astype(np.float32)
        - np.maximum(
            after[:, :, 0].astype(np.float32),
            after[:, :, 1].astype(np.float32),
        ),
        0,
    )[fringe].mean()

    assert metrics["screen_type"] == "white"
    assert after_blue < before_blue * 0.45
    assert np.array_equal(
        rgba[160:770, 190:410, :],
        after[160:770, 190:410, :],
    )


def test_white_restore_reduces_low_alpha_blue_halo(tmp_path: Path) -> None:
    height, width = 500, 360
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    rgba[:, :, :3] = (220, 240, 255)
    rgba[82:430, 90:270, :3] = (112, 154, 236)
    rgba[82:430, 90:270, 3] = 48
    rgba[92:420, 100:260, :3] = (32, 36, 42)
    rgba[92:420, 100:260, 3] = 255

    source = tmp_path / "white-low-alpha-blue-halo.png"
    output = tmp_path / "white-low-alpha-blue-halo-restored.png"
    Image.fromarray(rgba, mode="RGBA").save(source)

    restore_screen_edges(source, output)
    after = np.asarray(Image.open(output).convert("RGBA"), dtype=np.uint8)
    fringe = np.zeros((height, width), dtype=bool)
    fringe[82:430, 90:270] = True
    fringe[92:420, 100:260] = False
    before_blue = np.maximum(
        rgba[:, :, 2].astype(np.float32)
        - np.maximum(
            rgba[:, :, 0].astype(np.float32),
            rgba[:, :, 1].astype(np.float32),
        ),
        0,
    )[fringe].mean()
    after_blue = np.maximum(
        after[:, :, 2].astype(np.float32)
        - np.maximum(
            after[:, :, 0].astype(np.float32),
            after[:, :, 1].astype(np.float32),
        ),
        0,
    )[fringe].mean()

    assert after_blue < before_blue * 0.45
    assert np.array_equal(
        rgba[110:400, 120:240, :],
        after[110:400, 120:240, :],
    )


def test_high_resolution_white_restore_keeps_transparent_screen_color(
    tmp_path: Path,
) -> None:
    height, width = 1300, 1040
    rgba = np.zeros((height, width, 4), dtype=np.uint8)
    rgba[:, :, :3] = (225, 241, 255)
    rgba[220:1120, 275:765, :3] = (66, 140, 236)
    rgba[220:1120, 275:765, 3] = 252
    rgba[236:1104, 291:749, :3] = (34, 36, 44)
    rgba[236:1104, 291:749, 3] = 255

    source = tmp_path / "high-resolution-white.png"
    output = tmp_path / "high-resolution-white-restored.png"
    Image.fromarray(rgba, mode="RGBA").save(source)

    metrics = restore_screen_edges(source, output)

    assert metrics["screen_type"] == "white"
    assert metrics["changed_rgb_pixels"] > 0


def test_detects_cool_white_screen_as_white() -> None:
    rgb = np.full((32, 32, 3), (213, 236, 254), dtype=np.float32) / 255.0
    alpha = np.zeros((32, 32), dtype=np.float32)

    assert detect_screen_type_from_rgba(rgb, alpha) == "white"
