from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from app.image_ops.common import open_oriented, save_png
from app.image_ops.grounding import build_grounding_masks
from app.image_ops.optical_match import match_background_optics


def prepare_background(background_path: Path, target_size: tuple[int, int]) -> Image.Image:
    background = open_oriented(background_path).convert("RGB")
    target_w, target_h = target_size
    bg_w, bg_h = background.size
    scale = max(target_w / bg_w, target_h / bg_h)
    resized = background.resize((int(bg_w * scale), int(bg_h * scale)), Image.Resampling.LANCZOS)
    left = (resized.width - target_w) // 2
    top = (resized.height - target_h) // 2
    return resized.crop((left, top, left + target_w, top + target_h))


def _weighted_stats(rgb: np.ndarray, weight: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    weight = np.clip(weight.astype(np.float32), 0, 1)
    total = max(float(weight.sum()), 1.0)
    mean = (rgb * weight[:, :, None]).sum(axis=(0, 1)) / total
    var = (((rgb - mean.reshape(1, 1, 3)) ** 2) * weight[:, :, None]).sum(axis=(0, 1)) / total
    std = np.sqrt(np.maximum(var, 1.0))
    return mean, std


def _match_foreground_to_background(foreground: Image.Image, background: Image.Image) -> Image.Image:
    rgba = np.asarray(foreground.convert("RGBA")).astype(np.float32)
    bg = np.asarray(background.convert("RGB")).astype(np.float32)
    rgb = rgba[:, :, :3]
    original_rgb = rgb.copy()
    alpha = rgba[:, :, 3] / 255.0
    fg_weight = alpha > 0.2
    if fg_weight.sum() < 50:
        return foreground

    ys, _ = np.where(fg_weight)
    top = int(ys.min())
    bottom = int(ys.max())
    local_y = np.indices(alpha.shape)[0]
    lower_context = local_y >= top + int((bottom - top) * 0.22)

    dilated = cv2.dilate((alpha > 0.02).astype(np.uint8), np.ones((45, 45), np.uint8), iterations=1)
    local_bg_weight = (dilated == 1) & (alpha < 0.02) & lower_context
    if local_bg_weight.sum() < 100:
        local_bg_weight = (dilated == 1) & (alpha < 0.02)
    if local_bg_weight.sum() < 100:
        local_bg_weight = alpha < 0.02

    fg_mean, fg_std = _weighted_stats(rgb, fg_weight.astype(np.float32))
    bg_mean, bg_std = _weighted_stats(bg, local_bg_weight.astype(np.float32))

    std_ratio = np.clip(bg_std / np.maximum(fg_std, 1), 0.82, 1.18)
    corrected = (rgb - fg_mean.reshape(1, 1, 3)) * std_ratio.reshape(1, 1, 3) + bg_mean.reshape(1, 1, 3)
    delta = np.clip(corrected - rgb, -48, 48)
    corrected = rgb + delta
    corrected = rgb * 0.44 + corrected * 0.56

    edge = ((alpha > 0.03) & (alpha < 0.96)).astype(np.float32)
    edge = cv2.GaussianBlur(edge, (0, 0), sigmaX=2.2, sigmaY=2.2)
    edge_mix = edge[:, :, None] * 0.50
    rgb = rgb * (1 - edge_mix) + corrected * edge_mix

    rgb[alpha >= 0.998] = original_rgb[alpha >= 0.998]
    rgba[:, :, :3] = np.clip(rgb, 0, 255)
    return Image.fromarray(rgba.astype(np.uint8), mode="RGBA")


def _wrap_edge_light(foreground: Image.Image, background: Image.Image) -> Image.Image:
    rgba = np.asarray(foreground.convert("RGBA")).astype(np.float32)
    bg = np.asarray(background.convert("RGB")).astype(np.float32)
    rgb = rgba[:, :, :3]
    original_rgb = rgb.copy()
    alpha = rgba[:, :, 3] / 255.0

    if (alpha > 0.02).sum() < 50:
        return foreground

    soft_edge = ((alpha > 0.03) & (alpha < 0.998)).astype(np.float32)
    contour = cv2.morphologyEx(
        (alpha > 0.18).astype(np.uint8),
        cv2.MORPH_GRADIENT,
        np.ones((5, 5), np.uint8),
    ).astype(np.float32)
    edge = np.clip(soft_edge + contour, 0, 1)
    edge = cv2.GaussianBlur(edge, (0, 0), sigmaX=1.8, sigmaY=1.8)
    if edge.max() <= 0:
        return foreground

    bg_blur = cv2.GaussianBlur(bg, (0, 0), sigmaX=5.0, sigmaY=5.0)
    fg_luma = rgb[:, :, 0] * 0.2126 + rgb[:, :, 1] * 0.7152 + rgb[:, :, 2] * 0.0722
    bg_luma = bg_blur[:, :, 0] * 0.2126 + bg_blur[:, :, 1] * 0.7152 + bg_blur[:, :, 2] * 0.0722
    luma_delta = np.clip(bg_luma - fg_luma, -20, 8)

    opaque = (alpha >= 0.998).astype(np.float32)
    local_sigma = float(np.clip(min(alpha.shape) * 0.008, 3.0, 18.0))
    local_support = cv2.GaussianBlur(
        opaque,
        (0, 0),
        sigmaX=local_sigma,
        sigmaY=local_sigma,
    )
    local_channels = []
    for channel in range(3):
        numerator = cv2.GaussianBlur(
            rgb[:, :, channel] * opaque,
            (0, 0),
            sigmaX=local_sigma,
            sigmaY=local_sigma,
        )
        local_channels.append(numerator / np.maximum(local_support, 1e-5))
    local_rgb = np.stack(local_channels, axis=2)
    color_delta = rgb - local_rgb
    blue_excess = color_delta[:, :, 2] - np.maximum(
        color_delta[:, :, 0],
        color_delta[:, :, 1],
    )
    green_excess = color_delta[:, :, 1] - np.maximum(
        color_delta[:, :, 0],
        color_delta[:, :, 2],
    )
    chroma_spill = np.clip(
        (np.maximum(blue_excess, green_excess) - 8.0) / 72.0,
        0.0,
        1.0,
    )
    delta_mean = color_delta.mean(axis=2)
    delta_spread = color_delta.max(axis=2) - color_delta.min(axis=2)
    neutral_spill = (
        np.clip((delta_mean - 16.0) / 72.0, 0.0, 1.0)
        * (1.0 - np.clip(delta_spread / 56.0, 0.0, 1.0))
    )
    local_gate = np.clip(local_support * 7.0, 0.0, 1.0)
    contamination = np.maximum(chroma_spill, neutral_spill) * local_gate
    wrap_strength = 0.08 + contamination * 0.26
    luma_strength = 0.12 + contamination * 0.06
    wrap_weight = np.clip(edge * alpha * wrap_strength, 0, 0.34)
    luma_weight = np.clip(edge * alpha * luma_strength, 0, 0.18)
    rgb = (
        rgb * (1 - wrap_weight[:, :, None])
        + bg_blur * wrap_weight[:, :, None]
        + luma_delta[:, :, None] * luma_weight[:, :, None]
    )
    alpha_fade = np.clip((alpha - 0.72) / (0.998 - 0.72), 0.0, 1.0)
    alpha_fade = alpha_fade * alpha_fade * (3.0 - 2.0 * alpha_fade)
    edge_background_wrap = np.clip(
        edge
        * alpha
        * (1.0 - alpha_fade)
        * 0.30,
        0.0,
        0.24,
    )
    rgb = (
        rgb * (1.0 - edge_background_wrap[:, :, None])
        + bg_blur * edge_background_wrap[:, :, None]
    )
    rgb[alpha >= 0.998] = original_rgb[alpha >= 0.998]
    rgba[:, :, :3] = np.clip(rgb, 0, 255)
    return Image.fromarray(rgba.astype(np.uint8), mode="RGBA")


def composite_foreground(
    rgba_path: Path,
    background_path: Path,
    output_path: Path,
    used_background_path: Path,
) -> dict[str, float | str]:
    foreground = Image.open(rgba_path).convert("RGBA")
    background = prepare_background(background_path, foreground.size)
    background, optical_metrics = match_background_optics(background, foreground)
    matched_foreground = _match_foreground_to_background(foreground, background)
    matched_foreground = _wrap_edge_light(matched_foreground, background)
    result = Image.alpha_composite(background.convert("RGBA"), matched_foreground)
    save_png(result.convert("RGB"), output_path)
    used_background_path.parent.mkdir(parents=True, exist_ok=True)
    save_png(background, used_background_path)
    return optical_metrics.to_dict()


def add_contact_shadow(composite_path: Path, mask_path: Path, output_path: Path) -> None:
    composite = Image.open(composite_path).convert("RGB")
    mask = Image.open(mask_path).convert("L")
    if mask.size != composite.size:
        mask = mask.resize(composite.size, Image.Resampling.BILINEAR)

    masks = build_grounding_masks(mask)
    original = np.asarray(composite, dtype=np.uint8)
    result = original.astype(np.float32)
    for shadow_mask in (
        masks.cast_shadow,
        masks.ambient_occlusion,
        masks.contact_shadow,
    ):
        shadow_alpha = np.asarray(shadow_mask, dtype=np.float32) / 255.0
        result *= (1.0 - shadow_alpha[:, :, None])

    foreground = np.asarray(mask, dtype=np.uint8) > 0
    result = np.clip(np.round(result), 0, 255).astype(np.uint8)
    result[foreground] = original[foreground]
    save_png(Image.fromarray(result, mode="RGB"), output_path)


def harmonize_light(composite_path: Path, output_path: Path) -> None:
    image = Image.open(composite_path).convert("RGB")
    save_png(image, output_path)
