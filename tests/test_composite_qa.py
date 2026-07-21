from pathlib import Path

import numpy as np
from PIL import Image

import app.image_ops as image_ops


def _evaluate(source_path: Path, output_path: Path) -> dict[str, object]:
    evaluator = getattr(image_ops, "evaluate_external_composite", None)
    assert callable(evaluator), "evaluate_external_composite is not implemented"
    return evaluator(source_path, output_path)


def _source_rgba(path: Path) -> np.ndarray:
    rgba = np.zeros((120, 100, 4), dtype=np.uint8)
    rgba[:, :, :3] = (20, 210, 35)
    rgba[20:105, 36:64, :3] = (214, 156, 104)
    rgba[20:105, 36:64, 3] = 255
    rgba[96:108, 26:48, :3] = (214, 156, 104)
    rgba[96:108, 26:48, 3] = 255
    rgba[96:108, 54:76, :3] = (214, 156, 104)
    rgba[96:108, 54:76, 3] = 255
    Image.fromarray(rgba, mode="RGBA").save(path)
    return rgba


def _source_with_contaminated_edge(
    path: Path,
    *,
    screen_rgb: tuple[int, int, int],
    edge_rgb: tuple[int, int, int],
) -> np.ndarray:
    rgba = np.zeros((120, 100, 4), dtype=np.uint8)
    rgba[:, :, :3] = screen_rgb
    rgba[16:112, 32:68, :3] = edge_rgb
    rgba[16:112, 32:68, 3] = 64
    rgba[20:105, 36:64, :3] = (214, 156, 104)
    rgba[20:105, 36:64, 3] = 255
    rgba[96:108, 26:48, :3] = (214, 156, 104)
    rgba[96:108, 26:48, 3] = 255
    rgba[96:108, 54:76, :3] = (214, 156, 104)
    rgba[96:108, 54:76, 3] = 255
    Image.fromarray(rgba, mode="RGBA").save(path)
    return rgba


def _composite(
    path: Path,
    source: np.ndarray,
    *,
    size: tuple[int, int] = (100, 120),
    changed_background: bool = True,
) -> None:
    width, height = size
    if size != (100, 120):
        Image.new("RGB", size, (140, 150, 160)).save(path)
        return

    if changed_background:
        x_gradient = np.linspace(92, 176, width, dtype=np.uint8)
        output = np.zeros((height, width, 3), dtype=np.uint8)
        output[:, :, 0] = x_gradient[None, :]
        output[:, :, 1] = 142
        output[:, :, 2] = 168
        output[108:114, 22:80] = (72, 78, 88)
    else:
        output = source[:, :, :3].copy()

    opaque = source[:, :, 3] == 255
    output[opaque] = source[:, :, :3][opaque]
    Image.fromarray(output, mode="RGB").save(path)


def test_external_composite_passes_when_subject_is_preserved_and_grounded(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "source.png"
    output_path = tmp_path / "output.png"
    source = _source_rgba(source_path)
    _composite(output_path, source)

    metrics = _evaluate(source_path, output_path)

    assert metrics["status"] == "pass"
    assert metrics["opaque_core_max_abs_delta"] == 0
    assert metrics["background_changed_fraction"] > 0.9
    assert metrics["contact_shadow_contrast"] > 5
    assert metrics["risk_tags"] == []


def test_external_composite_fails_when_output_size_changes(tmp_path: Path) -> None:
    source_path = tmp_path / "source.png"
    output_path = tmp_path / "output.png"
    source = _source_rgba(source_path)
    _composite(output_path, source, size=(80, 100))

    metrics = _evaluate(source_path, output_path)

    assert metrics["status"] == "fail"
    assert "output_size_mismatch" in metrics["risk_tags"]
    assert metrics["output_size"] == [80, 100]


def test_external_composite_reviews_when_background_did_not_change(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "source.png"
    output_path = tmp_path / "output.png"
    source = _source_rgba(source_path)
    _composite(output_path, source, changed_background=False)

    metrics = _evaluate(source_path, output_path)

    assert metrics["status"] == "review"
    assert "background_not_changed" in metrics["risk_tags"]
    assert metrics["background_changed_fraction"] == 0.0


def test_contact_shadow_uses_same_height_reference_on_gradient_floor(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "source.png"
    output_path = tmp_path / "output.png"
    source = _source_rgba(source_path)
    height, width = source.shape[:2]
    floor = np.zeros((height, width, 3), dtype=np.uint8)
    for y in range(height):
        value = int(np.clip(255 - y * 1.8, 24, 255))
        floor[y, :, :] = value
    floor[108:110, 22:80] = np.clip(
        floor[108:110, 22:80].astype(np.int16) - 10,
        0,
        255,
    ).astype(np.uint8)
    opaque = source[:, :, 3] == 255
    floor[opaque] = source[:, :, :3][opaque]
    Image.fromarray(floor, mode="RGB").save(output_path)

    metrics = _evaluate(source_path, output_path)

    assert metrics["contact_shadow_contrast"] > 5
    assert "missing_contact_shadow" not in metrics["risk_tags"]


def test_external_composite_reviews_white_fringe_from_source_cutout(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "source.png"
    output_path = tmp_path / "output.png"
    source = _source_with_contaminated_edge(
        source_path,
        screen_rgb=(248, 248, 248),
        edge_rgb=(248, 248, 248),
    )
    _composite(output_path, source)

    metrics = _evaluate(source_path, output_path)

    assert metrics["screen_type"] == "white"
    assert metrics["white_fringe_score"] > 0.48
    assert "edge_white_fringe" in metrics["risk_tags"]
    assert metrics["status"] == "review"


def test_external_composite_reviews_green_spill_from_source_cutout(
    tmp_path: Path,
) -> None:
    source_path = tmp_path / "source.png"
    output_path = tmp_path / "output.png"
    source = _source_with_contaminated_edge(
        source_path,
        screen_rgb=(20, 220, 30),
        edge_rgb=(20, 235, 30),
    )
    _composite(output_path, source)

    metrics = _evaluate(source_path, output_path)

    assert metrics["screen_type"] == "green"
    assert metrics["green_spill_score"] > 8.0
    assert "edge_green_spill" in metrics["risk_tags"]
    assert metrics["status"] == "review"
