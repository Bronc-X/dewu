from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from PIL import Image


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Composite Cutout RGBA subjects over generated Image 2 backgrounds."
    )
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--single-background", type=Path, required=True)
    parser.add_argument("--grid-background", type=Path, required=True)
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


def composite(
    background_path: Path,
    subject_path: Path,
    output_path: Path,
    max_fraction: float,
    bottom_fraction: float,
) -> dict[str, object]:
    background = Image.open(background_path).convert("RGBA")
    subject = place_subject(
        Image.open(subject_path).convert("RGBA"),
        background.size,
        max_fraction=max_fraction,
        bottom_fraction=bottom_fraction,
    )

    result = Image.alpha_composite(background, subject).convert("RGB")
    result.save(output_path, compress_level=6)
    return {
            "background": str(background_path.resolve()),
            "subject": str(subject_path.resolve()),
            "output": str(output_path.resolve()),
            "size": list(result.size),
            "placement": {
                "max_fraction": max_fraction,
                "bottom_fraction": bottom_fraction,
            },
        }


def main() -> None:
    args = parse_args()
    single_dir = args.input_dir / "single"
    grid_dir = args.input_dir / "grid"
    args.output_dir.mkdir(parents=True, exist_ok=True)

    single_background_out = args.output_dir / "01_single_generated_background.png"
    grid_background_out = args.output_dir / "02_grid_generated_background.png"
    shutil.copy2(args.single_background, single_background_out)
    shutil.copy2(args.grid_background, grid_background_out)

    cases = [
        (
            "single_background_then_composite",
            single_background_out,
            single_dir / "single_subject_rgba.png",
            args.output_dir / "01_single_background_then_composite.png",
            0.82,
            0.94,
        ),
        (
            "grid_background_then_composite",
            grid_background_out,
            grid_dir / "grid_subject_rgba.png",
            args.output_dir / "02_grid_background_then_composite.png",
            0.96,
            0.96,
        ),
    ]

    metadata: dict[str, object] = {
        "workflow": "Cutout 1.1 -> generate empty background -> local alpha composite",
        "cases": [],
    }
    for (
        name,
        background_path,
        subject_path,
        output_path,
        max_fraction,
        bottom_fraction,
    ) in cases:
        case = composite(
            background_path,
            subject_path,
            output_path,
            max_fraction=max_fraction,
            bottom_fraction=bottom_fraction,
        )
        case["name"] = name
        metadata["cases"].append(case)

    (args.output_dir / "background_then_composite_metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(metadata, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
