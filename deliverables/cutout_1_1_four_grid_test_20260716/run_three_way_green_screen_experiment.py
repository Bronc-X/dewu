from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image, ImageDraw, ImageFilter, ImageOps
from transformers import AutoModelForImageSegmentation

from run_cutout_1_1_four_grid import Refiner, process_image


METHOD_ORDER = (
    "baseline",
    "A_edge_despill",
    "B_screen_unmix",
    "C_hybrid_refine",
)

METHOD_LABELS = {
    "baseline": "baseline",
    "A_edge_despill": "A edge despill",
    "B_screen_unmix": "B screen unmix",
    "C_hybrid_refine": "C hybrid refine",
}

SOLID_BACKGROUNDS = {
    "light": (238, 237, 232),
    "dark": (37, 40, 46),
    "magenta": (164, 54, 137),
}

REAL_BACKGROUND_NAMES = {
    "top_left": "01_top_left_taupe_studio.png",
    "top_right": "02_top_right_slate_gallery.png",
    "bottom_left": "03_bottom_left_warm_arch.png",
    "bottom_right": "04_bottom_right_ivory_curtain.png",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run one CUDA Cutout 1.1 pass and compare three green-screen cleanup methods."
    )
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--background-dir", type=Path)
    parser.add_argument("--input-size", type=int, default=1024)
    parser.add_argument(
        "--reuse-inference-dir",
        type=Path,
        help="Reuse a prior inference output directory instead of running CUDA.",
    )
    return parser.parse_args()


def smoothstep(low: float, high: float, values: np.ndarray) -> np.ndarray:
    if high <= low:
        return (values >= high).astype(np.float32)
    t = np.clip((values - low) / (high - low), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def save_rgba(rgb: np.ndarray, alpha: np.ndarray, path: Path) -> None:
    rgba = np.dstack((np.clip(rgb, 0.0, 1.0), np.clip(alpha, 0.0, 1.0)))
    image = Image.fromarray(np.round(rgba * 255.0).astype(np.uint8), "RGBA")
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, compress_level=6)


def to_float_rgb(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("RGB"), dtype=np.float32) / 255.0


def to_float_alpha(path: Path) -> np.ndarray:
    return np.asarray(Image.open(path).convert("L"), dtype=np.float32) / 255.0


