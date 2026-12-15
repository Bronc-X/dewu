from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageFilter

from compose_background_then_subject import place_subject


CASES = [
    (
        "01_top_left",
        "04_full_grid_top_left_rgba.png",
        "01_top_left_taupe_studio.png",
    ),
    (
        "02_top_right",
        "04_full_grid_top_right_rgba.png",
        "02_top_right_slate_gallery.png",
    ),
    (
        "03_bottom_left",
        "04_full_grid_bottom_left_rgba.png",
        "03_bottom_left_warm_arch.png",
    ),
    (
        "04_bottom_right",
        "04_full_grid_bottom_right_rgba.png",
        "04_bottom_right_ivory_curtain.png",
    ),
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Composite four individual Cutout subjects over individually matched backgrounds."
    )
    parser.add_argument("--crop-dir", type=Path, required=True)
    parser.add_argument("--background-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    return parser.parse_args()


def add_soft_shadow(background: Image.Image, subject: Image.Image) -> Image.Image:
    alpha = subject.getchannel("A")
    shadow_alpha = alpha.filter(ImageFilter.GaussianBlur(radius=18))
    shadow_alpha = shadow_alpha.point(lambda value: round(value * 0.16))
    shadow = Image.new("RGBA", background.size, (28, 24, 22, 0))
    shadow.putalpha(shadow_alpha)
    shifted = Image.new("RGBA", background.size, (0, 0, 0, 0))
    shifted.alpha_composite(shadow, (12, 16))
    return Image.alpha_composite(background, shifted)


def build_grid(images: list[Image.Image], output_path: Path) -> None:
    if len(images) != 4:
        raise ValueError(f"Expected four images, got {len(images)}")
    tile_size = (512, 768)
    canvas = Image.new("RGB", (1024, 1536), (236, 235, 232))
    for index, image in enumerate(images):
        tile = image.resize(tile_size, Image.Resampling.LANCZOS)
        x = (index % 2) * tile_size[0]
        y = (index // 2) * tile_size[1]
        canvas.paste(tile, (x, y))
    canvas.save(output_path, compress_level=6)


def main() -> None:
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    composites: list[Image.Image] = []
    records: list[dict[str, object]] = []

    for name, rgba_name, background_name in CASES:
        subject_source = Image.open(args.crop_dir / rgba_name).convert("RGBA")
        background = Image.open(args.background_dir / background_name).convert("RGBA")
        subject = place_subject(
            subject_source,
            background.size,
            max_fraction=0.82,
            bottom_fraction=0.94,
        )
        with_shadow = add_soft_shadow(background, subject)
        result = Image.alpha_composite(with_shadow, subject).convert("RGB")
        output_path = args.output_dir / f"{name}_matched_composite.png"
        result.save(output_path, compress_level=6)
        composites.append(result)
        records.append(
            {
                "name": name,
                "subject": str((args.crop_dir / rgba_name).resolve()),
                "background": str((args.background_dir / background_name).resolve()),
                "output": str(output_path.resolve()),
                "size": list(result.size),
            }
        )

    grid_path = args.output_dir / "individual_backgrounds_four_grid.png"
    build_grid(composites, grid_path)
    metadata = {
        "workflow": "one Cutout four-grid -> split four RGBA subjects -> four individually matched backgrounds -> local composite",
        "records": records,
        "grid": str(grid_path.resolve()),
    }
    (args.output_dir / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(metadata, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
