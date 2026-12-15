from pathlib import Path

import cv2
import numpy as np
from PIL import Image

from app.image_ops.edge_quality import evaluate_cutout_edge_quality
from app.image_ops.grounding import estimate_ground_contacts


def _sharpness(rgb: np.ndarray, mask: np.ndarray) -> float:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    laplacian = cv2.Laplacian(gray, cv2.CV_32F)
    values = laplacian[mask]
    if len(values) < 30:
        return 0.0
    return float(np.var(values))


def _contact_shadow_contrast(output: np.ndarray, alpha: np.ndarray) -> float:
    analysis = estimate_ground_contacts(alpha)
    if not analysis.contacts:
        return 0.0

    gray = cv2.cvtColor(output, cv2.COLOR_RGB2GRAY).astype(np.float32)
    height, width = alpha.shape
    _, top, _, bottom = analysis.subject_bbox
    band_height = max(3, int(round((bottom - top + 1) * 0.018)))
    contrasts: list[float] = []
    background = alpha <= 5

    for contact in analysis.contacts:
        x0 = max(0, contact.left - max(2, contact.width // 8))
        x1 = min(width, contact.right + max(2, contact.width // 8) + 1)
        shadow_y0 = min(height, max(0, contact.y))
        shadow_y1 = min(height, shadow_y0 + band_height)
        shadow_mask = background[shadow_y0:shadow_y1, x0:x1]
        shadow_values = gray[shadow_y0:shadow_y1, x0:x1][shadow_mask]
        reference_width = max(8, contact.width)
        gap = max(3, contact.width // 6)
        reference_slices = (
            (max(0, x0 - gap - reference_width), max(0, x0 - gap)),
            (min(width, x1 + gap), min(width, x1 + gap + reference_width)),
        )
        reference_parts = []
        for reference_x0, reference_x1 in reference_slices:
            if reference_x1 <= reference_x0:
                continue
            reference_mask = background[
                shadow_y0:shadow_y1,
                reference_x0:reference_x1,
            ]
            reference_parts.append(
                gray[
                    shadow_y0:shadow_y1,
                    reference_x0:reference_x1,
                ][reference_mask]
            )
        reference_values = (
            np.concatenate(reference_parts)
            if reference_parts
            else np.asarray([], dtype=np.float32)
        )
        if len(reference_values) < 6:
            reference_y0 = shadow_y1
            reference_y1 = min(height, reference_y0 + band_height)
            reference_mask = background[reference_y0:reference_y1, x0:x1]
            reference_values = gray[
                reference_y0:reference_y1,
                x0:x1,
            ][reference_mask]
        if len(shadow_values) >= 6 and len(reference_values) >= 6:
            contrasts.append(
                float(
                    np.median(reference_values)
                    - np.percentile(shadow_values, 20)
                )
            )

    return float(max(contrasts, default=0.0))


def _opaque_core_mask(alpha: np.ndarray) -> np.ndarray:
    near_opaque = alpha >= 250
    distance = cv2.distanceTransform(
        near_opaque.astype(np.uint8),
        cv2.DIST_L2,
        5,
    )
    return near_opaque & (distance >= 12.0)


def evaluate_external_composite(
    source_rgba_path: Path,
    output_path: Path,
) -> dict[str, object]:
    source = np.asarray(
        Image.open(source_rgba_path).convert("RGBA"),
        dtype=np.uint8,
    )
    output_image = Image.open(output_path).convert("RGB")
    source_size = [source.shape[1], source.shape[0]]
    output_size = list(output_image.size)
    edge_quality = evaluate_cutout_edge_quality(source)
    edge_risk_tags = list(edge_quality["risk_tags"])
    if output_size != source_size:
        return {
            "status": "fail",
            "risk_tags": ["output_size_mismatch", *edge_risk_tags],
            "source_size": source_size,
            "output_size": output_size,
            "screen_type": edge_quality["screen_type"],
            "green_spill_score": edge_quality["green_spill_score"],
            "white_fringe_score": edge_quality["white_fringe_score"],
        }

    output = np.asarray(output_image, dtype=np.uint8)
    alpha = source[:, :, 3]
    core = _opaque_core_mask(alpha)
    background = alpha <= 5
    core_delta = np.abs(
        output.astype(np.int16) - source[:, :, :3].astype(np.int16)
    )[core]
    background_delta = np.max(
        np.abs(
            output.astype(np.int16) - source[:, :, :3].astype(np.int16)
        ),
        axis=2,
    )
    background_changed_fraction = (
        float((background_delta[background] > 12).mean())
        if background.sum() >= 20
        else 0.0
    )

    foreground_sharpness = _sharpness(source[:, :, :3], core)
    background_sharpness = _sharpness(output, background)
    sharpness_ratio = background_sharpness / max(foreground_sharpness, 1.0)
    analysis = estimate_ground_contacts(alpha)
    contact_shadow_contrast = _contact_shadow_contrast(output, alpha)

    risk_tags: list[str] = []
    if int(core_delta.max(initial=0)) > 4:
        risk_tags.append("opaque_subject_changed")
    if background_changed_fraction < 0.15:
        risk_tags.append("background_not_changed")
    if not analysis.contacts:
        risk_tags.append("missing_ground_contact")
    elif contact_shadow_contrast < 1.5:
        risk_tags.append("missing_contact_shadow")
    if sharpness_ratio < 0.01:
        risk_tags.append("background_severely_too_soft")
    elif sharpness_ratio < 0.03:
        risk_tags.append("background_too_soft")
    risk_tags.extend(edge_risk_tags)

    fatal = {
        "opaque_subject_changed",
        "background_severely_too_soft",
    }
    status = (
        "fail"
        if fatal.intersection(risk_tags)
        else ("review" if risk_tags else "pass")
    )
    return {
        "status": status,
        "risk_tags": risk_tags,
        "source_size": source_size,
        "output_size": output_size,
        "opaque_core_mae": round(
            float(core_delta.mean()) if len(core_delta) else 0.0,
            6,
        ),
        "opaque_core_max_abs_delta": int(core_delta.max(initial=0)),
        "background_changed_fraction": round(background_changed_fraction, 6),
        "screen_type": edge_quality["screen_type"],
        "green_spill_score": edge_quality["green_spill_score"],
        "white_fringe_score": edge_quality["white_fringe_score"],
        "contact_count": len(analysis.contacts),
        "contact_shadow_contrast": round(contact_shadow_contrast, 4),
        "foreground_sharpness": round(foreground_sharpness, 4),
        "background_sharpness": round(background_sharpness, 4),
        "background_sharpness_ratio": round(sharpness_ratio, 6),
    }
