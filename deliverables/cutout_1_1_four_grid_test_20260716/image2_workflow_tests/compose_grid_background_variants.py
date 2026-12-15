from __future__ import annotations

import argparse
import json
from pathlib import Path

from PIL import Image, ImageFilter

from compose_background_then_subject import place_subject


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Composite one fixed four-grid Cutout subject over multiple backgrounds."
    )
    parser.add_argument("--subject", type=Path, required=True)
    parser.add_argument("--background-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--soft-shadow", action="store_true")
    return parser.parse_args()


def add_soft_shadow(background: Image.Image, subject: Image.Image) -> Image.Image:
    alpha = subject.getchannel("A")
    shadow_alpha = alpha.filter(ImageFilter.GaussianBlur(radius=10))
    shadow_alpha = shadow_alpha.point(lambda value: round(value * 0.14))
    shadow = Image.new("RGBA", background.size, (28, 24, 22, 0))
    shadow.putalpha(shadow_alpha)
    shifted = Image.new("RGBA", background.size, (0, 0, 0, 0))
    shifted.alpha_composite(shadow, (6, 8))
    return Image.alpha_composite(background, shifted)


def main() -> None:
    args = parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    subject_source = Image.open(args.subject).convert("RGBA")
    results: list[dict[str, object]] = []

    for background_path in sorted(args.background_dir.glob("*.png")):
        background = Image.open(background_path).convert("RGBA")
        subject = place_subject(
            subject_source,
            background.size,
            max_fraction=0.96,
            bottom_fraction=0.96,
        )
        if args.soft_shadow:
            background = add_soft_shadow(background, subject)
        output_path = args.output_dir / f"{background_path.stem}_composite.png"
        Image.alpha_composite(background, subject).convert("RGB").save(
            output_path,
            compress_level=6,
        )
        results.append(
            {
                "background": str(background_path.resolve()),
                "output": str(output_path.resolve()),
                "size": list(background.size),
            }
        )

    metadata = {
        "workflow": "fixed Cutout 1.1 four-grid subject -> background variants -> local alpha composite",
        "subject": str(args.subject.resolve()),
        "results": results,
    }
    metadata_path = args.output_dir / "background_variant_metadata.json"
    metadata_path.write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(metadata, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
