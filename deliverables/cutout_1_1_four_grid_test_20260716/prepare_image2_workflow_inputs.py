from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageFilter


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cutout-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--size", default="1024x1536")
    return parser.parse_args()


def parse_size(value: str) -> tuple[int, int]:
    width, height = (int(part) for part in value.lower().split("x", 1))
    return width, height


def make_rgba(source: Image.Image, alpha: Image.Image) -> Image.Image:
    rgba = source.convert("RGBA")
    rgba.putalpha(alpha.convert("L"))
    return rgba


def place_on_canvas(
    rgba: Image.Image,
    canvas_size: tuple[int, int],
    background: tuple[int, int, int],
    max_fraction: float,
    bottom_fraction: float,
) -> tuple[Image.Image, Image.Image]:
    canvas = Image.new("RGB", canvas_size, background)
    alpha_canvas = Image.new("L", canvas_size, 0)
    scale = min(
        canvas_size[0] * max_fraction / rgba.width,
        canvas_size[1] * max_fraction / rgba.height,
    )
    resized = rgba.resize(
        (max(1, round(rgba.width * scale)), max(1, round(rgba.height * scale))),
        Image.Resampling.LANCZOS,
    )
    x = (canvas_size[0] - resized.width) // 2
    y = round(canvas_size[1] * bottom_fraction - resized.height)
    canvas.paste(resized.convert("RGB"), (x, y), resized.getchannel("A"))
    alpha_canvas.paste(resized.getchannel("A"), (x, y))
    return canvas, alpha_canvas


def protected_mask(alpha: Image.Image) -> Image.Image:
    binary = alpha.point(lambda value: 255 if value >= 8 else 0, mode="L")
    expanded = binary.filter(ImageFilter.MaxFilter(9))
    return expanded


def save_case(
    name: str,
    rgba: Image.Image,
    canvas_size: tuple[int, int],
    output_dir: Path,
    max_fraction: float,
    bottom_fraction: float,
) -> None:
    canvas, alpha = place_on_canvas(
        rgba,
        canvas_size,
        background=(218, 216, 211),
        max_fraction=max_fraction,
        bottom_fraction=bottom_fraction,
    )
    case_dir = output_dir / name
    case_dir.mkdir(parents=True, exist_ok=True)
    rgba.save(case_dir / f"{name}_subject_rgba.png", compress_level=6)
    alpha.save(case_dir / f"{name}_subject_alpha.png")
    canvas.save(case_dir / f"{name}_edit_input.png", compress_level=6)
    mask = protected_mask(alpha)
    mask.save(case_dir / f"{name}_protect_mask.png")
    canvas_with_grid = canvas.copy()
    canvas_with_grid.save(case_dir / f"{name}_reference_canvas.png", compress_level=6)


def main() -> None:
    args = parse_args()
    canvas_size = parse_size(args.size)
    root = args.cutout_root
    output_dir = args.output_dir
    output_dir.mkdir(parents=True, exist_ok=True)

    single_source = root / "outputs" / "grid_crops" / "01_gap" / "01_gap_left_source.jpg"
    single_alpha = root / "outputs" / "grid_crops" / "01_gap" / "01_gap_left_alpha.png"
    grid_source = root / "input_ascii" / "04_full_grid.jpg"
    grid_alpha = root / "outputs" / "full_pass" / "04_full_grid_cutout_1_1_full.png"

    single_rgba = make_rgba(Image.open(single_source), Image.open(single_alpha))
    grid_rgba = make_rgba(Image.open(grid_source), Image.open(grid_alpha))

    save_case(
        "single",
        single_rgba,
        canvas_size,
        output_dir,
        max_fraction=0.82,
        bottom_fraction=0.94,
    )
    save_case(
        "grid",
        grid_rgba,
        canvas_size,
        output_dir,
        max_fraction=0.96,
        bottom_fraction=0.96,
    )

    print(
        {
            "size": list(canvas_size),
            "single_source": str(single_source),
            "grid_source": str(grid_source),
            "output_dir": str(output_dir.resolve()),
        },
        flush=True,
    )


if __name__ == "__main__":
    main()
