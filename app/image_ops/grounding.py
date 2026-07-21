from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image


@dataclass(frozen=True)
class GroundContact:
    left: int
    right: int
    y: int
    confidence: float

    @property
    def width(self) -> int:
        return self.right - self.left + 1


@dataclass(frozen=True)
class GroundingAnalysis:
    contacts: tuple[GroundContact, ...]
    ground_y: int
    subject_bbox: tuple[int, int, int, int]


@dataclass(frozen=True)
class GroundingMasks:
    ambient_occlusion: Image.Image
    contact_shadow: Image.Image
    cast_shadow: Image.Image
    analysis: GroundingAnalysis


def _as_alpha_array(alpha: Image.Image | np.ndarray) -> np.ndarray:
    if isinstance(alpha, Image.Image):
        array = np.asarray(alpha.convert("L"), dtype=np.float32)
    else:
        array = np.asarray(alpha, dtype=np.float32)
    if array.ndim != 2:
        raise ValueError("Grounding alpha must be a single-channel image.")
    if array.max(initial=0) > 1.0:
        array /= 255.0
    return np.clip(array, 0.0, 1.0)


def _empty_analysis(width: int, height: int) -> GroundingAnalysis:
    return GroundingAnalysis(
        contacts=(),
        ground_y=max(0, height - 1),
        subject_bbox=(0, 0, max(0, width - 1), max(0, height - 1)),
    )


