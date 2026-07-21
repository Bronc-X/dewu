from pathlib import Path

import numpy as np
from PIL import Image

from app.image_ops.compose import add_contact_shadow
from app.image_ops.grounding import build_grounding_masks, estimate_ground_contacts


def _alpha_with_feet(*, elevated_right: bool = False) -> np.ndarray:
    alpha = np.zeros((180, 180), dtype=np.uint8)
    alpha[28:138, 52:75] = 255
    alpha[28:138, 108:131] = 255
    alpha[128:166, 34:78] = 255
    right_bottom = 145 if elevated_right else 166
    alpha[128:right_bottom, 104:150] = 255
    return alpha


def test_detects_two_planted_feet() -> None:
    analysis = estimate_ground_contacts(_alpha_with_feet())

    assert len(analysis.contacts) == 2
    assert analysis.contacts[0].right < analysis.contacts[1].left
    assert all(contact.confidence >= 0.9 for contact in analysis.contacts)


def test_ignores_elevated_foot() -> None:
    analysis = estimate_ground_contacts(_alpha_with_feet(elevated_right=True))

    assert len(analysis.contacts) == 1
    assert analysis.contacts[0].left < 90


def test_three_shadow_layers_are_grounded_and_outside_subject() -> None:
    alpha = _alpha_with_feet()
    masks = build_grounding_masks(alpha)
    foreground = alpha > 0

    for layer in (
        masks.ambient_occlusion,
        masks.contact_shadow,
        masks.cast_shadow,
    ):
        layer_array = np.asarray(layer)
        assert layer_array.max() > 0
        assert layer_array[foreground].max(initial=0) == 0
        ys, _ = np.where(layer_array > 0)
        assert ys.mean() > 130


def test_shadow_compositing_preserves_all_foreground_pixels(tmp_path: Path) -> None:
    alpha = _alpha_with_feet()
    composite = np.full((180, 180, 3), (198, 206, 214), dtype=np.uint8)
    composite[alpha > 0] = (240, 172, 96)
    composite_path = tmp_path / "composite.png"
    mask_path = tmp_path / "alpha.png"
    output_path = tmp_path / "shadow.png"
    Image.fromarray(composite, mode="RGB").save(composite_path)
    Image.fromarray(alpha, mode="L").save(mask_path)

    add_contact_shadow(composite_path, mask_path, output_path)

    result = np.asarray(Image.open(output_path).convert("RGB"))
    assert np.array_equal(result[alpha > 0], composite[alpha > 0])
    assert np.any(result[alpha == 0] < composite[alpha == 0])
