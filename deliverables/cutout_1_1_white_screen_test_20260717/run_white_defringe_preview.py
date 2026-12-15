from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps


METHODS = ("W0_baseline", "W1_white_screen_unmix", "W2_hybrid_defringe")
BACKGROUNDS = {
    "black": (0, 0, 0),
    "deep_blue_gray": (28, 42, 56),
    "magenta_red": (196, 0, 74),
    "light_gray": (214, 217, 221),
}


def smoothstep(low: float, high: float, value: np.ndarray) -> np.ndarray:
    scaled = np.clip((value - low) / max(high - low, 1e-6), 0.0, 1.0)
    return scaled * scaled * (3.0 - 2.0 * scaled)


def load_preview(source_path: Path, alpha_path: Path, max_side: int) -> tuple[np.ndarray, np.ndarray]:
    source = ImageOps.exif_transpose(Image.open(source_path)).convert("RGB")
    alpha = Image.open(alpha_path).convert("L")
    scale = min(1.0, max_side / max(source.size))
    size = (max(1, round(source.width * scale)), max(1, round(source.height * scale)))
    source = source.resize(size, Image.Resampling.LANCZOS)
    alpha = alpha.resize(size, Image.Resampling.BILINEAR)
    rgb_array = np.asarray(source, dtype=np.float32) / 255.0
    alpha_array = np.asarray(alpha, dtype=np.float32) / 255.0
    return rgb_array, alpha_array