def fit_screen_model(rgb: np.ndarray, alpha: np.ndarray) -> dict[str, np.ndarray | float | list[float]]:
    height, width = alpha.shape
    red, green, blue = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    green_excess = green - np.maximum(red, blue)

    border_width = max(12, round(min(height, width) * 0.08))
    border = np.zeros(alpha.shape, dtype=bool)
    border[:border_width, :] = True
    border[-border_width:, :] = True
    border[:, :border_width] = True
    border[:, -border_width:] = True

    green_like = (
        (green > 0.20)
        & (green_excess > 0.035)
        & (green > red * 1.08)
        & (green > blue * 1.04)
    )
    candidates = (alpha < 0.035) & green_like
    if int(candidates.sum()) < 1000:
        candidates = (alpha < 0.10) & green_like & border
    if int(candidates.sum()) < 500:
        cutoff = float(np.percentile(alpha, 12.0))
        candidates = (alpha <= cutoff) & green_like
    if int(candidates.sum()) < 100:
        candidates = border & green_like
    if int(candidates.sum()) < 100:
        raise RuntimeError("Could not estimate a green-screen color from the background.")

    y_grid, x_grid = np.mgrid[0:height, 0:width]
    x_norm = x_grid.astype(np.float32) / max(width - 1, 1) * 2.0 - 1.0
    y_norm = y_grid.astype(np.float32) / max(height - 1, 1) * 2.0 - 1.0
    features = np.stack(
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

    candidate_indices = np.flatnonzero(candidates)
    if candidate_indices.size > 60000:
        step = max(1, candidate_indices.size // 60000)
        candidate_indices = candidate_indices[::step][:60000]

    design = features.reshape(-1, features.shape[-1])[candidate_indices]
    values = rgb.reshape(-1, 3)[candidate_indices]
    coefficients, _, _, _ = np.linalg.lstsq(design, values, rcond=None)
    residual = np.linalg.norm(design @ coefficients - values, axis=1)
    residual_cutoff = float(np.percentile(residual, 88.0))
    keep = residual <= residual_cutoff
    if int(keep.sum()) >= 100:
        coefficients, _, _, _ = np.linalg.lstsq(design[keep], values[keep], rcond=None)

    screen_field = features @ coefficients
    screen_field = np.clip(screen_field, 0.0, 1.0).astype(np.float32)

    chroma = rgb / np.maximum(rgb.sum(axis=2, keepdims=True), 1e-5)
    screen_chroma = np.median(chroma[candidates], axis=0)
    chroma_distance = np.linalg.norm(chroma - screen_chroma[None, None, :], axis=2)
    candidate_distance = chroma_distance[candidates]
    low = max(float(np.percentile(candidate_distance, 82.0)), 0.012)
    high = max(float(np.percentile(candidate_distance, 99.0)) + 0.045, low + 0.07)
    chroma_similarity = 1.0 - smoothstep(low, high, chroma_distance)

    green_confidence = np.clip((green_excess - 0.01) / 0.16, 0.0, 1.0)
    screen_likelihood = chroma_similarity * (0.30 + 0.70 * green_confidence)
    screen_likelihood = np.clip(screen_likelihood, 0.0, 1.0).astype(np.float32)

    return {
        "field": screen_field,
        "likelihood": screen_likelihood,
        "candidate_mask": candidates,
        "screen_rgb": [round(float(value * 255.0), 2) for value in np.median(rgb[candidates], axis=0)],
        "screen_chroma": [round(float(value), 6) for value in screen_chroma],
        "distance_low": low,
        "distance_high": high,
        "candidate_pixels": int(candidates.sum()),
    }


def edge_maps(alpha: np.ndarray) -> dict[str, np.ndarray]:
    hard = (alpha >= 0.5).astype(np.uint8)
    inside_distance = cv2.distanceTransform(hard, cv2.DIST_L2, 5)
    outside_distance = cv2.distanceTransform(1 - hard, cv2.DIST_L2, 5)
    boundary_distance = np.where(hard > 0, inside_distance, outside_distance)
    transition = np.sqrt(np.clip(4.0 * alpha * (1.0 - alpha), 0.0, 1.0))
    opaque_edge = np.clip(1.0 - boundary_distance / 18.0, 0.0, 1.0) * 0.82
    edge_weight = np.maximum(transition, opaque_edge)
    edge_weight *= alpha > 0.008
    return {
        "hard": hard,
        "inside_distance": inside_distance,
        "outside_distance": outside_distance,
        "boundary_distance": boundary_distance,
        "transition": transition,
        "edge_weight": edge_weight.astype(np.float32),
    }


def limit_new_magenta(before: np.ndarray, after: np.ndarray, max_gain: float = 0.055) -> np.ndarray:
    before_magenta = np.maximum(before[..., 0], before[..., 2]) - before[..., 1]
    after_magenta = np.maximum(after[..., 0], after[..., 2]) - after[..., 1]
    gain = np.maximum(
        np.maximum(after_magenta, 0.0) - np.maximum(before_magenta, 0.0),
        0.0,
    )
    factor = np.ones_like(gain, dtype=np.float32)
    excessive = gain > max_gain
    factor[excessive] = max_gain / np.maximum(gain[excessive], 1e-5)
    return before + (after - before) * factor[..., None]


def green_spill_signal(rgb: np.ndarray, screen_likelihood: np.ndarray) -> np.ndarray:
    green_excess = rgb[..., 1] - np.maximum(rgb[..., 0], rgb[..., 2])
    spill_confidence = np.clip((green_excess - 0.004) / 0.105, 0.0, 1.0)
    return np.maximum(screen_likelihood, spill_confidence).astype(np.float32)


def despill_rgb(
    rgb: np.ndarray,
    alpha: np.ndarray,
    screen_likelihood: np.ndarray,
    strength: float,
    protection: np.ndarray | None = None,
) -> np.ndarray:
    maps = edge_maps(alpha)
    red, green, blue = rgb[..., 0], rgb[..., 1], rgb[..., 2]
    neutral_green = np.maximum(red, blue)
    excess = np.maximum(green - neutral_green, 0.0)
    chroma_weight = np.clip((excess - 0.004) / 0.10, 0.0, 1.0)
    screen_signal = green_spill_signal(rgb, screen_likelihood)
    correction_weight = maps["edge_weight"] * chroma_weight * screen_signal * strength
    if protection is not None:
        correction_weight *= 1.0 - np.clip(protection, 0.0, 1.0)
    correction_weight = np.clip(correction_weight, 0.0, 1.0)
    correction = excess * correction_weight
    result = rgb.copy()
    result[..., 1] = np.clip(green - correction, 0.0, 1.0)
    return result


def cleanup_alpha(
    alpha: np.ndarray,
    screen_likelihood: np.ndarray,
    strength: float,
) -> np.ndarray:
    transparency_weight = np.clip((0.985 - alpha) / 0.82, 0.0, 1.0)
    reduction = screen_likelihood * transparency_weight * strength
    return np.clip(alpha * (1.0 - reduction), 0.0, 1.0)


def method_a_edge_despill(
    rgb: np.ndarray,
    alpha: np.ndarray,
    screen_likelihood: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    result_rgb = despill_rgb(rgb, alpha, screen_likelihood, strength=1.22)
    result_alpha = cleanup_alpha(alpha, screen_likelihood, strength=0.58)
    return result_rgb, result_alpha


def method_b_screen_unmix(
    rgb: np.ndarray,
    alpha: np.ndarray,
    screen_field: np.ndarray,
    screen_likelihood: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    maps = edge_maps(alpha)
    alpha_3 = alpha[..., None]
    safe_alpha = np.maximum(alpha_3, 0.16)
    estimated = (rgb - (1.0 - alpha_3) * screen_field) / safe_alpha
    estimated = np.clip(estimated, 0.0, 1.0)

    delta = np.clip(estimated - rgb, -0.26, 0.26)
    reliable_alpha = smoothstep(0.10, 0.34, alpha)
    screen_signal = green_spill_signal(rgb, screen_likelihood)
    blend = maps["edge_weight"] * screen_signal * reliable_alpha * 0.96
    result_rgb = np.clip(rgb + delta * blend[..., None], 0.0, 1.0)
    result_rgb = limit_new_magenta(rgb, result_rgb)
    result_rgb = despill_rgb(result_rgb, alpha, screen_likelihood, strength=0.76)
    result_alpha = cleanup_alpha(alpha, screen_likelihood, strength=0.46)
    return result_rgb, result_alpha


def border_connected_screen(screen_likelihood: np.ndarray) -> np.ndarray:
    screen_binary = (screen_likelihood >= 0.58).astype(np.uint8)
    component_count, labels = cv2.connectedComponents(screen_binary, connectivity=8)
    if component_count <= 1:
        return np.zeros_like(screen_binary, dtype=bool)
    border_labels = np.unique(
        np.concatenate(
            (
                labels[0, :],
                labels[-1, :],
                labels[:, 0],
                labels[:, -1],
            )
        )
    )
    border_labels = border_labels[border_labels != 0]
    if border_labels.size == 0:
        return np.zeros_like(screen_binary, dtype=bool)
    return np.isin(labels, border_labels)


def normalized_blur_color(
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


def method_c_hybrid_refine(
    rgb: np.ndarray,
    alpha: np.ndarray,
    screen_likelihood: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    maps = edge_maps(alpha)
    connected_screen = border_connected_screen(screen_likelihood)
    screen_signal = green_spill_signal(rgb, screen_likelihood)
    core_weights = smoothstep(0.94, 0.995, alpha)
    core_weights *= 1.0 - connected_screen.astype(np.float32) * screen_likelihood * 0.90
    local_small, small_support = normalized_blur_color(rgb, core_weights, sigma=7.0)
    local_large, _ = normalized_blur_color(rgb, core_weights, sigma=20.0)
    support_blend = smoothstep(0.008, 0.05, small_support)
    local_color = (
        local_large * (1.0 - support_blend[..., None])
        + local_small * support_blend[..., None]
    )
    local_green_excess = local_color[..., 1] - np.maximum(
        local_color[..., 0],
        local_color[..., 2],
    )
    real_green_protection = smoothstep(0.025, 0.11, local_green_excess)

    transition_control = np.clip((0.994 - alpha) / 0.84, 0.0, 1.0)
    reduction = (
        screen_signal
        * transition_control
        * 0.84
        * (1.0 - 0.78 * real_green_protection)
    )
    connected_reduction = (
        connected_screen.astype(np.float32)
        * screen_likelihood
        * np.clip((0.997 - alpha) / 0.64, 0.0, 1.0)
        * 0.96
    )
    hard_edge_reduction = (
        connected_screen.astype(np.float32)
        * screen_likelihood
        * np.clip(1.0 - maps["boundary_distance"] / 11.0, 0.0, 1.0)
        * 0.72
        * (1.0 - 0.85 * real_green_protection)
    )
    reduction = np.maximum.reduce((reduction, connected_reduction, hard_edge_reduction))
    result_alpha = np.clip(alpha * (1.0 - reduction), 0.0, 1.0)

    faint_connected = connected_screen & (alpha < 0.38)
    result_alpha[faint_connected] *= 0.08
    softly_smoothed = cv2.GaussianBlur(result_alpha, (0, 0), sigmaX=0.65, sigmaY=0.65)
    smooth_weight = np.clip(4.0 * result_alpha * (1.0 - result_alpha), 0.0, 1.0) * 0.18
    result_alpha = result_alpha * (1.0 - smooth_weight) + softly_smoothed * smooth_weight

    translucent_repair = np.clip((0.998 - alpha) / 0.88, 0.0, 1.0)
    opaque_edge_repair = np.clip(
        1.0 - maps["boundary_distance"] / 12.0,
        0.0,
        1.0,
    ) * 0.72
    repair_weight = (
        maps["edge_weight"]
        * screen_signal
        * np.maximum(translucent_repair, opaque_edge_repair)
        * 0.96
        * (1.0 - 0.90 * real_green_protection)
    )
    repaired = rgb * (1.0 - repair_weight[..., None]) + local_color * repair_weight[..., None]
    delta = np.clip(repaired - rgb, -0.24, 0.24)
    result_rgb = np.clip(rgb + delta, 0.0, 1.0)
    result_rgb = limit_new_magenta(rgb, result_rgb, max_gain=0.045)
    result_rgb = despill_rgb(
        result_rgb,
        result_alpha,
        screen_likelihood,
        strength=0.72,
        protection=real_green_protection * 0.92,
    )

    protected_core = (alpha >= 0.995) & (maps["inside_distance"] >= 16.0)
    result_rgb[protected_core] = rgb[protected_core]
    result_alpha[protected_core] = alpha[protected_core]
    return result_rgb, np.clip(result_alpha, 0.0, 1.0)


def composite_solid(
    rgb: np.ndarray,
    alpha: np.ndarray,
    background: tuple[int, int, int],
) -> Image.Image:
    background_array = np.asarray(background, dtype=np.float32) / 255.0
    output = rgb * alpha[..., None] + background_array * (1.0 - alpha[..., None])
    return Image.fromarray(np.round(np.clip(output, 0.0, 1.0) * 255.0).astype(np.uint8), "RGB")


def place_subject(
    rgba: Image.Image,
    canvas_size: tuple[int, int],
    max_fraction: float = 0.82,
    bottom_fraction: float = 0.94,
) -> Image.Image:
    scale = min(
        canvas_size[0] * max_fraction / rgba.width,
        canvas_size[1] * max_fraction / rgba.height,
    )
    resized = rgba.resize(
        (max(1, round(rgba.width * scale)), max(1, round(rgba.height * scale))),
        Image.Resampling.LANCZOS,
    )
    canvas = Image.new("RGBA", canvas_size, (0, 0, 0, 0))
    x = (canvas_size[0] - resized.width) // 2
    y = round(canvas_size[1] * bottom_fraction - resized.height)
    canvas.alpha_composite(resized, (x, y))
    return canvas


def add_soft_shadow(background: Image.Image, subject: Image.Image) -> Image.Image:
    alpha = subject.getchannel("A")
    shadow_alpha = alpha.filter(ImageFilter.GaussianBlur(radius=18))
    shadow_alpha = shadow_alpha.point(lambda value: round(value * 0.16))
    shadow = Image.new("RGBA", background.size, (28, 24, 22, 0))
    shadow.putalpha(shadow_alpha)
    shifted = Image.new("RGBA", background.size, (0, 0, 0, 0))
    shifted.alpha_composite(shadow, (12, 16))
    return Image.alpha_composite(background, shifted)


def composite_real_background(
    rgb: np.ndarray,
    alpha: np.ndarray,
    background_path: Path,
) -> Image.Image:
    rgba = Image.fromarray(
        np.round(np.dstack((rgb, alpha)) * 255.0).astype(np.uint8),
        "RGBA",
    )
    background = Image.open(background_path).convert("RGBA")
    subject = place_subject(rgba, background.size)
    with_shadow = add_soft_shadow(background, subject)
    return Image.alpha_composite(with_shadow, subject).convert("RGB")


def green_metrics(
    baseline_rgb: np.ndarray,
    baseline_alpha: np.ndarray,
    rgb: np.ndarray,
    alpha: np.ndarray,
    screen_likelihood: np.ndarray,
) -> dict[str, float | int]:
    maps = edge_maps(baseline_alpha)
    transition = (baseline_alpha > 0.05) & (baseline_alpha < 0.95)
    near_edge = (baseline_alpha >= 0.5) & (maps["inside_distance"] <= 12.0)
    core = (baseline_alpha >= 0.98) & (maps["inside_distance"] >= 30.0)
    visible = baseline_alpha > 0.05

    green_excess = (rgb[..., 1] - np.maximum(rgb[..., 0], rgb[..., 2])) * 255.0
    before_magenta = (
        np.maximum(baseline_rgb[..., 0], baseline_rgb[..., 2]) - baseline_rgb[..., 1]
    )
    after_magenta = np.maximum(rgb[..., 0], rgb[..., 2]) - rgb[..., 1]
    induced_magenta = np.maximum(
        np.maximum(after_magenta, 0.0) - np.maximum(before_magenta, 0.0),
        0.0,
    ) * 255.0
    rgb_change = np.abs(rgb - baseline_rgb).mean(axis=2) * 255.0

    before_gray = cv2.cvtColor(
        np.round(np.clip(baseline_rgb, 0.0, 1.0) * 255.0).astype(np.uint8),
        cv2.COLOR_RGB2GRAY,
    ).astype(np.float32)
    after_gray = cv2.cvtColor(
        np.round(np.clip(rgb, 0.0, 1.0) * 255.0).astype(np.uint8),
        cv2.COLOR_RGB2GRAY,
    ).astype(np.float32)
    before_grad = cv2.magnitude(
        cv2.Sobel(before_gray, cv2.CV_32F, 1, 0, ksize=3),
        cv2.Sobel(before_gray, cv2.CV_32F, 0, 1, ksize=3),
    )
    after_grad = cv2.magnitude(
        cv2.Sobel(after_gray, cv2.CV_32F, 1, 0, ksize=3),
        cv2.Sobel(after_gray, cv2.CV_32F, 0, 1, ksize=3),
    )

    def masked_mean(values: np.ndarray, mask: np.ndarray) -> float:
        return float(values[mask].mean()) if bool(mask.any()) else 0.0

    transition_green = np.maximum(green_excess[transition], 0.0)
    transition_over_15 = (
        float((green_excess[transition] > 15.0).mean() * 100.0)
        if bool(transition.any())
        else 0.0
    )
    detail_ratio = masked_mean(after_grad, transition) / max(
        masked_mean(before_grad, transition),
        1e-5,
    )

    return {
        "transition_pixels": int(transition.sum()),
        "transition_positive_green_mean": round(
            float(transition_green.mean()) if transition_green.size else 0.0,
            4,
        ),
        "transition_green_p90": round(
            float(np.percentile(green_excess[transition], 90.0))
            if bool(transition.any())
            else 0.0,
            4,
        ),
        "transition_green_over_15_percent": round(transition_over_15, 4),
        "near_edge_positive_green_mean": round(
            masked_mean(np.maximum(green_excess, 0.0), near_edge),
            4,
        ),
        "induced_magenta_transition_mean": round(
            masked_mean(induced_magenta, transition),
            4,
        ),
        "induced_magenta_transition_p95": round(
            float(np.percentile(induced_magenta[transition], 95.0))
            if bool(transition.any())
            else 0.0,
            4,
        ),
        "rgb_change_visible_mean": round(masked_mean(rgb_change, visible), 4),
        "rgb_change_transition_mean": round(masked_mean(rgb_change, transition), 4),
        "rgb_change_core_mean": round(masked_mean(rgb_change, core), 6),
        "alpha_mae": round(float(np.abs(alpha - baseline_alpha).mean()), 7),
        "alpha_area_ratio": round(
            float(alpha.sum() / max(baseline_alpha.sum(), 1e-5)),
            6,
        ),
        "screen_residue": round(float((alpha * screen_likelihood).mean()), 7),
        "transition_detail_ratio": round(float(detail_ratio), 6),
    }


def aggregate_metrics(
    per_subject: dict[str, dict[str, dict[str, float | int]]]
) -> dict[str, dict[str, float]]:
    aggregate: dict[str, dict[str, float]] = {}
    metric_names = [
        "transition_positive_green_mean",
        "transition_green_over_15_percent",
        "near_edge_positive_green_mean",
        "induced_magenta_transition_mean",
        "rgb_change_visible_mean",
        "rgb_change_transition_mean",
        "rgb_change_core_mean",
        "alpha_mae",
        "alpha_area_ratio",
        "screen_residue",
        "transition_detail_ratio",
    ]
    for method in METHOD_ORDER:
        aggregate[method] = {}
        for metric_name in metric_names:
            values = [
                float(subject_metrics[method][metric_name])
                for subject_metrics in per_subject.values()
            ]
            aggregate[method][metric_name] = round(float(np.mean(values)), 6)
    return aggregate


def automatic_ranking(aggregate: dict[str, dict[str, float]]) -> list[dict[str, float | str]]:
    baseline = aggregate["baseline"]
    ranking = []
    for method in METHOD_ORDER[1:]:
        metrics = aggregate[method]
        spill_ratio = metrics["transition_positive_green_mean"] / max(
            baseline["transition_positive_green_mean"],
            1e-5,
        )
        over_ratio = metrics["transition_green_over_15_percent"] / max(
            baseline["transition_green_over_15_percent"],
            1e-5,
        )
        residue_ratio = metrics["screen_residue"] / max(
            baseline["screen_residue"],
            1e-5,
        )
        spill_score = np.clip(
            1.0 - (0.50 * spill_ratio + 0.25 * over_ratio + 0.25 * residue_ratio),
            0.0,
            1.0,
        )
        magenta_score = math.exp(
            -metrics["induced_magenta_transition_mean"] / 7.0
        )
        alpha_score = math.exp(
            -abs(metrics["alpha_area_ratio"] - 1.0) / 0.055
        )
        detail_score = math.exp(
            -abs(math.log(max(metrics["transition_detail_ratio"], 1e-5))) / 0.33
        )
        core_score = math.exp(-metrics["rgb_change_core_mean"] / 0.3)
        score = 100.0 * (
            0.42 * spill_score
            + 0.20 * magenta_score
            + 0.15 * alpha_score
            + 0.13 * detail_score
            + 0.10 * core_score
        )
        ranking.append(
            {
                "method": method,
                "automatic_quality_score": round(float(score), 3),
                "spill_score": round(float(spill_score), 4),
                "magenta_score": round(float(magenta_score), 4),
                "alpha_score": round(float(alpha_score), 4),
                "detail_score": round(float(detail_score), 4),
                "core_score": round(float(core_score), 4),
            }
        )
    return sorted(ranking, key=lambda item: item["automatic_quality_score"], reverse=True)


def fit_tile(image: Image.Image, tile_size: tuple[int, int]) -> Image.Image:
    return ImageOps.fit(image, tile_size, method=Image.Resampling.LANCZOS)


def build_comparison_sheet(
    subject_names: list[str],
    images: dict[str, dict[str, Image.Image]],
    path: Path,
    tile_size: tuple[int, int] = (300, 417),
) -> None:
    label_height = 28
    row_label_width = 112
    width = row_label_width + len(METHOD_ORDER) * tile_size[0]
    height = label_height + len(subject_names) * tile_size[1]
    canvas = Image.new("RGB", (width, height), (244, 244, 241))
    draw = ImageDraw.Draw(canvas)
    for column, method in enumerate(METHOD_ORDER):
        draw.text(
            (row_label_width + column * tile_size[0] + 8, 8),
            METHOD_LABELS[method],
            fill=(20, 20, 20),
        )
    for row, subject_name in enumerate(subject_names):
        top = label_height + row * tile_size[1]
        draw.text((6, top + 8), subject_name, fill=(20, 20, 20))
        for column, method in enumerate(METHOD_ORDER):
            tile = fit_tile(images[subject_name][method], tile_size)
            canvas.paste(tile, (row_label_width + column * tile_size[0], top))
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path, quality=94)


def highest_spill_box(
    rgb: np.ndarray,
    alpha: np.ndarray,
    crop_size: int = 360,
) -> tuple[int, int, int, int]:
    maps = edge_maps(alpha)
    green_excess = np.maximum(
        rgb[..., 1] - np.maximum(rgb[..., 0], rgb[..., 2]),
        0.0,
    )
    hard = (alpha >= 0.5).astype(np.uint8)
    component_count, labels, stats, _ = cv2.connectedComponentsWithStats(
        hard,
        connectivity=8,
    )
    main_subject = np.zeros_like(hard, dtype=bool)
    if component_count > 1:
        largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        main_subject = labels == largest
        main_subject = cv2.dilate(
            main_subject.astype(np.uint8),
            np.ones((31, 31), dtype=np.uint8),
        ).astype(bool)
    score = green_excess * maps["edge_weight"] * main_subject
    border = max(12, round(min(alpha.shape) * 0.025))
    score[:border, :] = 0.0
    score[-border:, :] = 0.0
    score[:, :border] = 0.0
    score[:, -border:] = 0.0
    score = cv2.GaussianBlur(score, (0, 0), sigmaX=24.0, sigmaY=24.0)
    y, x = np.unravel_index(int(np.argmax(score)), score.shape)
    half = crop_size // 2
    left = int(np.clip(x - half, 0, max(rgb.shape[1] - crop_size, 0)))
    top = int(np.clip(y - half, 0, max(rgb.shape[0] - crop_size, 0)))
    return left, top, min(left + crop_size, rgb.shape[1]), min(top + crop_size, rgb.shape[0])


def build_zoom_sheet(
    subject_names: list[str],
    method_images: dict[str, dict[str, Image.Image]],
    boxes: dict[str, tuple[int, int, int, int]],
    path: Path,
    tile_size: tuple[int, int] = (300, 300),
) -> None:
    cropped: dict[str, dict[str, Image.Image]] = {}
    for subject_name in subject_names:
        cropped[subject_name] = {}
        for method in METHOD_ORDER:
            crop = method_images[subject_name][method].crop(boxes[subject_name])
            cropped[subject_name][method] = crop.resize(tile_size, Image.Resampling.LANCZOS)
    build_comparison_sheet(subject_names, cropped, path, tile_size=tile_size)


def run_cuda_inference(args: argparse.Namespace, inference_dir: Path) -> dict[str, object]:
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is required for this experiment, but torch.cuda.is_available() is false.")
    device = torch.device("cuda")
    torch.set_float32_matmul_precision("high")
    use_half = True

    full_dir = inference_dir / "full_pass"
    crop_dir = inference_dir / "grid_crops"
    full_dir.mkdir(parents=True, exist_ok=True)
    crop_dir.mkdir(parents=True, exist_ok=True)

    load_started = time.perf_counter()
    birefnet = AutoModelForImageSegmentation.from_pretrained(
        str(args.model_dir),
        trust_remote_code=True,
        local_files_only=True,
    ).to(device)
    birefnet.eval()
    birefnet.half()

    checkpoint = torch.load(args.checkpoint, map_location="cpu", weights_only=True)
    refiner = Refiner().to(device)
    refiner.load_state_dict(
        checkpoint["model"]
        if isinstance(checkpoint, dict) and "model" in checkpoint
        else checkpoint
    )
    refiner.eval()
    model_load_seconds = time.perf_counter() - load_started

    row = process_image(
        "04_full_grid",
        args.input,
        full_dir,
        crop_dir,
        birefnet,
        refiner,
        device,
        args.input_size,
        use_half,
    )
    summary = {
        "ok": True,
        "device": str(device),
        "gpu": torch.cuda.get_device_name(0),
        "torch": torch.__version__,
        "cuda_runtime": torch.version.cuda,
        "input_size": args.input_size,
        "model_dir": str(args.model_dir.resolve()),
        "checkpoint": str(args.checkpoint.resolve()),
        "input": str(args.input.resolve()),
        "model_load_seconds": round(model_load_seconds, 4),
        "image": row,
    }
    (inference_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return summary


def write_report(
    output_dir: Path,
    inference_summary: dict[str, object],
    aggregate: dict[str, dict[str, float]],
    ranking: list[dict[str, float | str]],
) -> None:
    lines = [
        "# Cutout 1.1 Green-Screen Three-Way Comparison",
        "",
        "## Experiment",
        "",
        f"- GPU: {inference_summary.get('gpu', 'reused inference')}",
        f"- Input size: {inference_summary.get('input_size', 'reused inference')}",
        "- One Cutout 1.1 pass over the complete four-grid image.",
        "- All methods use the exact same Cutout alpha prediction.",
        "",
        "## Methods",
        "",
        "- A: conservative edge despill plus light alpha cleanup.",
        "- B: constrained foreground reconstruction using a fitted green-screen field.",
        "- C: Cutout/chroma hybrid alpha refinement plus local foreground color propagation.",
        "",
        "## Automatic Ranking",
        "",
        "| Rank | Method | Score | Green mean | Green >15% | Magenta gain | Alpha area | Detail ratio |",
        "|---:|---|---:|---:|---:|---:|---:|---:|",
    ]
    for rank, item in enumerate(ranking, 1):
        method = str(item["method"])
        metrics = aggregate[method]
        lines.append(
            f"| {rank} | {method} | {item['automatic_quality_score']} | "
            f"{metrics['transition_positive_green_mean']:.3f} | "
            f"{metrics['transition_green_over_15_percent']:.3f} | "
            f"{metrics['induced_magenta_transition_mean']:.3f} | "
            f"{metrics['alpha_area_ratio']:.4f} | "
            f"{metrics['transition_detail_ratio']:.4f} |"
        )
    lines.extend(
        (
            "",
            "The automatic score is a screening aid, not ground truth. Final selection must use the",
            "light, dark, magenta, real-background, and worst-edge zoom comparison images.",
            "",
        )
    )
    (output_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    args = parse_args()
    output_dir = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)
    inference_dir = (
        args.reuse_inference_dir
        if args.reuse_inference_dir is not None
        else output_dir / "cuda_inference"
    )

    if args.reuse_inference_dir is None:
        inference_summary = run_cuda_inference(args, inference_dir)
    else:
        summary_path = inference_dir / "summary.json"
        inference_summary = (
            json.loads(summary_path.read_text(encoding="utf-8"))
            if summary_path.exists()
            else {"gpu": "reused inference", "input_size": args.input_size}
        )

    crop_dir = inference_dir / "grid_crops" / "04_full_grid"
    source_paths = sorted(crop_dir.glob("*_source.jpg"))
    if len(source_paths) != 4:
        raise RuntimeError(f"Expected four source crops in {crop_dir}, found {len(source_paths)}.")

    per_subject_metrics: dict[str, dict[str, dict[str, float | int]]] = {}
    method_arrays: dict[str, dict[str, tuple[np.ndarray, np.ndarray]]] = {}
    screen_models: dict[str, dict[str, object]] = {}
    solid_comparisons: dict[str, dict[str, dict[str, Image.Image]]] = {
        name: {} for name in SOLID_BACKGROUNDS
    }
    real_comparisons: dict[str, dict[str, Image.Image]] = {}
    zoom_boxes: dict[str, tuple[int, int, int, int]] = {}

    for source_path in source_paths:
        prefix = source_path.name.removesuffix("_source.jpg")
        subject_name = prefix.removeprefix("04_full_grid_")
        alpha_path = crop_dir / f"{prefix}_alpha.png"
        rgb = to_float_rgb(source_path)
        alpha = to_float_alpha(alpha_path)
        screen_model = fit_screen_model(rgb, alpha)
        screen_field = np.asarray(screen_model.pop("field"))
        screen_likelihood = np.asarray(screen_model.pop("likelihood"))
        candidate_mask = np.asarray(screen_model.pop("candidate_mask"))
        screen_models[subject_name] = screen_model

        diagnostics_dir = output_dir / "diagnostics"
        diagnostics_dir.mkdir(parents=True, exist_ok=True)
        Image.fromarray(
            np.round(screen_likelihood * 255.0).astype(np.uint8),
            "L",
        ).save(diagnostics_dir / f"{subject_name}_screen_likelihood.png")
        Image.fromarray(
            np.round(screen_field * 255.0).astype(np.uint8),
            "RGB",
        ).save(diagnostics_dir / f"{subject_name}_screen_field.png")
        Image.fromarray(
            np.where(candidate_mask, 255, 0).astype(np.uint8),
            "L",
        ).save(diagnostics_dir / f"{subject_name}_screen_candidates.png")

        methods = {
            "baseline": (rgb.copy(), alpha.copy()),
            "A_edge_despill": method_a_edge_despill(rgb, alpha, screen_likelihood),
            "B_screen_unmix": method_b_screen_unmix(
                rgb,
                alpha,
                screen_field,
                screen_likelihood,
            ),
            "C_hybrid_refine": method_c_hybrid_refine(
                rgb,
                alpha,
                screen_likelihood,
            ),
        }
        method_arrays[subject_name] = methods
        per_subject_metrics[subject_name] = {}
        zoom_boxes[subject_name] = highest_spill_box(rgb, alpha)

        for method, (method_rgb, method_alpha) in methods.items():
            save_rgba(
                method_rgb,
                method_alpha,
                output_dir / "methods" / method / f"{subject_name}.png",
            )
            per_subject_metrics[subject_name][method] = green_metrics(
                rgb,
                alpha,
                method_rgb,
                method_alpha,
                screen_likelihood,
            )
            for background_name, background in SOLID_BACKGROUNDS.items():
                solid_comparisons[background_name].setdefault(subject_name, {})[method] = (
                    composite_solid(method_rgb, method_alpha, background)
                )

            if args.background_dir is not None:
                background_name = REAL_BACKGROUND_NAMES[subject_name]
                real_comparisons.setdefault(subject_name, {})[method] = composite_real_background(
                    method_rgb,
                    method_alpha,
                    args.background_dir / background_name,
                )

    subject_names = sorted(method_arrays)
    comparison_dir = output_dir / "comparisons"
    for background_name, images in solid_comparisons.items():
        build_comparison_sheet(
            subject_names,
            images,
            comparison_dir / f"01_{background_name}_comparison.jpg",
        )
        build_zoom_sheet(
            subject_names,
            images,
            zoom_boxes,
            comparison_dir / f"02_{background_name}_worst_edge_zoom.jpg",
        )
    if real_comparisons:
        build_comparison_sheet(
            subject_names,
            real_comparisons,
            comparison_dir / "03_real_background_comparison.jpg",
            tile_size=(300, 450),
        )

    aggregate = aggregate_metrics(per_subject_metrics)
    ranking = automatic_ranking(aggregate)
    metrics_payload = {
        "inference": inference_summary,
        "screen_models": screen_models,
        "zoom_boxes": {name: list(box) for name, box in zoom_boxes.items()},
        "per_subject": per_subject_metrics,
        "aggregate": aggregate,
        "automatic_ranking": ranking,
    }
    (output_dir / "metrics.json").write_text(
        json.dumps(metrics_payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    write_report(output_dir, inference_summary, aggregate, ranking)
    print(
        json.dumps(
            {
                "ok": True,
                "output_dir": str(output_dir.resolve()),
                "automatic_ranking": ranking,
                "aggregate": aggregate,
            },
            ensure_ascii=False,
            indent=2,
        ),
        flush=True,
    )


if __name__ == "__main__":
    main()
