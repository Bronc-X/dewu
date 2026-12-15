from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from typing import Any


APP_ROOT = Path(__file__).resolve().parent
DEFAULT_ASSET_ROOT = APP_ROOT / "demo_assets"
DEFAULT_OUTPUT_ROOT = APP_ROOT / "static_site"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build a standalone static demo for OSS.")
    parser.add_argument("--asset-root", type=Path, default=DEFAULT_ASSET_ROOT)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--archive", action="store_true")
    return parser.parse_args()


def load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"{path} must contain a JSON object.")
    return payload


def asset_url(*parts: str) -> str:
    return "/".join(("assets", *parts))


def build_samples(asset_root: Path) -> dict[str, Any]:
    review_root = asset_root / "review_100"
    background_root = asset_root / "backgrounds_10"
    review_items: list[dict[str, str]] = []
    items_root = review_root / "items"
    for item_dir in sorted(path for path in items_root.iterdir() if path.is_dir())[:100]:
        input_path = item_dir / "input.jpg"
        cutout_path = item_dir / "cutout_1_1_rgba.png"
        checker_path = item_dir / "checker.jpg"
        if not input_path.is_file() or not cutout_path.is_file():
            continue
        review_items.append(
            {
                "id": item_dir.name,
                "input": asset_url("review_100", "items", item_dir.name, input_path.name),
                "cutout": asset_url("review_100", "items", item_dir.name, cutout_path.name),
                "checker": asset_url("review_100", "items", item_dir.name, checker_path.name)
                if checker_path.is_file()
                else "",
            }
        )

    background_items: list[dict[str, str]] = []
    final_dir = background_root / "final_10"
    for final_path in sorted(final_dir.glob("*.png")):
        result_dir = background_root / "final_results_v2" / final_path.stem
        background_items.append(
            {
                "id": final_path.stem,
                "final": asset_url("backgrounds_10", "final_10", final_path.name),
                "input": asset_url(
                    "backgrounds_10",
                    "final_results_v2",
                    final_path.stem,
                    "input.jpg",
                )
                if (result_dir / "input.jpg").is_file()
                else asset_url("backgrounds_10", "final_10", final_path.name),
                "cutout": asset_url(
                    "backgrounds_10",
                    "final_results_v2",
                    final_path.stem,
                    "source_rgba.png",
                ),
                "background": asset_url(
                    "backgrounds_10",
                    "final_results_v2",
                    final_path.stem,
                    "matched_background.png",
                ),
            }
        )

    featured: dict[str, str] = {}
    if background_items:
        featured = dict(background_items[0])
    return {
        "review": {
            "count": len(review_items),
            "overview": asset_url("review_100", "overview_100.jpg"),
            "items": review_items,
        },
        "backgrounds": {
            "count": len(background_items),
            "preview": asset_url("backgrounds_10", "preview_10.jpg"),
            "items": background_items,
        },
        "featured": featured,
    }


def validate_output_root(output_root: Path) -> None:
    resolved = output_root.resolve()
    if resolved == Path(resolved.anchor) or resolved in {APP_ROOT, APP_ROOT.parent}:
        raise ValueError(f"Refusing unsafe output root: {resolved}")


def main() -> None:
    args = parse_args()
    asset_root = args.asset_root.resolve()
    output_root = args.output_root.resolve()
    validate_output_root(output_root)
    if output_root.exists():
        shutil.rmtree(output_root)
    output_root.mkdir(parents=True)

    shutil.copy2(APP_ROOT / "templates" / "index.html", output_root / "index.html")
    shutil.copytree(APP_ROOT / "static", output_root / "static")
    shutil.copytree(asset_root / "review_100", output_root / "assets" / "review_100")
    shutil.copytree(asset_root / "backgrounds_10", output_root / "assets" / "backgrounds_10")

    training = load_json(asset_root / "training_evidence.json")
    demo_data = {
        "mode": "static_snapshot",
        "health": {
            "ok": True,
            "device": "cuda",
            "gpu": "NVIDIA A10",
            "checkpoint_ready": True,
            "birefnet_ready": True,
            "background_generation_ready": False,
            "source": "verified_cloud_snapshot",
        },
        "samples": build_samples(asset_root),
        "training": training,
    }
    (output_root / "demo-data.json").write_text(
        json.dumps(demo_data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (output_root / "robots.txt").write_text(
        "User-agent: *\nDisallow:\n",
        encoding="ascii",
    )

    files = [path for path in output_root.rglob("*") if path.is_file()]
    manifest = {
        "output_root": str(output_root),
        "file_count": len(files),
        "size_mib": round(sum(path.stat().st_size for path in files) / (1024 * 1024), 2),
        "entry": "index.html",
    }
    (output_root / "build-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    if args.archive:
        archive = shutil.make_archive(str(output_root), "zip", root_dir=output_root)
        manifest["archive"] = archive
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
