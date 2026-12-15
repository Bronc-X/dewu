from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.workflows.local_composite_batch import run_local_composite_batch


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the local Cutout 1.1 plus generated-background workflow.",
    )
    parser.add_argument("--subjects-dir", type=Path, required=True)
    parser.add_argument("--backgrounds-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--background-generation-calls", type=int, default=10)
    parser.add_argument("--background-source", default="codex_image_gen")
    args = parser.parse_args()

    subjects = sorted(args.subjects_dir.glob("*.png"))
    backgrounds = sorted(args.backgrounds_dir.glob("*.png"))
    manifest = run_local_composite_batch(
        subjects,
        backgrounds,
        args.output_dir,
        background_generation_calls=args.background_generation_calls,
        background_source=args.background_source,
    )
    print(json.dumps(manifest, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
