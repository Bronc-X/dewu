import numpy as np

from app.image_ops.despill import detect_screen_type_from_rgba


GREEN_SPILL_REVIEW_THRESHOLD = 8.0
WHITE_FRINGE_REVIEW_THRESHOLD = 0.48


def green_spill_score(rgba: np.ndarray) -> float:
    alpha = rgba[:, :, 3].astype(np.float32) / 255.0
    edge = (alpha > 0.04) & (alpha < 0.94)
    if edge.sum() < 20:
        return 0.0
    rgb = rgba[:, :, :3].astype(np.float32)
    residue = rgb[:, :, 1] - np.maximum(rgb[:, :, 0], rgb[:, :, 2])
    return float(np.maximum(residue[edge], 0).mean())


def white_fringe_score(rgba: np.ndarray) -> float:
    rgb = rgba[:, :, :3].astype(np.float32) / 255.0
    alpha = rgba[:, :, 3].astype(np.float32) / 255.0
    low_alpha = (alpha > 0.02) & (alpha < 0.45)
    if low_alpha.sum() < 20:
        return 0.0
    brightness = rgb.mean(axis=2)
    channel_spread = rgb.max(axis=2) - rgb.min(axis=2)
    bright_neutral = (
        (brightness > 0.78)
        & (channel_spread < 0.13)
        & low_alpha
    )
    return float(bright_neutral.sum() / low_alpha.sum())


def evaluate_cutout_edge_quality(rgba: np.ndarray) -> dict[str, object]:
    normalized_rgb = rgba[:, :, :3].astype(np.float32) / 255.0
    normalized_alpha = rgba[:, :, 3].astype(np.float32) / 255.0
    screen_type = detect_screen_type_from_rgba(
        normalized_rgb,
        normalized_alpha,
    )
    green_spill = green_spill_score(rgba)
    white_fringe = white_fringe_score(rgba)

    risk_tags: list[str] = []
    if green_spill > GREEN_SPILL_REVIEW_THRESHOLD:
        risk_tags.append("edge_green_spill")
    if (
        screen_type == "white"
        and white_fringe > WHITE_FRINGE_REVIEW_THRESHOLD
    ):
        risk_tags.append("edge_white_fringe")

    return {
        "screen_type": screen_type,
        "green_spill_score": round(green_spill, 4),
        "white_fringe_score": round(white_fringe, 4),
        "risk_tags": risk_tags,
    }
