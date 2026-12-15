from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont


ROOT = Path(__file__).resolve().parent
RGBA_DIR = ROOT.parent.parent / "w1_full_resolution" / "rgba"
CASES = [
    {
        "slug": "full_body",
        "label": "Full body / frontal 85mm",
        "foreground": RGBA_DIR / "single_04010758_w1_rgba.png",
        "background": ROOT / "background_full_body.png",
        "shadow_start": 0.84,
        "shadow_opacity": 0.11,
        "shadow_blur": 10,
        "shadow_offset": (3, 5),
    },
    {
        "slug": "half_body_legs",
        "label": "Half body + legs / shallow frontal",
        "foreground": RGBA_DIR / "single_04010763_w1_rgba.png",
        "background": ROOT / "background_half_body_legs_v2.png",
        "shadow_start": 0.76,
        "shadow_opacity": 0.10,
        "shadow_blur": 11,
        "shadow_offset": (3, 5),
    },
    {
        "slug": "shoe_closeup",
        "label": "Shoe close-up / 45 deg overhead",
        "foreground": RGBA_DIR / "single_04010766_w1_rgba.png",
        "background": ROOT / "background_shoe_closeup.png",
        "shadow_start": 0.42,
        "shadow_opacity": 0.09,
        "shadow_blur": 12,
        "shadow_offset": (4, 6),
    },
]


def resize_premultiplied_rgba(
    image: Image.Image, size: tuple[int, int]
) -> np.ndarray:
    rgba = np.asarray(image.convert("RGBA"), dtype=np.float32) / 255.0
    alpha = rgba[..., 3]
    premultiplied = rgba[..., :3] * alpha[..., None]

    resized_alpha = np.asarray(
        Image.fromarray(alpha, mode="F").resize(size, Image.Resampling.LANCZOS),
        dtype=np.float32,
    )
    resized_alpha = np.clip(resized_alpha, 0.0, 1.0)

    resized_premultiplied = np.stack(
        [
            np.asarray(
                Image.fromarray(premultiplied[..., channel], mode="F").resize(
                    size, Image.Resampling.LANCZOS
                ),
                dtype=np.float32,
            )
            for channel in range(3)
        ],
        axis=-1,
    )
    resized_premultiplied = np.clip(resized_premultiplied, 0.0, 1.0)

    resized_rgb = np.zeros_like(resized_premultiplied)
    visible = resized_alpha > 1e-6
    resized_rgb[visible] = (
        resized_premultiplied[visible] / resized_alpha[visible, None]
    )
    resized_rgb = np.clip(resized_rgb, 0.0, 1.0)
    return np.concatenate([resized_rgb, resized_alpha[..., None]], axis=-1)


