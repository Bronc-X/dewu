from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image

from compose_background_then_subject import place_subject


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Create neutral reference canvases for each four-grid Cutout subject."
    )
    parser.add_argument("--crop-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--size", default="1024x1536")
    return parser.parse_args()


def parse_size(value: str) -> tuple[int, int]:
    width, height = (int(part) for part in value.lower().split("x", 1))
    return width, height


def main() -> None:
    args = parse_args()
    width, height = parse_size(args.size)
    canvas_size = (width, height)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    records: list[dict[str, object]] = []

    for rgba_path in sorted(args.crop_dir.glob("*_rgba.png")):
        stem = rgba_path.stem.removesuffix("_rgba")
        rgba = Image.open(rgba_path).convert("RGBA")
        subject_canvas = place_subject(
            rgba,
            canvas_size,
            max_fraction=0.82,
            bottom_fraction=0.94,
        )
        reference = Image.new("RGB", canvas_size, (218, 216, 211))
        reference.paste(subject_canvas.convert("RGB"), mask=subject_canvas.getchannel("A"))
        out_path = args.output_dir / f"{stem}_reference_canvas.png"
        alpha_path = args.output_dir / f"{stem}_reference_alpha.png"
        reference.save(out_path, compress_level=6)
        subject_canvas.getchannel("A").save(alpha_path)
        records.append(
            {
                "source": str(rgba_path.resolve()),
                "reference": str(out_path.resolve()),
                "alpha": str(alpha_path.resolve()),
                "size": list(canvas_size),
            }
        )

    metadata = {"records": records}
    (args.output_dir / "metadata.json").write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(metadata, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