def estimate_ground_contacts(alpha: Image.Image | np.ndarray) -> GroundingAnalysis:
    alpha_array = _as_alpha_array(alpha)
    height, width = alpha_array.shape
    foreground = alpha_array > 0.18
    ys, xs = np.where(foreground)
    if len(xs) < 20:
        return _empty_analysis(width, height)

    left = int(xs.min())
    right = int(xs.max())
    top = int(ys.min())
    bottom = int(ys.max())
    bbox_height = max(1, bottom - top + 1)
    ground_y = int(np.percentile(ys[ys >= bottom - max(3, bbox_height // 20)], 99.0))

    sole_band_height = max(10, int(round(bbox_height * 0.11)))
    sole_band_top = max(top, ground_y - sole_band_height)
    sole_band = foreground.copy()
    sole_band[:sole_band_top, :] = False

    count, labels, stats, _ = cv2.connectedComponentsWithStats(
        sole_band.astype(np.uint8),
        connectivity=8,
    )
    vertical_tolerance = max(4, int(round(bbox_height * 0.038)))
    min_area = max(12, int(round(width * height * 0.000012)))
    contacts: list[GroundContact] = []

    for label in range(1, count):
        x, y, component_width, component_height, area = stats[label]
        if area < min_area or component_width < 4 or component_height < 2:
            continue
        component = labels == label
        component_ys, component_xs = np.where(component)
        component_bottom = int(component_ys.max())
        distance_to_ground = ground_y - component_bottom
        if distance_to_ground > vertical_tolerance:
            continue

        bottom_by_x: list[tuple[int, int]] = []
        for current_x in range(int(x), int(x + component_width)):
            column_ys = np.where(component[:, current_x])[0]
            if len(column_ys):
                bottom_by_x.append((current_x, int(column_ys.max())))
        if not bottom_by_x:
            continue

        local_tolerance = max(4, int(round(bbox_height * 0.026)))
        contact_columns = [
            current_x
            for current_x, current_y in bottom_by_x
            if component_bottom - current_y <= local_tolerance
        ]
        if len(contact_columns) < 3:
            contact_columns = [current_x for current_x, _ in bottom_by_x]

        contact_left = int(np.percentile(contact_columns, 3))
        contact_right = int(np.percentile(contact_columns, 97))
        if contact_right - contact_left < 3:
            continue
        confidence = float(np.clip(1.0 - distance_to_ground / (vertical_tolerance * 1.6), 0.15, 1.0))
        contacts.append(
            GroundContact(
                left=contact_left,
                right=contact_right,
                y=min(height - 1, component_bottom + 1),
                confidence=confidence,
            )
        )

    if contacts:
        widest_contact = max(contact.width for contact in contacts)
        contacts = [
            contact
            for contact in contacts
            if contact.confidence >= 0.75 or contact.width >= max(8, int(widest_contact * 0.16))
        ]
    contacts.sort(key=lambda contact: contact.left)
    if not contacts:
        bottom_columns = []
        for current_x in range(left, right + 1):
            column_ys = np.where(foreground[:, current_x])[0]
            if len(column_ys) and ground_y - int(column_ys.max()) <= vertical_tolerance:
                bottom_columns.append(current_x)
        if bottom_columns:
            contacts.append(
                GroundContact(
                    left=int(np.percentile(bottom_columns, 3)),
                    right=int(np.percentile(bottom_columns, 97)),
                    y=min(height - 1, ground_y + 1),
                    confidence=0.6,
                )
            )

    return GroundingAnalysis(
        contacts=tuple(contacts),
        ground_y=ground_y,
        subject_bbox=(left, top, right, bottom),
    )


def _contact_envelope(
    foreground: np.ndarray,
    contact: GroundContact,
    bbox_height: int,
) -> np.ndarray:
    height, width = foreground.shape
    line = np.zeros((height, width), dtype=np.float32)
    local_tolerance = max(5, int(round(bbox_height * 0.055)))
    x0 = max(0, contact.left)
    x1 = min(width - 1, contact.right)

    bottom_points: list[tuple[int, int]] = []
    for current_x in range(x0, x1 + 1):
        column_ys = np.where(foreground[:, current_x])[0]
        if not len(column_ys):
            continue
        current_y = int(column_ys.max())
        if current_y > contact.y - local_tolerance - 1:
            bottom_points.append((current_x, min(height - 1, current_y + 1)))

    if len(bottom_points) < 3:
        return line
    points = np.asarray(bottom_points, dtype=np.int32).reshape(-1, 1, 2)
    thickness = max(1, int(round(bbox_height * 0.0025)))
    cv2.polylines(line, [points], False, color=float(contact.confidence), thickness=thickness)
    return line


def _to_mask(array: np.ndarray) -> Image.Image:
    return Image.fromarray(np.clip(np.round(array), 0, 255).astype(np.uint8), mode="L")


def build_grounding_masks(alpha: Image.Image | np.ndarray) -> GroundingMasks:
    alpha_array = _as_alpha_array(alpha)
    height, width = alpha_array.shape
    analysis = estimate_ground_contacts(alpha_array)
    empty = Image.new("L", (width, height), 0)
    if not analysis.contacts:
        return GroundingMasks(empty, empty.copy(), empty.copy(), analysis)

    foreground = alpha_array > 0.18
    left, top, right, bottom = analysis.subject_bbox
    bbox_height = max(1, bottom - top + 1)
    contact_line = np.zeros((height, width), dtype=np.float32)
    contact_ranges = np.zeros((height, width), dtype=np.uint8)
    for contact in analysis.contacts:
        contact_line = np.maximum(
            contact_line,
            _contact_envelope(foreground, contact, bbox_height),
        )
        expansion = max(8, int(round(contact.width * 0.22)))
        x0 = max(0, contact.left - expansion)
        x1 = min(width, contact.right + expansion + 1)
        y0 = max(top, analysis.ground_y - int(round(bbox_height * 0.30)))
        contact_ranges[y0 : min(height, analysis.ground_y + 2), x0:x1] = 1

    if contact_line.max(initial=0) <= 0:
        return GroundingMasks(empty, empty.copy(), empty.copy(), analysis)

    contact_kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE,
        (
            max(3, int(round(width * 0.004)) | 1),
            max(3, int(round(height * 0.0025)) | 1),
        ),
    )
    contact = cv2.dilate(contact_line, contact_kernel, iterations=1)
    contact = cv2.GaussianBlur(
        contact,
        (0, 0),
        sigmaX=max(1.2, width * 0.0024),
        sigmaY=max(0.8, height * 0.0012),
    )
    contact = np.clip(contact * 82.0, 0, 82)

    ao_kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE,
        (
            max(5, int(round(width * 0.010)) | 1),
            max(3, int(round(height * 0.006)) | 1),
        ),
    )
    ambient_occlusion = cv2.dilate(contact_line, ao_kernel, iterations=1)
    ambient_occlusion = cv2.GaussianBlur(
        ambient_occlusion,
        (0, 0),
        sigmaX=max(2.0, width * 0.0045),
        sigmaY=max(1.2, height * 0.0024),
    )
    ambient_occlusion = np.clip(ambient_occlusion * 48.0, 0, 48)

    lower_body_top = max(top, analysis.ground_y - int(round(bbox_height * 0.42)))
    cast_source = foreground.astype(np.uint8)
    cast_source[:lower_body_top, :] = 0
    cast_source *= contact_ranges
    vertical_scale = 0.115
    shear = 0.12
    matrix = np.asarray(
        [
            [1.0, -shear, shear * analysis.ground_y + width * 0.008],
            [0.0, vertical_scale, (1.0 - vertical_scale) * analysis.ground_y - height * 0.004],
        ],
        dtype=np.float32,
    )
    cast = cv2.warpAffine(
        cast_source.astype(np.float32),
        matrix,
        (width, height),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    cast = cv2.GaussianBlur(
        cast,
        (0, 0),
        sigmaX=max(5.0, width * 0.012),
        sigmaY=max(3.0, height * 0.0065),
    )
    cast = np.clip(cast * 34.0, 0, 34)

    outside_foreground = np.clip(1.0 - alpha_array * 1.35, 0.0, 1.0)
    contact *= outside_foreground
    ambient_occlusion *= outside_foreground
    cast *= outside_foreground

    return GroundingMasks(
        ambient_occlusion=_to_mask(ambient_occlusion),
        contact_shadow=_to_mask(contact),
        cast_shadow=_to_mask(cast),
        analysis=analysis,
    )
