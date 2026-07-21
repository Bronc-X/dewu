from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.image_ops.grid_batch import process_four_grid, split_four_grid_image


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Split one Cutout four-grid RGBA, composite four backgrounds, and run QA.",
    )
    parser.add_argument("--rgba", type=Path, required=True)
    backgrounds = parser.add_mutually_exclusive_group(required=True)
    backgrounds.add_argument(
        "--background",
        type=Path,
        action="append",
        help="Repeat exactly four times in top-left, top-right, bottom-left, bottom-right order.",
    )
    backgrounds.add_argument(
        "--background-grid",
        type=Path,
        help="One generated 2x2 background sheet; split it into four cells before compositing.",
    )
    parser.add_argument("--output-dir", type=Path, required=True)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.background_grid:
        background_paths, _ = split_four_grid_image(
            args.background_grid,
            args.output_dir / "background_cells",
        )
        background_generation_calls = 1
        background_source = "single_four_grid_image"
    else:
        background_paths = args.background or []
        if len(background_paths) != 4:
            raise ValueError("--background must be repeated exactly four times.")
        background_generation_calls = 4
        background_source = "independent_images"

    summary = process_four_grid(
        args.rgba,
        background_paths,
        args.output_dir,
        background_generation_calls=background_generation_calls,
        background_source=background_source,
    )
    print(json.dumps(summary, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
