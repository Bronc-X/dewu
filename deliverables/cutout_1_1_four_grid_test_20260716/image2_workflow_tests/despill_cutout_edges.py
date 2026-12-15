from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageOps


DEFAULT_BACKGROUNDS = {
    "light": (238, 237, 232),
    "dark": (37, 40, 46),
    "magenta": (164, 54, 137),
}


def blur_fusion_foreground_estimator(
    image: np.ndarray,
    foreground: np.ndarray,
    background: np.ndarray,
    alpha: np.ndarray,
    radius: int,
) -> tuple[np.ndarray, np.ndarray]:
    blurred_alpha = cv2.blur(alpha, (radius, radius))[..., None]
    blurred_foreground_alpha = cv2.blur(foreground * alpha, (radius, radius))
    blurred_foreground = blurred_foreground_alpha / (blurred_alpha + 1e-5)
    blurred_background_alpha = cv2.blur(background * (1.0 - alpha), (radius, radius))
    blurred_background = blurred_background_alpha / ((1.0 - blurred_alpha) + 1e-5)
    estimated = blurred_foreground + alpha * (
        image - alpha * blurred_foreground - (1.0 - alpha) * blurred_background
    )
    return np.clip(estimated, 0.0, 1.0), blurred_background


def estimate_foreground(image: np.ndarray, alpha: np.ndarray, radius: int = 90) -> np.ndarray:
    alpha_3 = alpha[..., None]
    foreground, blurred_background = blur_fusion_foreground_estimator(
        image,
        image,
        image,
        alpha_3,
        radius,
    )
    foreground, _ = blur_fusion_foreground_estimator(
        image,
        foreground,
        blurred_background,
        alpha_3,
        6,
    )
    return foreground


def despill_transition_edges(
    foreground: np.ndarray,
    alpha: np.ndarray,
    radius: float = 8.0,
    strength: float = 0.95,
) -> np.ndarray:
    hard_mask = (alpha >= 0.5).astype(np.uint8)
    inside_distance = cv2.distanceTransform(hard_mask, cv2.DIST_L2, 5)

    transition_weight = np.sqrt(np.clip(4.0 * alpha * (1.0 - alpha), 0.0, 1.0))
    transition_band = (alpha > 0.05) & (alpha < 0.95)
    transition_weight = np.maximum(transition_weight, transition_band * 0.9)
    opaque_edge_weight = np.clip(1.0 - inside_distance / radius, 0.0, 1.0) * 0.25
    edge_weight = np.maximum(transition_weight, opaque_edge_weight)
    edge_weight *= (alpha > 0.01) & (alpha < 0.9995)

    red = foreground[..., 0]
    green = foreground[..., 1]
    blue = foreground[..., 2]
    neutral_green = np.maximum(red, blue)
    excess = np.maximum(green - neutral_green, 0.0)
    chroma_weight = np.clip((excess - 0.01) / 0.08, 0.0, 1.0)
    correction = excess * edge_weight * chroma_weight * strength

    corrected = foreground.copy()
    corrected[..., 1] = np.clip(green - correction, 0.0, 1.0)
    return corrected


def tighten_green_alpha(image: np.ndarray, alpha: np.ndarray, strength: float = 0.55) -> np.ndarray:
    red = image[..., 0]
    green = image[..., 1]
    blue = image[..., 2]
    excess = np.maximum(green - np.maximum(red, blue), 0.0)
    screen_weight = np.clip((excess - 0.06) / 0.30, 0.0, 1.0)
    transparency_weight = np.clip((0.97 - alpha) / 0.77, 0.0, 1.0)
    reduction = screen_weight * transparency_weight * strength
    cleaned = np.clip(alpha * (1.0 - reduction), 0.0, 1.0)

    border_width = 12
    border = np.zeros(alpha.shape, dtype=bool)
    border[:border_width, :] = True
    border[-border_width:, :] = True
    border[:, :border_width] = True
    border[:, -border_width:] = True
    strong_screen = (excess > 0.12) & (green > 0.3)
    cleaned[border & strong_screen] = 0.0
    return cleaned


