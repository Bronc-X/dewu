from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


PROJECT_ROOT = Path(__file__).resolve().parents[1]
EVAL_ROOT = PROJECT_ROOT / "deliverables" / "production_compositing_eval_20260721"
OUTPUT_DIR = EVAL_ROOT / "12_route_comparison"
ROUTES = (
    (
        "four_independent",
        "4 independent Image 2 backgrounds",
        EVAL_ROOT / "08_four_grid_production_v3" / "cells" / "summary.json",
    ),
    (
        "single_grid_default",
        "1 Image 2 call: default four-grid",
        EVAL_ROOT / "10_four_grid_single_background_call" / "summary.json",
    ),
    (
        "single_grid_requested_hd",
        "1 Image 2 call: requested HD, channel downgraded",
        EVAL_ROOT / "11_four_grid_single_background_requested_hd" / "summary.json",
    ),
)


def _font(size: int) -> ImageFont.ImageFont:
    candidates = (
        Path("C:/Windows/Fonts/segoeui.ttf"),
        Path("C:/Windows/Fonts/arial.ttf"),
    )
    for candidate in candidates:
        if candidate.exists():
            return ImageFont.truetype(str(candidate), size=size)
    return ImageFont.load_default()


def _route_record(
    key: str,
    label: str,
    summary_path: Path,
) -> tuple[dict[str, object], Image.Image]:
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    preview_path = PROJECT_ROOT / Path(summary["preview"])
    preview = Image.open(preview_path).convert("RGB")
    cells = summary["cells"]
    record = {
        "key": key,
        "label": label,
        "summary": str(summary_path.relative_to(PROJECT_ROOT)),
        "preview": str(preview_path.relative_to(PROJECT_ROOT)),
        "status": summary["status"],
        "risk_tags": summary["risk_tags"],
        "model_call_accounting": summary["model_call_accounting"],
        "cell_statuses": [cell["status"] for cell in cells],
        "cell_upscale_factors": [
            cell["background_preflight"]["upscale_factor"] for cell in cells
        ],
        "cell_background_sharpness_ratios": [
            cell["background_sharpness_ratio"] for cell in cells
        ],
        "cell_risk_tags": [cell["risk_tags"] for cell in cells],
    }
    return record, preview


def main() -> None:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    records_and_previews = [
        _route_record(key, label, summary_path)
        for key, label, summary_path in ROUTES
    ]

    content_width = 1100
    header_height = 150
    gap = 28
    rendered: list[tuple[dict[str, object], Image.Image]] = []
    for record, preview in records_and_previews:
        scale = content_width / preview.width
        resized = preview.resize(
            (content_width, round(preview.height * scale)),
            Image.Resampling.LANCZOS,
        )
        rendered.append((record, resized))

    canvas_height = sum(header_height + image.height + gap for _, image in rendered) - gap
    canvas = Image.new("RGB", (content_width, canvas_height), "#f4f5f7")
    draw = ImageDraw.Draw(canvas)
    title_font = _font(34)
    body_font = _font(23)
    status_colors = {
        "pass": "#18864b",
        "review": "#b56a00",
        "fail": "#c63e35",
    }

    y = 0
    for record, preview in rendered:
        status = str(record["status"])
        draw.rectangle((0, y, 12, y + header_height), fill=status_colors[status])
        draw.text((32, y + 20), str(record["label"]), fill="#121417", font=title_font)
        calls = record["model_call_accounting"]
        upscales = " / ".join(f"{value:.2f}x" for value in record["cell_upscale_factors"])
        sharpness = " / ".join(
            f"{value:.3f}" for value in record["cell_background_sharpness_ratios"]
        )
        draw.text(
            (32, y + 70),
            (
                f"status={status}  total_calls={calls['total']}  "
                f"background_calls={calls['background_generation']}"
            ),
            fill="#30343a",
            font=body_font,
        )
        draw.text(
            (32, y + 108),
            f"upscale={upscales}  sharpness_ratio={sharpness}",
            fill="#555b64",
            font=body_font,
        )
        y += header_height
        canvas.paste(preview, (0, y))
        y += preview.height + gap

    comparison_path = OUTPUT_DIR / "comparison_three_background_routes.jpg"
    canvas.save(comparison_path, quality=92, subsampling=0)

    report = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "comparison_image": str(comparison_path.relative_to(PROJECT_ROOT)),
        "routes": [record for record, _ in records_and_previews],
        "conclusion": {
            "production_candidate": "four_independent",
            "single_call_grid_ready": False,
            "single_call_blocker": (
                "The current Image 2 channel returns too few pixels per quadrant, "
                "forcing 5.35x-6.76x enlargement before compositing."
            ),
        },
    }
    (OUTPUT_DIR / "route_comparison.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