def fit_white_screen_model(rgb: np.ndarray, alpha: np.ndarray) -> dict[str, object]:
    height, width = alpha.shape
    border_width = max(12, round(min(height, width) * 0.08))
    border = np.zeros(alpha.shape, dtype=bool)
    border[:border_width, :] = True
    border[-border_width:, :] = True
    border[:, :border_width] = True
    border[:, -border_width:] = True

    brightness = rgb.mean(axis=2)
    channel_spread = rgb.max(axis=2) - rgb.min(axis=2)
    white_like = (brightness > 0.72) & (channel_spread < 0.15)
    candidates = (alpha < 0.025) & white_like
    if int(candidates.sum()) < 1500:
        candidates = (alpha < 0.08) & white_like & border
    if int(candidates.sum()) < 500:
        cutoff = float(np.percentile(alpha, 15.0))
        candidates = (alpha <= cutoff) & border
    if int(candidates.sum()) < 100:
        raise RuntimeError("Could not estimate the white-screen color field.")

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
    indices = np.flatnonzero(candidates)
    if indices.size > 50000:
        step = max(1, indices.size // 50000)
        indices = indices[::step][:50000]
    design = features.reshape(-1, features.shape[-1])[indices]
    values = rgb.reshape(-1, 3)[indices]
    coefficients, _, _, _ = np.linalg.lstsq(design, values, rcond=None)
    residual = np.linalg.norm(design @ coefficients - values, axis=1)
    keep = residual <= float(np.percentile(residual, 90.0))
    if int(keep.sum()) >= 100:
        coefficients, _, _, _ = np.linalg.lstsq(design[keep], values[keep], rcond=None)

    field = np.clip(features @ coefficients, 0.0, 1.0).astype(np.float32)
    distance = np.linalg.norm(rgb - field, axis=2)
    candidate_distance = distance[candidates]
    low = max(float(np.percentile(candidate_distance, 88.0)), 0.012)
    high = max(float(np.percentile(candidate_distance, 99.5)) + 0.075, low + 0.09)
    return {
        "field": field,
        "distance_low": low,
        "distance_high": high,
        "candidate_pixels": int(candidates.sum()),
        "screen_rgb": [
            round(float(channel * 255.0), 2)
            for channel in np.median(rgb[candidates], axis=0)
        ],
    }


def screen_similarity(
    rgb: np.ndarray,
    field: np.ndarray,
    low: float,
    high: float,
) -> np.ndarray:
    distance = np.linalg.norm(rgb - field, axis=2)
    brightness = rgb.mean(axis=2)
    channel_spread = rgb.max(axis=2) - rgb.min(axis=2)
    color_gate = (1.0 - smoothstep(0.12, 0.32, channel_spread)) * smoothstep(0.58, 0.84, brightness)
    return np.clip((1.0 - smoothstep(low, high, distance)) * (0.35 + 0.65 * color_gate), 0.0, 1.0)


def edge_maps(alpha: np.ndarray) -> dict[str, np.ndarray]:
    hard = (alpha >= 0.5).astype(np.uint8)
    inside_distance = cv2.distanceTransform(hard, cv2.DIST_L2, 5)
    outside_distance = cv2.distanceTransform(1 - hard, cv2.DIST_L2, 5)
    boundary_distance = np.where(hard > 0, inside_distance, outside_distance)
    transition = np.sqrt(np.clip(4.0 * alpha * (1.0 - alpha), 0.0, 1.0))
    opaque_edge = np.clip(1.0 - boundary_distance / 16.0, 0.0, 1.0) * 0.75
    edge_weight = np.maximum(transition, opaque_edge)
    edge_weight *= alpha > 0.008
    return {
        "inside_distance": inside_distance,
        "boundary_distance": boundary_distance,
        "edge_weight": edge_weight.astype(np.float32),
    }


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


def border_connected_low_alpha(similarity: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    binary = ((similarity >= 0.70) & (alpha < 0.42)).astype(np.uint8)
    count, labels = cv2.connectedComponents(binary, connectivity=8)
    if count <= 1:
        return np.zeros(alpha.shape, dtype=bool)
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
    return np.isin(labels, border_labels)


def white_screen_unmix(
    rgb: np.ndarray,
    alpha: np.ndarray,
    field: np.ndarray,
    similarity: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    maps = edge_maps(alpha)
    alpha_3 = alpha[..., None]
    estimated = (rgb - (1.0 - alpha_3) * field) / np.maximum(alpha_3, 0.18)
    estimated = np.clip(estimated, 0.0, 1.0)
    delta = np.clip(estimated - rgb, -0.30, 0.20)
    reliable = smoothstep(0.08, 0.36, alpha)
    translucent = np.clip((0.995 - alpha) / 0.72, 0.0, 1.0)
    blend = maps["edge_weight"] * similarity * reliable * translucent * 0.92
    result = np.clip(rgb + delta * blend[..., None], 0.0, 1.0)
    protected_core = (alpha >= 0.995) & (maps["inside_distance"] >= 14.0)
    result[protected_core] = rgb[protected_core]
    return result, alpha.copy()


def hybrid_defringe(
    rgb: np.ndarray,
    alpha: np.ndarray,
    field: np.ndarray,
    similarity: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    unmixed, _ = white_screen_unmix(rgb, alpha, field, similarity)
    maps = edge_maps(alpha)
    core_weights = smoothstep(0.965, 0.997, alpha)
    local_small, support_small = normalized_blur_color(rgb, core_weights, sigma=6.0)
    local_large, _ = normalized_blur_color(rgb, core_weights, sigma=18.0)
    support = smoothstep(0.008, 0.05, support_small)
    local_color = local_large * (1.0 - support[..., None]) + local_small * support[..., None]

    translucent = np.clip((0.99 - alpha) / 0.78, 0.0, 1.0)
    repair_weight = maps["edge_weight"] * similarity * translucent * support * 0.68
    repaired = unmixed * (1.0 - repair_weight[..., None]) + local_color * repair_weight[..., None]
    delta = np.clip(repaired - rgb, -0.28, 0.22)
    result_rgb = np.clip(rgb + delta, 0.0, 1.0)

    connected = border_connected_low_alpha(similarity, alpha)
    reduction = similarity * maps["edge_weight"] * np.clip((0.76 - alpha) / 0.68, 0.0, 1.0) * 0.22
    reduction = np.maximum(
        reduction,
        connected.astype(np.float32) * np.clip((0.44 - alpha) / 0.38, 0.0, 1.0) * 0.72,
    )
    result_alpha = np.clip(alpha * (1.0 - reduction), 0.0, 1.0)
    faint_connected = connected & (alpha < 0.16)
    result_alpha[faint_connected] *= 0.12
    smoothed = cv2.GaussianBlur(result_alpha, (0, 0), sigmaX=0.55, sigmaY=0.55)
    smooth_weight = np.clip(4.0 * result_alpha * (1.0 - result_alpha), 0.0, 1.0) * 0.12
    result_alpha = result_alpha * (1.0 - smooth_weight) + smoothed * smooth_weight

    protected_core = (alpha >= 0.995) & (maps["inside_distance"] >= 14.0)
    result_rgb[protected_core] = rgb[protected_core]
    result_alpha[protected_core] = alpha[protected_core]
    return result_rgb, np.clip(result_alpha, 0.0, 1.0)


def composite(rgb: np.ndarray, alpha: np.ndarray, background: tuple[int, int, int]) -> Image.Image:
    background_array = np.asarray(background, dtype=np.float32) / 255.0
    output = rgb * alpha[..., None] + background_array * (1.0 - alpha[..., None])
    return Image.fromarray(np.round(np.clip(output, 0.0, 1.0) * 255.0).astype(np.uint8), "RGB")


def rgba_image(rgb: np.ndarray, alpha: np.ndarray) -> Image.Image:
    rgba = np.dstack((np.clip(rgb, 0.0, 1.0), np.clip(alpha, 0.0, 1.0)))
    return Image.fromarray(np.round(rgba * 255.0).astype(np.uint8), "RGBA")


def metrics(
    baseline_rgb: np.ndarray,
    baseline_alpha: np.ndarray,
    rgb: np.ndarray,
    alpha: np.ndarray,
    field: np.ndarray,
    low: float,
    high: float,
) -> dict[str, float | int]:
    maps = edge_maps(baseline_alpha)
    transition = (baseline_alpha > 0.05) & (baseline_alpha < 0.95)
    near_edge = (baseline_alpha >= 0.5) & (maps["inside_distance"] <= 12.0)
    core = (baseline_alpha >= 0.995) & (maps["inside_distance"] >= 20.0)
    visible = baseline_alpha > 0.05
    similarity = screen_similarity(rgb, field, low, high)
    rgb_change = np.abs(rgb - baseline_rgb).mean(axis=2) * 255.0

    before_gray = cv2.cvtColor(
        np.round(np.clip(baseline_rgb, 0.0, 1.0) * 255.0).astype(np.uint8),
        cv2.COLOR_RGB2GRAY,
    ).astype(np.float32)
    after_gray = cv2.cvtColor(
        np.round(np.clip(rgb, 0.0, 1.0) * 255.0).astype(np.uint8),
        cv2.COLOR_RGB2GRAY,
    ).astype(np.float32)
    before_gradient = cv2.magnitude(
        cv2.Sobel(before_gray, cv2.CV_32F, 1, 0, ksize=3),
        cv2.Sobel(before_gray, cv2.CV_32F, 0, 1, ksize=3),
    )
    after_gradient = cv2.magnitude(
        cv2.Sobel(after_gray, cv2.CV_32F, 1, 0, ksize=3),
        cv2.Sobel(after_gray, cv2.CV_32F, 0, 1, ksize=3),
    )

    def masked_mean(values: np.ndarray, mask: np.ndarray) -> float:
        return float(values[mask].mean()) if bool(mask.any()) else 0.0

    return {
        "transition_pixels": int(transition.sum()),
        "transition_screen_similarity": round(masked_mean(similarity, transition), 6),
        "near_edge_screen_similarity": round(masked_mean(similarity, near_edge), 6),
        "rgb_change_visible_mean": round(masked_mean(rgb_change, visible), 4),
        "rgb_change_transition_mean": round(masked_mean(rgb_change, transition), 4),
        "rgb_change_core_mean": round(masked_mean(rgb_change, core), 6),
        "alpha_mae": round(float(np.abs(alpha - baseline_alpha).mean()), 7),
        "alpha_area_ratio": round(float(alpha.sum() / max(baseline_alpha.sum(), 1e-5)), 6),
        "transition_detail_ratio": round(
            masked_mean(after_gradient, transition) / max(masked_mean(before_gradient, transition), 1e-5),
            6,
        ),
    }


def make_comparison(
    method_images: dict[str, Image.Image],
    title: str,
    output_path: Path,
) -> None:
    tile = (560, 560)
    label_height = 30
    canvas = Image.new("RGB", (tile[0] * len(METHODS), tile[1] + label_height), (232, 232, 232))
    draw = ImageDraw.Draw(canvas)
    for index, method in enumerate(METHODS):
        fitted = ImageOps.contain(method_images[method], tile, Image.Resampling.LANCZOS)
        x = index * tile[0] + (tile[0] - fitted.width) // 2
        y = label_height + (tile[1] - fitted.height) // 2
        canvas.paste(fitted, (x, y))
        draw.text((index * tile[0] + 8, 8), method, fill=(0, 0, 0))
    draw.text((canvas.width - 180, 8), title, fill=(0, 0, 0))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, quality=94)


def aggregate(per_image: dict[str, dict[str, dict[str, float | int]]]) -> dict[str, dict[str, float]]:
    result: dict[str, dict[str, float]] = {}
    names = [
        "transition_screen_similarity",
        "near_edge_screen_similarity",
        "rgb_change_visible_mean",
        "rgb_change_transition_mean",
        "rgb_change_core_mean",
        "alpha_mae",
        "alpha_area_ratio",
        "transition_detail_ratio",
    ]
    for method in METHODS:
        result[method] = {}
        for name in names:
            values = [float(methods[method][name]) for methods in per_image.values()]
            result[method][name] = round(float(np.mean(values)), 6)
    return result


def rank(aggregate_metrics: dict[str, dict[str, float]]) -> list[dict[str, float | str]]:
    baseline = aggregate_metrics["W0_baseline"]
    ranking: list[dict[str, float | str]] = []
    for method in METHODS[1:]:
        values = aggregate_metrics[method]
        residue_ratio = values["transition_screen_similarity"] / max(
            baseline["transition_screen_similarity"],
            1e-5,
        )
        residue_score = float(np.clip(1.0 - residue_ratio, 0.0, 1.0))
        alpha_score = math.exp(-abs(values["alpha_area_ratio"] - 1.0) / 0.045)
        detail_score = math.exp(
            -abs(math.log(max(values["transition_detail_ratio"], 1e-5))) / 0.34
        )
        core_score = math.exp(-values["rgb_change_core_mean"] / 0.25)
        score = 100.0 * (
            0.42 * residue_score
            + 0.22 * alpha_score
            + 0.16 * detail_score
            + 0.20 * core_score
        )
        ranking.append(
            {
                "method": method,
                "automatic_quality_score": round(score, 3),
                "residue_score": round(residue_score, 4),
                "alpha_score": round(alpha_score, 4),
                "detail_score": round(detail_score, 4),
                "core_score": round(core_score, 4),
            }
        )
    return sorted(ranking, key=lambda item: float(item["automatic_quality_score"]), reverse=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline-summary", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--max-side", type=int, default=2048)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    summary = json.loads(args.baseline_summary.read_text(encoding="utf-8"))
    args.output_dir.mkdir(parents=True, exist_ok=True)
    per_image_metrics: dict[str, dict[str, dict[str, float | int]]] = {}
    screen_models: dict[str, dict[str, object]] = {}

    for index, row in enumerate(summary["images"], start=1):
        slug = row["slug"]
        print(json.dumps({"event": "start", "index": index, "slug": slug}), flush=True)
        baseline_rgb, baseline_alpha = load_preview(
            Path(row["source"]),
            Path(row["alpha"]),
            args.max_side,
        )
        model = fit_white_screen_model(baseline_rgb, baseline_alpha)
        field = model["field"]
        low = float(model["distance_low"])
        high = float(model["distance_high"])
        similarity = screen_similarity(baseline_rgb, field, low, high)
        method_data = {
            "W0_baseline": (baseline_rgb.copy(), baseline_alpha.copy()),
            "W1_white_screen_unmix": white_screen_unmix(
                baseline_rgb,
                baseline_alpha,
                field,
                similarity,
            ),
            "W2_hybrid_defringe": hybrid_defringe(
                baseline_rgb,
                baseline_alpha,
                field,
                similarity,
            ),
        }

        per_image_metrics[slug] = {}
        black_comparisons: dict[str, Image.Image] = {}
        magenta_comparisons: dict[str, Image.Image] = {}
        for method, (method_rgb, method_alpha) in method_data.items():
            method_dir = args.output_dir / method
            rgba_dir = method_dir / "rgba"
            alpha_dir = method_dir / "alpha"
            rgba_dir.mkdir(parents=True, exist_ok=True)
            alpha_dir.mkdir(parents=True, exist_ok=True)
            rgba_image(method_rgb, method_alpha).save(
                rgba_dir / f"{slug}_rgba_preview.png",
                compress_level=6,
            )
            Image.fromarray(
                np.round(np.clip(method_alpha, 0.0, 1.0) * 255.0).astype(np.uint8),
                "L",
            ).save(alpha_dir / f"{slug}_alpha_preview.png")

            for background_name, color in BACKGROUNDS.items():
                image = composite(method_rgb, method_alpha, color)
                composite_dir = method_dir / "composites" / background_name
                composite_dir.mkdir(parents=True, exist_ok=True)
                image.save(composite_dir / f"{slug}.jpg", quality=94, subsampling=0)
                if background_name == "black":
                    black_comparisons[method] = image
                elif background_name == "magenta_red":
                    magenta_comparisons[method] = image

            per_image_metrics[slug][method] = metrics(
                baseline_rgb,
                baseline_alpha,
                method_rgb,
                method_alpha,
                field,
                low,
                high,
            )

        make_comparison(
            black_comparisons,
            f"{slug} / black",
            args.output_dir / "comparisons" / f"{slug}_black.jpg",
        )
        make_comparison(
            magenta_comparisons,
            f"{slug} / magenta",
            args.output_dir / "comparisons" / f"{slug}_magenta.jpg",
        )
        screen_models[slug] = {
            "screen_rgb": model["screen_rgb"],
            "distance_low": low,
            "distance_high": high,
            "candidate_pixels": model["candidate_pixels"],
        }
        print(json.dumps({"event": "done", "index": index, "slug": slug}), flush=True)

    aggregate_metrics = aggregate(per_image_metrics)
    result = {
        "ok": True,
        "preview_max_side": args.max_side,
        "source_summary": str(args.baseline_summary.resolve()),
        "methods": list(METHODS),
        "screen_models": screen_models,
        "per_image_metrics": per_image_metrics,
        "aggregate_metrics": aggregate_metrics,
        "ranking": rank(aggregate_metrics),
    }
    (args.output_dir / "summary.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