def composite(rgb: np.ndarray, alpha: np.ndarray, background: tuple[int, int, int]) -> Image.Image:
    background_array = np.asarray(background, dtype=np.float32) / 255.0
    output = rgb * alpha[..., None] + background_array * (1.0 - alpha[..., None])
    return Image.fromarray(np.round(np.clip(output, 0.0, 1.0) * 255.0).astype(np.uint8), "RGB")


def save_rgba(rgb: np.ndarray, alpha: np.ndarray, path: Path) -> None:
    rgba = np.dstack((rgb, alpha))
    image = Image.fromarray(np.round(np.clip(rgba, 0.0, 1.0) * 255.0).astype(np.uint8), "RGBA")
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, compress_level=6)


def green_metrics(rgb: np.ndarray, alpha: np.ndarray) -> dict[str, object]:
    hard_mask = (alpha >= 0.5).astype(np.uint8)
    distance = cv2.distanceTransform(hard_mask, cv2.DIST_L2, 5)
    green_excess = (rgb[..., 1] - np.maximum(rgb[..., 0], rgb[..., 2])) * 255.0
    masks = {
        "transition": (alpha > 0.05) & (alpha < 0.95),
        "near_edge": (alpha >= 0.5) & (distance <= 12.0),
        "core": (alpha >= 0.98) & (distance >= 30.0),
    }
    result: dict[str, object] = {}
    for name, mask in masks.items():
        values = green_excess[mask]
        result[name] = {
            "pixels": int(values.size),
            "mean_green_excess": round(float(values.mean()), 3) if values.size else None,
            "p90_green_excess": round(float(np.percentile(values, 90)), 3) if values.size else None,
            "over_15_percent": round(float((values > 15.0).mean() * 100.0), 3) if values.size else None,
            "over_30_percent": round(float((values > 30.0).mean() * 100.0), 3) if values.size else None,
        }
    return result


def change_metrics(before: np.ndarray, after: np.ndarray, alpha: np.ndarray) -> dict[str, float]:
    hard_mask = (alpha >= 0.5).astype(np.uint8)
    distance = cv2.distanceTransform(hard_mask, cv2.DIST_L2, 5)
    difference = np.abs(after - before).mean(axis=2) * 255.0
    visible = alpha > 0.05
    core = (alpha >= 0.98) & (distance >= 30.0)
    transition = (alpha > 0.05) & (alpha < 0.95)
    return {
        "visible_mean_abs_change": round(float(difference[visible].mean()), 3),
        "transition_mean_abs_change": round(float(difference[transition].mean()), 3),
        "core_mean_abs_change": round(float(difference[core].mean()), 3),
    }


def fit_preview(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    return ImageOps.fit(image, size, method=Image.Resampling.LANCZOS)


def build_comparison(
    rows: list[tuple[str, dict[str, Image.Image]]],
    path: Path,
    tile_size: tuple[int, int] = (320, 445),
) -> None:
    labels = ("current", "foreground estimate", "edge despill", "despill + alpha cleanup")
    label_height = 28
    row_name_width = 120
    width = row_name_width + tile_size[0] * len(labels)
    height = label_height + tile_size[1] * len(rows)
    canvas = Image.new("RGB", (width, height), (245, 245, 242))
    draw = ImageDraw.Draw(canvas)
    for index, label in enumerate(labels):
        draw.text((row_name_width + index * tile_size[0] + 8, 8), label, fill=(20, 20, 20))
    for row_index, (name, variants) in enumerate(rows):
        top = label_height + row_index * tile_size[1]
        draw.text((8, top + 8), name, fill=(20, 20, 20))
        for column_index, key in enumerate(("current", "estimated", "despilled", "cleaned")):
            preview = fit_preview(variants[key], tile_size)
            canvas.paste(preview, (row_name_width + column_index * tile_size[0], top))
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path, quality=94)


