from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image


ROOT = Path(__file__).resolve().parent
FOREGROUND = (
    ROOT.parent.parent
    / "w1_full_resolution"
    / "rgba"
    / "grid_02_gap_4_w1_rgba.png"
)
BACKGROUND = ROOT / "background_grid.png"
OUTPUT = ROOT / "composite_no_shadow.png"
SUMMARY = ROOT / "summary.json"


def resize_premultiplied_rgba(image: Image.Image, size: tuple[int, int]) -> np.ndarray:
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


def main() -> None:
    background = Image.open(BACKGROUND).convert("RGB")
    foreground = Image.open(FOREGROUND)
    resized = resize_premultiplied_rgba(foreground, background.size)

    background_rgb = np.asarray(background, dtype=np.float32) / 255.0
    alpha = resized[..., 3:4]
    composite_rgb = resized[..., :3] * alpha + background_rgb * (1.0 - alpha)
    opaque = resized[..., 3] >= (254.0 / 255.0)
    composite_rgb[opaque] = resized[..., :3][opaque]
    composite_u8 = np.clip(np.rint(composite_rgb * 255.0), 0, 255).astype(np.uint8)
    Image.fromarray(composite_u8, mode="RGB").save(OUTPUT, quality=95)

    resized_rgb_u8 = np.clip(np.rint(resized[..., :3] * 255.0), 0, 255).astype(
        np.uint8
    )
    changed_opaque_pixels = int(
        np.any(composite_u8[opaque] != resized_rgb_u8[opaque], axis=1).sum()
    )

    SUMMARY.write_text(
        json.dumps(
            {
                "background": str(BACKGROUND),
                "foreground": str(FOREGROUND),
                "output": str(OUTPUT),
                "size": list(background.size),
                "method": "premultiplied-alpha resize and local RGB composite",
                "shadow": "none",
                "opaque_definition": "resized alpha >= 254/255",
                "changed_opaque_pixels": changed_opaque_pixels,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
