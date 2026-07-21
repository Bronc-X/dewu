from dataclasses import asdict, dataclass

import cv2
import numpy as np
from PIL import Image, ImageFilter

from app.image_ops.grounding import estimate_ground_contacts


@dataclass(frozen=True)
class OpticalMatchMetrics:
    camera_profile: str
    color_shift_a: float
    color_shift_b: float
    luma_shift: float
    foreground_sharpness: float
    background_sharpness_before: float
    background_sharpness_after: float
    target_background_sharpness: float
    foreground_grain: float
    background_grain_before: float
    background_grain_after: float

    def to_dict(self) -> dict[str, float | str]:
        return asdict(self)


def _foreground_context(alpha: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    core = alpha > 0.94
    kernel_size = max(21, int(round(max(alpha.shape) * 0.026)) | 1)
    kernel_size = min(kernel_size, 121)
    dilated = cv2.dilate(core.astype(np.uint8), np.ones((kernel_size, kernel_size), np.uint8))
    ring = (dilated > 0) & (alpha < 0.02)
    ys, _ = np.where(core)
    if len(ys):
        lower_limit = int(np.percentile(ys, 18))
        ring &= np.indices(alpha.shape)[0] >= lower_limit
    if ring.sum() < 100:
        ring = alpha < 0.02
    return core, ring


def _camera_profile(alpha: np.ndarray) -> str:
    analysis = estimate_ground_contacts(alpha)
    left, top, right, bottom = analysis.subject_bbox
    height, width = alpha.shape
    bbox_width = right - left + 1
    if top <= 2 and bbox_width >= width * 0.84 and analysis.ground_y < height * 0.84:
        return "shoe_closeup"
    if top <= 2:
        return "half_body_legs"
    return "full_body"


def _neutral_lab(rgb: np.ndarray, mask: np.ndarray) -> tuple[float, float]:
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    neutral = mask & (hsv[:, :, 1] < 68) & (hsv[:, :, 2] > 35) & (hsv[:, :, 2] < 248)
    if neutral.sum() < 100:
        neutral = mask
    if neutral.sum() < 20:
        return 128.0, 128.0
    return float(np.median(lab[:, :, 1][neutral])), float(np.median(lab[:, :, 2][neutral]))


def _mean_luma(rgb: np.ndarray, mask: np.ndarray) -> float:
    luma = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB)[:, :, 0].astype(np.float32)
    if mask.sum() < 20:
        return float(luma.mean())
    return float(luma[mask].mean())


def _sharpness(rgb: np.ndarray, mask: np.ndarray) -> float:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    laplacian = cv2.Laplacian(gray, cv2.CV_32F)
    values = laplacian[mask]
    if len(values) < 30:
        values = laplacian.reshape(-1)
    return float(np.var(values))


def _grain(rgb: np.ndarray, mask: np.ndarray) -> float:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY).astype(np.float32)
    residual = gray - cv2.GaussianBlur(gray, (0, 0), sigmaX=1.15)
    values = np.abs(residual[mask])
    if len(values) < 30:
        values = np.abs(residual.reshape(-1))
    return float(np.median(values) * 1.4826)


def _adjust_background_sharpness(
    background: Image.Image,
    current: float,
    target: float,
) -> Image.Image:
    if current < target * 0.68:
        strength = int(np.clip((target / max(current, 1.0) - 1.0) * 34.0, 20, 105))
        return background.filter(ImageFilter.UnsharpMask(radius=1.15, percent=strength, threshold=3))
    if current > target * 1.75:
        sigma = float(np.clip((current / max(target, 1.0) - 1.0) * 0.28, 0.35, 1.15))
        array = cv2.GaussianBlur(np.asarray(background), (0, 0), sigmaX=sigma, sigmaY=sigma)
        return Image.fromarray(array.astype(np.uint8), mode="RGB")
    return background


