from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Measure subject preservation and build a four-workflow comparison sheet."
    )
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    return parser.parse_args()


def place_subject(
    rgba: Image.Image,
    canvas_size: tuple[int, int],
    max_fraction: float,
    bottom_fraction: float,
) -> Image.Image:
    scale = min(
        canvas_size[0] * max_fraction / rgba.width,
        canvas_size[1] * max_fraction / rgba.height,
    )
    resized = rgba.resize(
        (max(1, round(rgba.width * scale)), max(1, round(rgba.height * scale))),
        Image.Resampling.LANCZOS,
    )
    canvas = Image.new("RGBA", canvas_size, (0, 0, 0, 0))
    x = (canvas_size[0] - resized.width) // 2
    y = round(canvas_size[1] * bottom_fraction - resized.height)
    canvas.alpha_composite(resized, (x, y))
    return canvas


def evaluate_preservation(
    reference_subject_path: Path,
    output_path: Path,
    max_fraction: float,
    bottom_fraction: float,
) -> dict[str, object]:
    output = Image.open(output_path).convert("RGB")
    reference = place_subject(
        Image.open(reference_subject_path).convert("RGBA"),
        output.size,
        max_fraction=max_fraction,
        bottom_fraction=bottom_fraction,
    )
    reference_rgb = np.asarray(reference.convert("RGB"), dtype=np.int16)
    output_rgb = np.asarray(output, dtype=np.int16)
    alpha = np.asarray(reference.getchannel("A"), dtype=np.uint8)
    opaque = alpha >= 250
    if not np.any(opaque):
        raise ValueError(f"No opaque subject pixels found in {reference_subject_path}")

    diff = np.abs(output_rgb - reference_rgb)
    opaque_diff = diff[opaque]
    max_channel_diff = opaque_diff.max(axis=1)
    exact = np.all(opaque_diff == 0, axis=1)
    return {
        "reference_subject": str(reference_subject_path.resolve()),
        "output": str(output_path.resolve()),
        "opaque_pixel_count": int(opaque.sum()),
        "opaque_rgb_mae": round(float(opaque_diff.mean()), 4),
        "opaque_rgb_p95_abs_error": round(float(np.percentile(opaque_diff, 95)), 4),
        "opaque_exact_rgb_percent": round(float(exact.mean() * 100.0), 4),
        "opaque_changed_over_4_percent": round(
            float((max_channel_diff > 4).mean() * 100.0), 4
        ),
        "opaque_changed_over_16_percent": round(
            float((max_channel_diff > 16).mean() * 100.0), 4
        ),
    }


def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = [
        Path(r"C:\Windows\Fonts\segoeui.ttf"),
        Path(r"C:\Windows\Fonts\arial.ttf"),
    ]
    for candidate in candidates:
        if candidate.exists():
            return ImageFont.truetype(str(candidate), size=size)
    return ImageFont.load_default()


def fit(image: Image.Image, size: tuple[int, int]) -> Image.Image:
    copy = image.copy()
    copy.thumbnail(size, Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", size, (242, 242, 240))
    x = (size[0] - copy.width) // 2
    y = (size[1] - copy.height) // 2
    canvas.paste(copy, (x, y))
    return canvas


def build_comparison(output_dir: Path) -> Path:
    cases = [
        ("1  Single: background then composite", output_dir / "01_single_background_then_composite.png"),
        ("2  Grid: background then composite", output_dir / "02_grid_background_then_composite.png"),
        ("3  Single: subject participates in generation", output_dir / "03_single_subject_in_generation.png"),
        ("4  Grid: subjects participate in generation", output_dir / "04_grid_subjects_in_generation.png"),
    ]
    tile = (640, 960)
    label_height = 72
    gutter = 24
    margin = 28
    canvas = Image.new(
        "RGB",
        (
            margin * 2 + tile[0] * 2 + gutter,
            margin * 2 + (tile[1] + label_height) * 2 + gutter,
        ),
        (225, 225, 222),
    )
    draw = ImageDraw.Draw(canvas)
    font = load_font(24)

    for index, (label, path) in enumerate(cases):
        row, column = divmod(index, 2)
        x = margin + column * (tile[0] + gutter)
        y = margin + row * (tile[1] + label_height + gutter)
        draw.rectangle(
            (x, y, x + tile[0], y + label_height),
            fill=(248, 248, 246),
        )
        draw.text(
            (x + 18, y + 20),
            label,
            fill=(28, 28, 28),
            font=font,
        )
        image = fit(Image.open(path).convert("RGB"), tile)
        canvas.paste(image, (x, y + label_height))

    output_path = output_dir / "four_workflow_comparison.jpg"
    canvas.save(output_path, quality=93, subsampling=0)
    return output_path


def main() -> None:
    args = parse_args()
    single_subject = args.input_dir / "single" / "single_subject_rgba.png"
    grid_subject = args.input_dir / "grid" / "grid_subject_rgba.png"
    cases = [
        (
            "single_background_then_composite",
            single_subject,
            args.output_dir / "01_single_background_then_composite.png",
            0.82,
            0.94,
        ),
        (
            "grid_background_then_composite",
            grid_subject,
            args.output_dir / "02_grid_background_then_composite.png",
            0.96,
            0.96,
        ),
        (
            "single_subject_in_generation",
            single_subject,
            args.output_dir / "03_single_subject_in_generation.png",
            0.82,
            0.94,
        ),
        (
            "grid_subjects_in_generation",
            grid_subject,
            args.output_dir / "04_grid_subjects_in_generation.png",
            0.96,
            0.96,
        ),
    ]

    metrics: dict[str, object] = {"cases": []}
    for name, reference, output, max_fraction, bottom_fraction in cases:
        row = evaluate_preservation(
            reference,
            output,
            max_fraction=max_fraction,
            bottom_fraction=bottom_fraction,
        )
        row["name"] = name
        metrics["cases"].append(row)

    comparison_path = build_comparison(args.output_dir)
    metrics["comparison"] = str(comparison_path.resolve())
    metrics_path = args.output_dir / "subject_preservation_metrics.json"
    metrics_path.write_text(
        json.dumps(metrics, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(metrics, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
