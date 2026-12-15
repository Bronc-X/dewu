from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a visual comparison of four background calls versus one grid call."
    )
    parser.add_argument("--original", type=Path, required=True)
    parser.add_argument("--four-calls", type=Path, required=True)
    parser.add_argument("--one-call", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    return parser.parse_args()


def load_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in (
        Path(r"C:\Windows\Fonts\segoeui.ttf"),
        Path(r"C:\Windows\Fonts\arial.ttf"),
    ):
        if path.exists():
            return ImageFont.truetype(str(path), size=size)
    return ImageFont.load_default()


def main() -> None:
    args = parse_args()
    cases = [
        ("Original Cutout grid", args.original),
        ("4 background calls", args.four_calls),
        ("1 background grid call", args.one_call),
    ]
    tile_size = (512, 768)
    label_height = 64
    margin = 20
    gutter = 16
    canvas = Image.new(
        "RGB",
        (
            margin * 2 + tile_size[0] * 3 + gutter * 2,
            margin * 2 + label_height + tile_size[1],
        ),
        (224, 224, 221),
    )
    draw = ImageDraw.Draw(canvas)
    font = load_font(22)

    for index, (label, path) in enumerate(cases):
        x = margin + index * (tile_size[0] + gutter)
        y = margin
        draw.rectangle(
            (x, y, x + tile_size[0], y + label_height),
            fill=(248, 248, 246),
        )
        draw.text((x + 16, y + 19), label, fill=(28, 28, 28), font=font)
        image = Image.open(path).convert("RGB").resize(
            tile_size,
            Image.Resampling.LANCZOS,
        )
        canvas.paste(image, (x, y + label_height))

    args.output.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(args.output, quality=94, subsampling=0)
    print(str(args.output.resolve()), flush=True)


if __name__ == "__main__":
    main()