def crop_background_to_aspect(
    background: Image.Image, aspect: float
) -> Image.Image:
    width, height = background.size
    current = width / height
    if abs(current - aspect) < 1e-6:
        return background
    if current < aspect:
        target_height = round(width / aspect)
        top = max(0, (height - target_height) // 2)
        return background.crop((0, top, width, top + target_height))

    target_width = round(height * aspect)
    left = max(0, (width - target_width) // 2)
    return background.crop((left, 0, left + target_width, height))


def offset_mask(mask: Image.Image, dx: int, dy: int) -> Image.Image:
    shifted = Image.new("L", mask.size)
    shifted.paste(mask, (dx, dy))
    return shifted


def contact_shadow(
    alpha: np.ndarray,
    start_ratio: float,
    opacity: float,
    blur: int,
    offset: tuple[int, int],
) -> np.ndarray:
    height, width = alpha.shape
    mask_u8 = np.clip(np.rint(alpha * 255.0), 0, 255).astype(np.uint8)
    mask = Image.fromarray(mask_u8, mode="L")
    bbox = mask.getbbox()
    if bbox is None:
        return np.zeros_like(alpha)

    _, top, _, bottom = bbox
    start = round(top + (bottom - top) * start_ratio)
    band = np.zeros_like(mask_u8)
    band[start:bottom] = mask_u8[start:bottom]
    band_image = Image.fromarray(band, mode="L")
    band_image = offset_mask(band_image, *offset)
    band_image = band_image.filter(ImageFilter.GaussianBlur(blur))
    return np.asarray(band_image, dtype=np.float32) / 255.0 * opacity


def composite_case(case: dict[str, object]) -> dict[str, object]:
    foreground_path = Path(case["foreground"])
    background_path = Path(case["background"])
    foreground = Image.open(foreground_path).convert("RGBA")
    source_aspect = foreground.width / foreground.height

    background = crop_background_to_aspect(
        Image.open(background_path).convert("RGB"), source_aspect
    )
    target_width = background.width
    target_height = round(target_width / source_aspect)
    background = background.resize(
        (target_width, target_height), Image.Resampling.LANCZOS
    )
    resized = resize_premultiplied_rgba(foreground, background.size)

    background_rgb = np.asarray(background, dtype=np.float32) / 255.0
    alpha = resized[..., 3:4]
    opaque = resized[..., 3] >= (254.0 / 255.0)

    no_shadow_rgb = (
        resized[..., :3] * alpha + background_rgb * (1.0 - alpha)
    )
    no_shadow_rgb[opaque] = resized[..., :3][opaque]

    shadow = contact_shadow(
        resized[..., 3],
        float(case["shadow_start"]),
        float(case["shadow_opacity"]),
        int(case["shadow_blur"]),
        tuple(case["shadow_offset"]),
    )
    shadowed_background = background_rgb * (1.0 - shadow[..., None])
    with_shadow_rgb = (
        resized[..., :3] * alpha + shadowed_background * (1.0 - alpha)
    )
    with_shadow_rgb[opaque] = resized[..., :3][opaque]

    no_shadow_u8 = np.clip(
        np.rint(no_shadow_rgb * 255.0), 0, 255
    ).astype(np.uint8)
    with_shadow_u8 = np.clip(
        np.rint(with_shadow_rgb * 255.0), 0, 255
    ).astype(np.uint8)
    resized_rgb_u8 = np.clip(
        np.rint(resized[..., :3] * 255.0), 0, 255
    ).astype(np.uint8)

    slug = str(case["slug"])
    no_shadow_path = ROOT / f"composite_{slug}_no_shadow.png"
    with_shadow_path = ROOT / f"composite_{slug}_contact_shadow.png"
    Image.fromarray(no_shadow_u8, mode="RGB").save(no_shadow_path)
    Image.fromarray(with_shadow_u8, mode="RGB").save(with_shadow_path)

    changed_no_shadow = int(
        np.any(no_shadow_u8[opaque] != resized_rgb_u8[opaque], axis=1).sum()
    )
    changed_with_shadow = int(
        np.any(with_shadow_u8[opaque] != resized_rgb_u8[opaque], axis=1).sum()
    )

    return {
        "slug": slug,
        "label": case["label"],
        "foreground": str(foreground_path),
        "background": str(background_path),
        "output_no_shadow": str(no_shadow_path),
        "output_contact_shadow": str(with_shadow_path),
        "size": list(background.size),
        "source_foreground_size": list(foreground.size),
        "opaque_definition": "resized alpha >= 254/255",
        "changed_opaque_pixels_no_shadow": changed_no_shadow,
        "changed_opaque_pixels_contact_shadow": changed_with_shadow,
    }


def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in (
        Path("C:/Windows/Fonts/arial.ttf"),
        Path("C:/Windows/Fonts/segoeui.ttf"),
    ):
        if candidate.exists():
            return ImageFont.truetype(str(candidate), size=size)
    return ImageFont.load_default()


def build_sheet(results: list[dict[str, object]]) -> None:
    thumb_width = 480
    label_height = 58
    gutter = 16
    thumbs = []
    for result in results:
        image = Image.open(result["output_contact_shadow"]).convert("RGB")
        thumb_height = round(thumb_width * image.height / image.width)
        thumbs.append(
            image.resize((thumb_width, thumb_height), Image.Resampling.LANCZOS)
        )

    sheet = Image.new(
        "RGB",
        (
            thumb_width * len(thumbs) + gutter * (len(thumbs) - 1),
            label_height + max(image.height for image in thumbs),
        ),
        "#f4f4f2",
    )
    draw = ImageDraw.Draw(sheet)
    font = load_font(22)
    x = 0
    for thumb, result in zip(thumbs, results):
        draw.text((x + 12, 16), str(result["label"]), fill="#161616", font=font)
        sheet.paste(thumb, (x, label_height))
        x += thumb_width + gutter
    sheet.save(ROOT / "comparison_contact_shadow.jpg", quality=94)


def main() -> None:
    results = [composite_case(case) for case in CASES]
    build_sheet(results)
    summary = {
        "method": "center-crop background to source aspect, premultiplied-alpha resize, local RGB composite",
        "subject_policy": "no generative redraw; opaque subject RGB forced unchanged",
        "shadow_policy": "optional low-opacity local contact shadow behind subject",
        "cases": results,
    }
    (ROOT / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