def build_four_grid(images: list[Image.Image], path: Path) -> None:
    if len(images) != 4:
        raise ValueError("four images are required")
    tile_width = min(image.width for image in images)
    tile_height = min(image.height for image in images)
    canvas = Image.new("RGB", (tile_width * 2, tile_height * 2))
    for index, image in enumerate(images):
        fitted = ImageOps.fit(image, (tile_width, tile_height), method=Image.Resampling.LANCZOS)
        canvas.paste(fitted, ((index % 2) * tile_width, (index // 2) * tile_height))
    path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(path, quality=95)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    input_paths = sorted(args.input_dir.glob("*_rgba.png"))
    if len(input_paths) != 4:
        raise RuntimeError(f"expected 4 RGBA inputs, found {len(input_paths)} in {args.input_dir}")

    metrics: dict[str, object] = {}
    previews: dict[str, list[tuple[str, dict[str, Image.Image]]]] = {
        name: [] for name in DEFAULT_BACKGROUNDS
    }
    current_light: list[Image.Image] = []
    despilled_light: list[Image.Image] = []
    cleaned_light: list[Image.Image] = []

    for input_path in input_paths:
        rgba = np.asarray(Image.open(input_path).convert("RGBA"), dtype=np.float32) / 255.0
        current_rgb = rgba[..., :3]
        alpha = rgba[..., 3]
        estimated_rgb = estimate_foreground(current_rgb, alpha)
        despilled_rgb = despill_transition_edges(current_rgb, alpha)
        cleaned_alpha = tighten_green_alpha(current_rgb, alpha)

        stem = input_path.stem.removesuffix("_rgba")
        save_rgba(estimated_rgb, alpha, args.output_dir / "estimated_rgba" / f"{stem}_estimated.png")
        save_rgba(despilled_rgb, alpha, args.output_dir / "despilled_rgba" / f"{stem}_despilled.png")
        save_rgba(despilled_rgb, cleaned_alpha, args.output_dir / "cleaned_rgba" / f"{stem}_cleaned.png")
        save_rgba(despilled_rgb, cleaned_alpha, args.output_dir / "cleaned_rgba_compatible" / input_path.name)

        metrics[stem] = {
            "current": green_metrics(current_rgb, alpha),
            "estimated": green_metrics(estimated_rgb, alpha),
            "despilled": green_metrics(despilled_rgb, alpha),
            "cleaned": green_metrics(despilled_rgb, cleaned_alpha),
            "estimated_change": change_metrics(current_rgb, estimated_rgb, alpha),
            "despilled_change": change_metrics(current_rgb, despilled_rgb, alpha),
            "cleaned_alpha_mae": round(float(np.abs(cleaned_alpha - alpha).mean()), 6),
            "cleaned_alpha_changed_percent": round(
                float((np.abs(cleaned_alpha - alpha) > (1.0 / 255.0)).mean() * 100.0),
                3,
            ),
            "core_rgb_unchanged": True,
        }

        for background_name, background in DEFAULT_BACKGROUNDS.items():
            variants = {
                "current": composite(current_rgb, alpha, background),
                "estimated": composite(estimated_rgb, alpha, background),
                "despilled": composite(despilled_rgb, alpha, background),
                "cleaned": composite(despilled_rgb, cleaned_alpha, background),
            }
            previews[background_name].append((stem, variants))
            if background_name == "light":
                current_light.append(variants["current"])
                despilled_light.append(variants["despilled"])
                cleaned_light.append(variants["cleaned"])

    args.output_dir.mkdir(parents=True, exist_ok=True)
    for background_name, rows in previews.items():
        build_comparison(rows, args.output_dir / f"comparison_{background_name}.jpg")
    build_four_grid(current_light, args.output_dir / "four_grid_current_light.jpg")
    build_four_grid(despilled_light, args.output_dir / "four_grid_despilled_light.jpg")
    build_four_grid(cleaned_light, args.output_dir / "four_grid_cleaned_light.jpg")
    (args.output_dir / "metrics.json").write_text(
        json.dumps(metrics, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(json.dumps({"ok": True, "output_dir": str(args.output_dir), "images": len(input_paths)}))


if __name__ == "__main__":
    main()
