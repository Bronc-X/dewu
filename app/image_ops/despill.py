from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from PIL import Image

from app.image_ops.common import save_png

ScreenType = Literal["auto", "green", "white", "neutral"]
_HIGH_RES_EDGE_RESTORE_PIXELS = 3_000_000
_HIGH_RES_PREVIEW_LONG_EDGE = 1024


def _smoothstep(low: float, high: float, value: np.ndarray) -> np.ndarray:
    low = np.asarray(low, dtype=value.dtype)
    high = np.asarray(high, dtype=value.dtype)
    scaled = np.clip(
        (value - low) / np.maximum(high - low, 1e-6),
        0.0,
        1.0,
    )
    return (scaled * scaled * (3.0 - 2.0 * scaled)).astype(
        value.dtype,
        copy=False,
    )


def _border_mask(shape: tuple[int, int]) -> np.ndarray:
    height, width = shape
    border_width = max(8, round(min(height, width) * 0.08))
    border = np.zeros(shape, dtype=bool)
    border[:border_width, :] = True
    border[-border_width:, :] = True
    border[:, :border_width] = True
    border[:, -border_width:] = True
    return border


def _sample_screen_color(rgb: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    border = _border_mask(alpha.shape)
    candidates = (alpha < 0.035) & border
    if int(candidates.sum()) < 100:
        candidates = alpha <= float(np.percentile(alpha, 10.0))
    if int(candidates.sum()) < 10:
        return np.median(rgb.reshape(-1, 3), axis=0)
    return np.median(rgb[candidates], axis=0)


def detect_screen_type_from_rgba(rgb: np.ndarray, alpha: np.ndarray) -> str:
    screen = _sample_screen_color(rgb, alpha)
    red, green, blue = screen
    if green > red * 1.12 and green > blue * 1.10 and green - max(red, blue) > 0.06:
        return "green"
    if float(screen.mean()) > 0.72 and float(screen.max() - screen.min()) < 0.20:
        return "white"
    return "neutral"


def _model_preview(
    rgb: np.ndarray,
    alpha: np.ndarray,
    max_side: int = 1024,
) -> tuple[np.ndarray, np.ndarray]:
    height, width = alpha.shape
    scale = min(1.0, max_side / max(height, width))
    if scale >= 1.0:
        return rgb, alpha
    size = (max(1, round(width * scale)), max(1, round(height * scale)))
    return (
        cv2.resize(rgb, size, interpolation=cv2.INTER_AREA),
        cv2.resize(alpha, size, interpolation=cv2.INTER_AREA),
    )


def _transparent_color_safe_preview(
    image: Image.Image,
    max_side: int = _HIGH_RES_PREVIEW_LONG_EDGE,
) -> Image.Image:
    width, height = image.size
    scale = min(1.0, max_side / max(width, height))
    if scale >= 1.0:
        return image.copy()
    target_size = (
        max(1, round(width * scale)),
        max(1, round(height * scale)),
    )
    channels = [
        image.getchannel(channel).resize(
            target_size,
            Image.Resampling.LANCZOS,
        )
        for channel in ("R", "G", "B", "A")
    ]
    return Image.merge("RGBA", tuple(channels))


def _polynomial_features(height: int, width: int) -> np.ndarray:
    y_grid, x_grid = np.mgrid[0:height, 0:width]
    x_norm = x_grid.astype(np.float32) / max(width - 1, 1) * 2.0 - 1.0
    y_norm = y_grid.astype(np.float32) / max(height - 1, 1) * 2.0 - 1.0
    return np.stack(
        (
            np.ones_like(x_norm),
            x_norm,
            y_norm,
            x_norm * y_norm,
            x_norm * x_norm,
            y_norm * y_norm,
        ),
        axis=-1,
    )


def _screen_candidates(
    rgb: np.ndarray,
    alpha: np.ndarray,
    screen_type: str,
) -> np.ndarray:
    border = _border_mask(alpha.shape)
    if screen_type == "green":
        red, green, blue = rgb[..., 0], rgb[..., 1], rgb[..., 2]
        green_excess = green - np.maximum(red, blue)
        screen_like = (
            (green > 0.20)
            & (green_excess > 0.035)
            & (green > red * 1.08)
            & (green > blue * 1.04)
        )
    else:
        brightness = rgb.mean(axis=2)
        channel_spread = rgb.max(axis=2) - rgb.min(axis=2)
        screen_like = (brightness > 0.70) & (channel_spread < 0.22)

    candidates = (alpha < 0.035) & screen_like
    if int(candidates.sum()) < 1000:
        candidates = (alpha < 0.10) & screen_like & border
    if int(candidates.sum()) < 100:
        candidates = border & screen_like
    if int(candidates.sum()) < 100:
        candidates = (alpha <= float(np.percentile(alpha, 12.0))) & border
    return candidates


def _fit_screen_model(
    rgb: np.ndarray,
    alpha: np.ndarray,
    screen_type: str,
) -> tuple[np.ndarray, np.ndarray, list[float]]:
    preview_rgb, preview_alpha = _model_preview(rgb, alpha)
    height, width = preview_alpha.shape
    candidates = _screen_candidates(preview_rgb, preview_alpha, screen_type)
    features = _polynomial_features(height, width)
    indices = np.flatnonzero(candidates)
    if indices.size > 60000:
        step = max(1, indices.size // 60000)
        indices = indices[::step][:60000]

    design = features.reshape(-1, features.shape[-1])[indices]
    values = preview_rgb.reshape(-1, 3)[indices]
    coefficients, _, _, _ = np.linalg.lstsq(design, values, rcond=None)
    residual = np.linalg.norm(design @ coefficients - values, axis=1)
    keep = residual <= float(np.percentile(residual, 90.0))
    if int(keep.sum()) >= 100:
        coefficients, _, _, _ = np.linalg.lstsq(design[keep], values[keep], rcond=None)

    field = np.clip(features @ coefficients, 0.0, 1.0).astype(np.float32)
    if field.shape[:2] != alpha.shape:
        field = cv2.resize(field, (alpha.shape[1], alpha.shape[0]), interpolation=cv2.INTER_LINEAR)

    if screen_type == "green":
        chroma = rgb / np.maximum(rgb.sum(axis=2, keepdims=True), 1e-5)
        preview_chroma = preview_rgb / np.maximum(
            preview_rgb.sum(axis=2, keepdims=True),
            1e-5,
        )
        screen_chroma = np.median(preview_chroma[candidates], axis=0)
        distance = np.linalg.norm(chroma - screen_chroma[None, None, :], axis=2)
        candidate_distance = np.linalg.norm(
            preview_chroma[candidates] - screen_chroma,
            axis=1,
        )
        low = max(float(np.percentile(candidate_distance, 82.0)), 0.012)
        high = max(float(np.percentile(candidate_distance, 99.0)) + 0.045, low + 0.07)
        similarity = 1.0 - _smoothstep(low, high, distance)
        green_excess = rgb[..., 1] - np.maximum(rgb[..., 0], rgb[..., 2])
        confidence = np.clip((green_excess - 0.01) / 0.16, 0.0, 1.0)
        likelihood = similarity * (0.30 + 0.70 * confidence)
    else:
        distance = np.linalg.norm(rgb - field, axis=2)
        preview_field = np.clip(features @ coefficients, 0.0, 1.0)
        candidate_distance = np.linalg.norm(
            preview_rgb[candidates] - preview_field[candidates],
            axis=1,
        )
        low = max(float(np.percentile(candidate_distance, 88.0)), 0.012)
        high = max(float(np.percentile(candidate_distance, 99.5)) + 0.075, low + 0.09)
        brightness = rgb.mean(axis=2)
        channel_spread = rgb.max(axis=2) - rgb.min(axis=2)
        color_gate = (1.0 - _smoothstep(0.12, 0.32, channel_spread)) * _smoothstep(
            0.58,
            0.84,
            brightness,
        )
        color_similarity = (1.0 - _smoothstep(low, high, distance)) * (
            0.35 + 0.65 * color_gate
        )
        mixed_edge_prior = (
            np.clip(1.0 - alpha, 0.0, 1.0)
            * _smoothstep(0.55, 0.82, brightness)
            * (1.0 - _smoothstep(0.14, 0.36, channel_spread))
        )
        likelihood = np.maximum(color_similarity, mixed_edge_prior)

    screen_rgb = np.median(preview_rgb[candidates], axis=0)
    return (
        field,
        np.clip(likelihood, 0.0, 1.0).astype(np.float32),
        [round(float(value * 255.0), 2) for value in screen_rgb],
    )


def _edge_maps(alpha: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    hard = (alpha >= 0.5).astype(np.uint8)
    inside_distance = cv2.distanceTransform(hard, cv2.DIST_L2, 5)
    outside_distance = cv2.distanceTransform(1 - hard, cv2.DIST_L2, 5)
    boundary_distance = np.where(hard > 0, inside_distance, outside_distance)
    transition = np.sqrt(np.clip(4.0 * alpha * (1.0 - alpha), 0.0, 1.0))
    opaque_edge = np.clip(1.0 - boundary_distance / 18.0, 0.0, 1.0) * 0.82
    edge_weight = np.maximum(transition, opaque_edge)
    edge_weight *= alpha > 0.008
    return edge_weight.astype(np.float32), inside_distance


def _normalized_blur_color(
    rgb: np.ndarray,
    weights: np.ndarray,
    sigma: float,
) -> tuple[np.ndarray, np.ndarray]:
    blurred_weight = cv2.GaussianBlur(weights, (0, 0), sigmaX=sigma, sigmaY=sigma)
    channels = []
    for channel in range(3):
        numerator = cv2.GaussianBlur(
            rgb[..., channel] * weights,
            (0, 0),
            sigmaX=sigma,
            sigmaY=sigma,
        )
        channels.append(numerator / np.maximum(blurred_weight, 1e-5))
    return np.stack(channels, axis=2), blurred_weight


def _restore_green_edges(
    rgb: np.ndarray,
    alpha: np.ndarray,
    likelihood: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    edge_weight, inside_distance = _edge_maps(alpha)
    red, green, blue = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    neutral_green = np.maximum(red, blue)
    excess = np.maximum(green - neutral_green, 0.0)
    chroma_weight = np.clip((excess - 0.004) / 0.10, 0.0, 1.0)
    spill_signal = np.maximum(
        likelihood,
        np.clip((excess - 0.004) / 0.105, 0.0, 1.0),
    )

    local_color, support = _normalized_blur_color(
        rgb,
        _smoothstep(0.96, 0.995, alpha),
        sigma=7.0,
    )
    local_green = local_color[..., 1] - np.maximum(
        local_color[..., 0],
        local_color[..., 2],
    )
    real_green_protection = (
        _smoothstep(0.025, 0.11, local_green)
        * _smoothstep(0.008, 0.05, support)
    )
    correction_weight = (
        edge_weight
        * chroma_weight
        * spill_signal
        * 1.22
        * (1.0 - real_green_protection)
    )
    result_rgb = rgb.copy()
    result_rgb[..., 1] = np.clip(
        green - excess * np.clip(correction_weight, 0.0, 1.0),
        0.0,
        1.0,
    )

    transparency = np.clip((0.985 - alpha) / 0.82, 0.0, 1.0)
    reduction = likelihood * transparency * edge_weight * 0.58
    result_alpha = np.clip(alpha * (1.0 - reduction), 0.0, 1.0)

    protected_core = (alpha >= 0.995) & (inside_distance >= 20.0)
    result_rgb[protected_core] = rgb[protected_core]
    result_alpha[protected_core] = alpha[protected_core]
    return result_rgb, result_alpha


def _repair_screen_colored_edge_halo(
    rgb: np.ndarray,
    alpha: np.ndarray,
    field: np.ndarray,
    inside_distance: np.ndarray,
) -> np.ndarray:
    core_weight = (
        _smoothstep(0.97, 0.985, alpha)
        * _smoothstep(8.0, 18.0, inside_distance)
    )
    sigma = float(np.clip(min(alpha.shape) * 0.010, 6.0, 16.0))
    local_color, support = _normalized_blur_color(
        rgb,
        core_weight,
        sigma=sigma,
    )

    screen_vector = field - local_color
    edge_vector = rgb - local_color
    screen_energy = np.sum(screen_vector * screen_vector, axis=2)
    edge_energy = np.sum(edge_vector * edge_vector, axis=2)
    projection = np.sum(
        edge_vector * screen_vector,
        axis=2,
    ) / np.maximum(screen_energy, 1e-5)
    alignment = np.sum(
        edge_vector * screen_vector,
        axis=2,
    ) / np.maximum(np.sqrt(screen_energy * edge_energy), 1e-5)

    editable_alpha = (
        _smoothstep(0.035, 0.16, alpha)
        * (1.0 - _smoothstep(0.9975, 0.9998, alpha))
    )
    boundary_gate = np.clip(1.0 - inside_distance / 28.0, 0.0, 1.0)
    support_gate = _smoothstep(0.00005, 0.003, support)
    screen_separation = _smoothstep(0.025, 0.15, np.sqrt(screen_energy))
    contamination = (
        _smoothstep(0.15, 0.58, projection)
        * _smoothstep(0.52, 0.90, alignment)
        * screen_separation
    )
    repair_weight = np.clip(
        editable_alpha
        * boundary_gate
        * support_gate
        * contamination
        * 1.55,
        0.0,
        0.94,
    )
    result_rgb = (
        rgb * (1.0 - repair_weight[..., None])
        + local_color * repair_weight[..., None]
    )
    screen_spread = field.max(axis=2) - field.min(axis=2)
    screen_neutral_gate = 1.0 - _smoothstep(0.12, 0.32, screen_spread)
    screen_blue_excess = field[..., 2] - np.maximum(field[..., 0], field[..., 1])
    screen_green_excess = field[..., 1] - np.maximum(field[..., 0], field[..., 2])
    edge_blue_excess = np.maximum(
        result_rgb[..., 2] - np.maximum(result_rgb[..., 0], result_rgb[..., 1]),
        0.0,
    )
    edge_green_excess = np.maximum(
        result_rgb[..., 1] - np.maximum(result_rgb[..., 0], result_rgb[..., 2]),
        0.0,
    )
    blue_chroma_weight = (
        editable_alpha
        * boundary_gate
        * screen_neutral_gate
        * _smoothstep(
            screen_blue_excess + 0.025,
            screen_blue_excess + 0.13,
            edge_blue_excess,
        )
        * 1.18
    )
    green_chroma_weight = (
        editable_alpha
        * boundary_gate
        * screen_neutral_gate
        * _smoothstep(
            screen_green_excess + 0.025,
            screen_green_excess + 0.13,
            edge_green_excess,
        )
        * 1.18
    )
    result_rgb[..., 2] = np.clip(
        result_rgb[..., 2] - edge_blue_excess * np.clip(blue_chroma_weight, 0.0, 0.96),
        0.0,
        1.0,
    )
    result_rgb[..., 1] = np.clip(
        result_rgb[..., 1] - edge_green_excess * np.clip(green_chroma_weight, 0.0, 0.96),
        0.0,
        1.0,
    )
    return result_rgb


def _restore_white_edges(
    rgb: np.ndarray,
    alpha: np.ndarray,
    field: np.ndarray,
    likelihood: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    edge_weight, inside_distance = _edge_maps(alpha)
    alpha_3 = alpha[..., None]
    estimated = (rgb - (1.0 - alpha_3) * field) / np.maximum(alpha_3, 0.055)
    estimated = np.clip(estimated, 0.0, 1.0)

    local_color, support = _normalized_blur_color(
        rgb,
        _smoothstep(0.90, 0.995, alpha),
        sigma=5.5,
    )
    reliable = _smoothstep(0.055, 0.26, alpha)
    local_support = _smoothstep(0.006, 0.055, support)
    low_alpha_recovery = (
        local_color * local_support[..., None]
        + estimated * (1.0 - local_support[..., None])
    )
    recovered = (
        estimated * reliable[..., None]
        + low_alpha_recovery * (1.0 - reliable[..., None])
    )
    delta = np.clip(recovered - rgb, -0.82, 0.18)
    alpha_gate = _smoothstep(0.025, 0.11, alpha)
    blend = (
        edge_weight
        * likelihood
        * alpha_gate
        * (0.72 + 0.28 * reliable)
    )
    result_rgb = np.clip(rgb + delta * blend[..., None], 0.0, 1.0)
    result_rgb = _repair_screen_colored_edge_halo(
        result_rgb,
        alpha,
        field,
        inside_distance,
    )

    outer_fringe = np.clip((0.58 - alpha) / 0.58, 0.0, 1.0) ** 1.08
    alpha_reduction = np.clip(
        likelihood * edge_weight * outer_fringe * 1.10,
        0.0,
        0.96,
    )
    result_alpha = np.clip(alpha * (1.0 - alpha_reduction), 0.0, 1.0)

    foreground_direction = local_color - field
    direction_energy = np.sum(foreground_direction * foreground_direction, axis=2)
    fitted_alpha = np.sum(
        (rgb - field) * foreground_direction,
        axis=2,
    ) / np.maximum(direction_energy, 1e-5)
    fitted_alpha = np.clip(fitted_alpha, 0.0, 1.0)
    local_contrast = np.sqrt(direction_energy)
    matte_fit_weight = (
        edge_weight
        * likelihood
        * local_support
        * _smoothstep(0.08, 0.30, local_contrast)
        * _smoothstep(0.04, 0.22, alpha)
        * 0.86
    )
    fitted_alpha = np.minimum(result_alpha, fitted_alpha)
    result_alpha = (
        result_alpha * (1.0 - matte_fit_weight)
        + fitted_alpha * matte_fit_weight
    )

    eroded_alpha = cv2.erode(
        result_alpha,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)),
        iterations=1,
    )
    low_contrast_choke = (
        edge_weight
        * likelihood
        * local_support
        * (1.0 - _smoothstep(0.07, 0.22, local_contrast))
        * 0.62
    )
    result_alpha = (
        result_alpha * (1.0 - low_contrast_choke)
        + eroded_alpha * low_contrast_choke
    )

    protected_core = (alpha >= 0.995) & (inside_distance >= 14.0)
    result_rgb[protected_core] = rgb[protected_core]
    result_alpha[protected_core] = alpha[protected_core]
    return result_rgb, result_alpha


def _green_residue(rgb: np.ndarray, alpha: np.ndarray) -> float:
    transition = (alpha > 0.05) & (alpha < 0.95)
    if not bool(transition.any()):
        return 0.0
    excess = np.maximum(
        rgb[..., 1] - np.maximum(rgb[..., 0], rgb[..., 2]),
        0.0,
    )
    return float(excess[transition].mean() * 255.0)


def _white_fringe_score(rgb: np.ndarray, alpha: np.ndarray) -> float:
    low_alpha = (alpha > 0.02) & (alpha < 0.45)
    if not bool(low_alpha.any()):
        return 0.0
    brightness = rgb.mean(axis=2)
    channel_spread = rgb.max(axis=2) - rgb.min(axis=2)
    bright_neutral = _smoothstep(0.72, 0.92, brightness) * (
        1.0 - _smoothstep(0.08, 0.24, channel_spread)
    )
    return float(bright_neutral[low_alpha].mean())


def _restore_edge_arrays(
    rgb: np.ndarray,
    alpha: np.ndarray,
    resolved_type: str,
) -> tuple[np.ndarray, np.ndarray, list[float]]:
    screen_rgb = [
        round(float(value * 255.0), 2)
        for value in _sample_screen_color(rgb, alpha)
    ]
    if resolved_type not in {"green", "white"}:
        return rgb.copy(), alpha.copy(), screen_rgb

    field, likelihood, screen_rgb = _fit_screen_model(rgb, alpha, resolved_type)
    if resolved_type == "green":
        result_rgb, result_alpha = _restore_green_edges(rgb, alpha, likelihood)
    else:
        result_rgb, result_alpha = _restore_white_edges(
            rgb,
            alpha,
            field,
            likelihood,
        )
    return result_rgb, result_alpha, screen_rgb


def _restore_high_resolution_edges(
    image: Image.Image,
    preview: Image.Image,
    resolved_type: str,
    output_path: Path,
) -> dict[str, float | int | str | list[float]]:
    preview_uint8 = np.asarray(preview.convert("RGBA"), dtype=np.uint8)
    preview_rgba = preview_uint8.astype(np.float32) / 255.0
    preview_rgb = preview_rgba[..., :3]
    preview_alpha = preview_rgba[..., 3]
    before_green = _green_residue(preview_rgb, preview_alpha)
    before_white = _white_fringe_score(preview_rgb, preview_alpha)
    result_rgb, result_alpha, screen_rgb = _restore_edge_arrays(
        preview_rgb,
        preview_alpha,
        resolved_type,
    )
    after_green = _green_residue(result_rgb, result_alpha)
    after_white = _white_fringe_score(result_rgb, result_alpha)

    rgb_delta = np.clip(
        np.round((result_rgb - preview_rgb) * 255.0),
        -127,
        127,
    ).astype(np.int16)
    encoded_delta = (rgb_delta + 128).astype(np.uint8)
    alpha_preview = np.round(
        np.clip(result_alpha, 0.0, 1.0) * 255.0
    ).astype(np.uint8)
    del preview_rgba, preview_rgb, preview_alpha, result_rgb, result_alpha

    width, height = image.size
    delta_image = Image.fromarray(encoded_delta, mode="RGB").resize(
        (width, height),
        Image.Resampling.BILINEAR,
    )
    alpha_image = Image.fromarray(alpha_preview, mode="L").resize(
        (width, height),
        Image.Resampling.BILINEAR,
    )
    del encoded_delta, alpha_preview, rgb_delta

    output = np.array(image.convert("RGBA"), dtype=np.uint8)
    alpha_before_sum = float(output[:, :, 3].sum(dtype=np.uint64))
    alpha_after_sum = 0.0
    changed_pixels = 0
    changed_opaque_pixels = 0
    row_block = 192

    for top in range(0, height, row_block):
        bottom = min(height, top + row_block)
        tile = output[top:bottom]
        original_alpha = tile[:, :, 3].copy()
        delta = (
            np.asarray(
                delta_image.crop((0, top, width, bottom)),
                dtype=np.int16,
            )
            - 128
        )
        changed = np.any(np.abs(delta) >= 1, axis=2)
        tile[:, :, :3] = np.clip(
            tile[:, :, :3].astype(np.int16) + delta,
            0,
            255,
        ).astype(np.uint8)

        target_alpha = np.asarray(
            alpha_image.crop((0, top, width, bottom)),
            dtype=np.uint8,
        )
        tile[:, :, 3] = np.where(
            original_alpha >= 255,
            original_alpha,
            target_alpha,
        )
        alpha_after_sum += float(tile[:, :, 3].sum(dtype=np.uint64))
        changed_pixels += int(changed.sum())
        changed_opaque_pixels += int((changed & (original_alpha >= 254)).sum())

    save_png(Image.fromarray(output, mode="RGBA"), output_path)
    return {
        "screen_type": resolved_type,
        "screen_rgb": screen_rgb,
        "green_residue_before": round(before_green, 4),
        "green_residue_after": round(after_green, 4),
        "white_fringe_before": round(before_white, 6),
        "white_fringe_after": round(after_white, 6),
        "alpha_area_ratio": round(
            alpha_after_sum / max(alpha_before_sum, 1.0),
            6,
        ),
        "changed_rgb_pixels": changed_pixels,
        "changed_opaque_pixels": changed_opaque_pixels,
    }


def restore_screen_edges(
    rgba_path: Path,
    output_path: Path,
    screen_type: ScreenType = "auto",
) -> dict[str, float | int | str | list[float]]:
    image = Image.open(rgba_path).convert("RGBA")
    if image.width * image.height > _HIGH_RES_EDGE_RESTORE_PIXELS:
        preview = _transparent_color_safe_preview(image)
        preview_array = np.asarray(preview).astype(np.float32) / 255.0
        resolved_type = (
            detect_screen_type_from_rgba(preview_array[..., :3], preview_array[..., 3])
            if screen_type == "auto"
            else screen_type
        )
        del preview_array
        return _restore_high_resolution_edges(
            image,
            preview,
            resolved_type,
            output_path,
        )

    array = np.asarray(image).astype(np.float32) / 255.0
    rgb = array[..., :3]
    alpha = array[..., 3]
    resolved_type = (
        detect_screen_type_from_rgba(rgb, alpha)
        if screen_type == "auto"
        else screen_type
    )

    before_green = _green_residue(rgb, alpha)
    before_white = _white_fringe_score(rgb, alpha)
    result_rgb, result_alpha, screen_rgb = _restore_edge_arrays(
        rgb,
        alpha,
        resolved_type,
    )

    rgba = np.dstack((result_rgb, result_alpha))
    output = Image.fromarray(
        np.round(np.clip(rgba, 0.0, 1.0) * 255.0).astype(np.uint8),
        mode="RGBA",
    )
    save_png(output, output_path)

    core = alpha >= (254.0 / 255.0)
    changed = np.any(np.abs(result_rgb - rgb) > (0.5 / 255.0), axis=2)
    return {
        "screen_type": resolved_type,
        "screen_rgb": screen_rgb,
        "green_residue_before": round(before_green, 4),
        "green_residue_after": round(_green_residue(result_rgb, result_alpha), 4),
        "white_fringe_before": round(before_white, 6),
        "white_fringe_after": round(_white_fringe_score(result_rgb, result_alpha), 6),
        "alpha_area_ratio": round(
            float(result_alpha.sum() / max(float(alpha.sum()), 1e-6)),
            6,
        ),
        "changed_rgb_pixels": int(changed.sum()),
        "changed_opaque_pixels": int((changed & core).sum()),
    }


def remove_green_spill(rgba_path: Path, output_path: Path) -> None:
    restore_screen_edges(rgba_path, output_path, screen_type="auto")
