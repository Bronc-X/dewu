from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageOps

from run_white_defringe_preview import (
    BACKGROUNDS,
    fit_white_screen_model,
    load_preview,
    screen_similarity,
    white_screen_unmix,
)


def encoded_delta_images(
    baseline_rgb: np.ndarray,
    corrected_rgb: np.ndarray,
    output_size: tuple[int, int],
) -> list[Image.Image]:
    delta = np.clip((corrected_rgb - baseline_rgb) * 255.0, -127.0, 127.0)
    images = []
    for channel in range(3):
        encoded = np.round(delta[..., channel] + 128.0).astype(np.uint8)
        images.append(
            Image.fromarray(encoded, "L").resize(
                output_size,
                Image.Resampling.BILINEAR,
            )
        )
    return images


def apply_delta_tiled(
    original: Image.Image,
    alpha: Image.Image,
    delta_images: list[Image.Image],
    tile_height: int = 512,
) -> tuple[Image.Image, int]:
    output = Image.new("RGB", original.size)
    changed_opaque_pixels = 0
    for top in range(0, original.height, tile_height):
        bottom = min(top + tile_height, original.height)
        box = (0, top, original.width, bottom)
        source = np.asarray(original.crop(box), dtype=np.int16)
        alpha_array = np.asarray(alpha.crop(box), dtype=np.uint8)
        delta = np.stack(
            [
                np.asarray(channel.crop(box), dtype=np.int16) - 128
                for channel in delta_images
            ],
            axis=2,
        )
        correction_mask = alpha_array < 254
        corrected = source.copy()
        corrected[correction_mask] = np.clip(
            source[correction_mask] + delta[correction_mask],
            0,
            255,
        )
        changed = np.any(corrected != source, axis=2)
        changed_opaque_pixels += int((changed & (alpha_array >= 254)).sum())
        output.paste(Image.fromarray(corrected.astype(np.uint8), "RGB"), (0, top))
    return output, changed_opaque_pixels


def make_qc(rgba: Image.Image, output_path: Path) -> None:
    tile = (560, 560)
    label_height = 30
    canvas = Image.new("RGB", (tile[0] * 2, (tile[1] + label_height) * 2), (232, 232, 232))
    draw = ImageDraw.Draw(canvas)
    for index, (name, color) in enumerate(BACKGROUNDS.items()):
        background = Image.new("RGBA", rgba.size, color + (255,))
        background.alpha_composite(rgba)
        fitted = ImageOps.contain(background.convert("RGB"), tile, Image.Resampling.LANCZOS)
        x = (index % 2) * tile[0] + (tile[0] - fitted.width) // 2
        y = (index // 2) * (tile[1] + label_height) + label_height + (tile[1] - fitted.height) // 2
        canvas.paste(fitted, (x, y))
        draw.text(
            ((index % 2) * tile[0] + 8, (index // 2) * (tile[1] + label_height) + 8),
            name,
            fill=(0, 0, 0),
        )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, quality=94, subsampling=0)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline-summary", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--preview-max-side", type=int, default=2048)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    summary = json.loads(args.baseline_summary.read_text(encoding="utf-8"))
    rgba_dir = args.output_dir / "rgba"
    qc_dir = args.output_dir / "qc"
    rgba_dir.mkdir(parents=True, exist_ok=True)
    qc_dir.mkdir(parents=True, exist_ok=True)
    rows: list[dict[str, object]] = []

    for index, row in enumerate(summary["images"], start=1):
        slug = row["slug"]
        print(json.dumps({"event": "start", "index": index, "slug": slug}), flush=True)
        source_path = Path(row["source"])
        alpha_path = Path(row["alpha"])
        original = ImageOps.exif_transpose(Image.open(source_path)).convert("RGB")
        alpha = Image.open(alpha_path).convert("L")
        baseline_rgb, baseline_alpha = load_preview(
            source_path,
            alpha_path,
            args.preview_max_side,
        )
        model = fit_white_screen_model(baseline_rgb, baseline_alpha)
        field = model["field"]
        similarity = screen_similarity(
            baseline_rgb,
            field,
            float(model["distance_low"]),
            float(model["distance_high"]),
        )
        corrected_rgb, _ = white_screen_unmix(
            baseline_rgb,
            baseline_alpha,
            field,
            similarity,
        )
        delta_images = encoded_delta_images(
            baseline_rgb,
            corrected_rgb,
            original.size,
        )
        corrected, changed_opaque_pixels = apply_delta_tiled(
            original,
            alpha,
            delta_images,
        )
        rgba = corrected.convert("RGBA")
        rgba.putalpha(alpha)
        rgba_path = rgba_dir / f"{slug}_w1_rgba.png"
        rgba.save(rgba_path, compress_level=6)
        make_qc(rgba, qc_dir / f"{slug}_w1_backgrounds.jpg")
        rows.append(
            {
                "slug": slug,
                "source": str(source_path.resolve()),
                "alpha": str(alpha_path.resolve()),
                "rgba": str(rgba_path.resolve()),
                "size": list(original.size),
                "screen_rgb": model["screen_rgb"],
                "changed_opaque_pixels": changed_opaque_pixels,
            }
        )
        print(
            json.dumps(
                {
                    "event": "done",
                    "index": index,
                    "slug": slug,
                    "changed_opaque_pixels": changed_opaque_pixels,
                }
            ),
            flush=True,
        )

    output = {
        "ok": True,
        "method": "W1_white_screen_unmix",
        "preview_max_side": args.preview_max_side,
        "baseline_summary": str(args.baseline_summary.resolve()),
        "expected_images": len(summary["images"]),
        "processed_images": len(rows),
        "opaque_definition": "alpha >= 254",
        "changed_opaque_pixels_total": sum(int(row["changed_opaque_pixels"]) for row in rows),
        "images": rows,
    }
    (args.output_dir / "summary.json").write_text(
        json.dumps(output, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(output, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
