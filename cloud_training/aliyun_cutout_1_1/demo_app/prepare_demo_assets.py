from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from PIL import Image


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build compact assets for the cloud demo workbench.")
    parser.add_argument("--review-root", type=Path, required=True)
    parser.add_argument("--background-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--review-count", type=int, default=100)
    parser.add_argument("--max-side", type=int, default=720)
    return parser.parse_args()


def save_resized(source: Path, destination: Path, *, mode: str, max_side: int) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as raw:
        image = raw.convert(mode)
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        if mode == "RGBA":
            image.save(destination, format="PNG", optimize=True)
        else:
            image.save(destination, format="JPEG", quality=88, optimize=True, progressive=True)


def copy_if_exists(source: Path, destination: Path) -> bool:
    if not source.is_file():
        return False
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)
    return True


def main() -> None:
    args = parse_args()
    review_root = args.review_root.resolve()
    background_root = args.background_root.resolve()
    output_root = args.output_root.resolve()
    if output_root.exists():
        shutil.rmtree(output_root)
    output_root.mkdir(parents=True, exist_ok=True)

    review_items: list[dict[str, str]] = []
    item_dirs = [
        path
        for path in sorted((review_root / "items").iterdir())
        if path.is_dir()
    ][: args.review_count]
    for index, item_dir in enumerate(item_dirs, start=1):
        item_output = output_root / "review_100" / "items" / item_dir.name
        input_path = item_dir / "input.jpg"
        cutout_path = item_dir / "cutout_1_1_rgba.png"
        checker_path = item_dir / "checker.jpg"
        if not input_path.exists() or not cutout_path.exists():
            continue
        save_resized(input_path, item_output / "input.jpg", mode="RGB", max_side=args.max_side)
        save_resized(cutout_path, item_output / "cutout_1_1_rgba.png", mode="RGBA", max_side=args.max_side)
        if checker_path.exists():
            save_resized(checker_path, item_output / "checker.jpg", mode="RGB", max_side=args.max_side)
        review_items.append({"index": str(index), "id": item_dir.name})

    copy_if_exists(review_root / "overview_100.jpg", output_root / "review_100" / "overview_100.jpg")
    copy_if_exists(review_root / "summary.json", output_root / "review_100" / "summary.json")

    background_items: list[dict[str, str]] = []
    final_dir = background_root / "final_10"
    result_dir = background_root / "final_results_v2"
    original_candidates = list(
        (background_root / "inputs" / "originals_final").glob("*")
    )
    for index, final_path in enumerate(sorted(final_dir.glob("*.png")), start=1):
        item_id = final_path.stem
        item_output = output_root / "backgrounds_10"
        save_resized(final_path, item_output / "final_10" / final_path.name, mode="RGB", max_side=args.max_side)
        source_dir = result_dir / item_id
        for name, mode in (
            ("source_rgba.png", "RGBA"),
            ("matched_background.png", "RGB"),
            ("final.png", "RGB"),
        ):
            source = source_dir / name
            if source.exists():
                save_resized(
                    source,
                    item_output / "final_results_v2" / item_id / name,
                    mode=mode,
                    max_side=args.max_side,
                )
        matching_original = next(
            (path for path in original_candidates if path.stem == item_id),
            None,
        )
        if matching_original is not None:
            save_resized(
                matching_original,
                item_output / "final_results_v2" / item_id / "input.jpg",
                mode="RGB",
                max_side=args.max_side,
            )
        background_items.append({"index": str(index), "id": item_id})

    copy_if_exists(background_root / "preview_10.jpg", output_root / "backgrounds_10" / "preview_10.jpg")
    copy_if_exists(
        background_root / "final_results_v2" / "review_contact_sheet.jpg",
        output_root / "backgrounds_10" / "review_contact_sheet.jpg",
    )
    manifest = {
        "review_count": len(review_items),
        "background_count": len(background_items),
        "review_root": "review_100",
        "background_root": "backgrounds_10",
        "max_side": args.max_side,
        "review_items": review_items,
        "background_items": background_items,
    }
    (output_root / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