def match_background_optics(
    background: Image.Image,
    foreground: Image.Image,
) -> tuple[Image.Image, OpticalMatchMetrics]:
    foreground_rgba = np.asarray(foreground.convert("RGBA"), dtype=np.uint8)
    foreground_rgb = foreground_rgba[:, :, :3]
    alpha = foreground_rgba[:, :, 3].astype(np.float32) / 255.0
    background_rgb = np.asarray(background.convert("RGB"), dtype=np.uint8)
    if background_rgb.shape[:2] != alpha.shape:
        raise ValueError("Foreground and background dimensions must match before optical matching.")

    core, background_context = _foreground_context(alpha)
    profile = _camera_profile(alpha)
    foreground_a, foreground_b = _neutral_lab(foreground_rgb, core)
    background_a, background_b = _neutral_lab(background_rgb, background_context)
    shift_a = float(np.clip(foreground_a - background_a, -5.0, 5.0))
    shift_b = float(np.clip(foreground_b - background_b, -7.0, 7.0))

    foreground_luma = _mean_luma(foreground_rgb, core)
    background_luma = _mean_luma(background_rgb, background_context)
    luma_gap = background_luma - foreground_luma
    if luma_gap > 46:
        luma_shift = 38 - luma_gap
    elif luma_gap < -58:
        luma_shift = -48 - luma_gap
    else:
        luma_shift = 0.0
    luma_shift = float(np.clip(luma_shift, -15.0, 15.0))

    lab = cv2.cvtColor(background_rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    lab[:, :, 0] = np.clip(lab[:, :, 0] + luma_shift, 0, 255)
    lab[:, :, 1] = np.clip(lab[:, :, 1] + shift_a, 0, 255)
    lab[:, :, 2] = np.clip(lab[:, :, 2] + shift_b, 0, 255)
    adjusted_rgb = cv2.cvtColor(lab.astype(np.uint8), cv2.COLOR_LAB2RGB)
    adjusted = Image.fromarray(adjusted_rgb, mode="RGB")

    foreground_sharpness = _sharpness(foreground_rgb, core)
    background_sharpness_before = _sharpness(adjusted_rgb, background_context)
    sharpness_ratio = {
        "full_body": 0.32,
        "half_body_legs": 0.46,
        "shoe_closeup": 0.68,
    }[profile]
    target_sharpness = float(np.clip(foreground_sharpness * sharpness_ratio, 34.0, 180.0))
    adjusted = _adjust_background_sharpness(
        adjusted,
        background_sharpness_before,
        target_sharpness,
    )
    adjusted_rgb = np.asarray(adjusted, dtype=np.uint8)
    background_sharpness_after = _sharpness(adjusted_rgb, background_context)

    foreground_grain = _grain(foreground_rgb, core)
    background_grain_before = _grain(adjusted_rgb, background_context)
    grain_ratio = {
        "full_body": 0.48,
        "half_body_legs": 0.62,
        "shoe_closeup": 0.78,
    }[profile]
    target_grain = float(np.clip(foreground_grain * grain_ratio, 0.35, 2.8))
    if background_grain_before < target_grain * 0.76:
        sigma = float(np.clip(target_grain - background_grain_before, 0.2, 1.8))
        seed = 20260721 + adjusted.width * 17 + adjusted.height * 31
        noise = np.random.default_rng(seed).normal(0.0, sigma, adjusted_rgb.shape[:2]).astype(np.float32)
        adjusted_float = adjusted_rgb.astype(np.float32) + noise[:, :, None]
        adjusted_rgb = np.clip(np.round(adjusted_float), 0, 255).astype(np.uint8)
        adjusted = Image.fromarray(adjusted_rgb, mode="RGB")
    background_grain_after = _grain(adjusted_rgb, background_context)

    return adjusted, OpticalMatchMetrics(
        camera_profile=profile,
        color_shift_a=round(shift_a, 3),
        color_shift_b=round(shift_b, 3),
        luma_shift=round(luma_shift, 3),
        foreground_sharpness=round(foreground_sharpness, 3),
        background_sharpness_before=round(background_sharpness_before, 3),
        background_sharpness_after=round(background_sharpness_after, 3),
        target_background_sharpness=round(target_sharpness, 3),
        foreground_grain=round(foreground_grain, 3),
        background_grain_before=round(background_grain_before, 3),
        background_grain_after=round(background_grain_after, 3),
    )
