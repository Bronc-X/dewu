from __future__ import annotations

import argparse
import csv
import json
import random
import shutil
from collections import Counter
from pathlib import Path

import numpy as np
from PIL import Image


def read_manifest(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    return [
        row
        for row in rows
        if row.get("status") == "train"
        and row.get("screen_origin") == "real"
        and row.get("split") == "train"
    ]


def infer_pose(image: Image.Image) -> tuple[str, dict[str, float]]:
    alpha = np.asarray(image.getchannel("A"), dtype=np.uint8)
    foreground = alpha >= 32
    coordinates = np.argwhere(foreground)
    if not coordinates.size:
        return "standing", {"bbox_width_ratio": 0.0, "bbox_height_ratio": 0.0}
    top, left = coordinates.min(axis=0)
    bottom, right = coordinates.max(axis=0)
    height, width = alpha.shape
    bbox_width_ratio = float((right - left + 1) / max(width, 1))
    bbox_height_ratio = float((bottom - top + 1) / max(height, 1))
    lower_band = foreground[int(height * 0.72) :, :]
    lower_width_ratio = float(
        np.any(lower_band, axis=0).sum() / max(width, 1)
    )
    if bbox_width_ratio >= 0.58 or lower_width_ratio >= 0.52:
        pose = "sitting"
    elif bbox_height_ratio < 0.72 and bbox_width_ratio >= 0.42:
        pose = "leaning"
    else:
        pose = "standing"
    return pose, {
        "bbox_width_ratio": round(bbox_width_ratio, 6),
        "bbox_height_ratio": round(bbox_height_ratio, 6),
        "lower_width_ratio": round(lower_width_ratio, 6),
    }


def fit_rgba(image: Image.Image, max_side: int) -> Image.Image:
    image = image.convert("RGBA")
    scale = min(1.0, max_side / max(image.size))
    if scale >= 1.0:
        return image
    size = (
        max(1, round(image.width * scale)),
        max(1, round(image.height * scale)),
    )
    channels = [
        image.getchannel(channel).resize(size, Image.Resampling.LANCZOS)
        for channel in ("R", "G", "B", "A")
    ]
    return Image.merge("RGBA", tuple(channels))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build a cost-bounded Wanx v3 adaptive-background teacher batch."
    )
    parser.add_argument("--cutout-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--subject-count", type=int, default=48)
    parser.add_argument("--scenes-per-subject", type=int, default=2)
    parser.add_argument("--candidates-per-scene", type=int, default=4)
    parser.add_argument("--max-side", type=int, default=1536)
    parser.add_argument("--seed", type=int, default=20260811)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    script_root = Path(__file__).resolve().parent
    templates = json.loads(
        (script_root / "scene_templates.json").read_text(encoding="utf-8")
    )
    rows = read_manifest(args.manifest.resolve())
    rng = random.Random(args.seed)
    rng.shuffle(rows)
    selected = rows[: min(args.subject_count, len(rows))]
    output_root = args.output_root.resolve()
    subjects_dir = output_root / "subjects"
    subjects_dir.mkdir(parents=True, exist_ok=True)

    requests: list[dict[str, object]] = []
    pose_counts: Counter[str] = Counter()
    for row in selected:
        source_id = row["id"]
        source_path = args.cutout_dir.resolve() / f"{source_id}.png"
        if not source_path.exists():
            continue
        with Image.open(source_path) as raw:
            subject = fit_rgba(raw, args.max_side)
        pose, geometry = infer_pose(subject)
        pose_counts[pose] += 1
        subject_path = subjects_dir / f"{source_id}.png"
        subject.save(subject_path, format="PNG", optimize=True)

        compatible = [
            template
            for template in templates
            if pose in template["pose_fit"]
        ]
        safe = [
            template
            for template in compatible
            if template["scene_level"] == "L1_product_safe"
        ]
        contextual = [
            template
            for template in compatible
            if template["scene_level"] != "L1_product_safe"
        ]
        rng.shuffle(safe)
        rng.shuffle(contextual)
        chosen = (safe[:1] + contextual[:1])[: args.scenes_per_subject]
        if len(chosen) < args.scenes_per_subject:
            remaining = [
                template for template in compatible if template not in chosen
            ]
            chosen.extend(remaining[: args.scenes_per_subject - len(chosen)])

        for template in chosen:
            request_id = f"{source_id}__{template['id']}"
            requests.append(
                {
                    "request_id": request_id,
                    "subject_id": source_id,
                    "subject_local_path": subject_path.relative_to(output_root).as_posix(),
                    "subject_public_url": "",
                    "pose": pose,
                    "geometry": geometry,
                    "scene_id": template["id"],
                    "scene_level": template["scene_level"],
                    "provider": "aliyun_model_studio",
                    "model": "wanx-background-generation-v2",
                    "input": {
                        "base_image_url": "",
                        "ref_prompt": template["prompt"],
                        "neg_ref_prompt": template["negative_prompt"],
                    },
                    "parameters": {
                        "model_version": "v3",
                        "n": args.candidates_per_scene,
                    },
                    "status": "awaiting_public_url_and_api_key",
                }
            )

    requests_path = output_root / "teacher_requests.jsonl"
    with requests_path.open("w", encoding="utf-8") as handle:
        for request in requests:
            handle.write(json.dumps(request, ensure_ascii=False) + "\n")

    generated_images = len(requests) * args.candidates_per_scene
    free_images = 500
    paid_images = max(0, generated_images - free_images)
    summary = {
        "subject_count": len(selected),
        "request_count": len(requests),
        "candidates_per_request": args.candidates_per_scene,
        "planned_generated_images": generated_images,
        "official_free_image_allowance": free_images,
        "estimated_paid_images_after_free_allowance": paid_images,
        "estimated_overage_cny_at_0_08_per_image": round(paid_images * 0.08, 2),
        "pose_counts": dict(pose_counts),
        "model": "wanx-background-generation-v2",
        "model_version": "v3",
        "next_step": (
            "Upload subjects to an accessible OSS location, fill subject_public_url "
            "and input.base_image_url, then execute only after the Model Studio API "
            "key and workspace ID are configured."
        ),
    }
    (output_root / "teacher_batch_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
