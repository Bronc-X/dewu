from __future__ import annotations

import argparse
import csv
import html
import json
import math
import random
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image, ImageDraw


GROUP_ORDER = ("green_real", "green_synthetic", "white", "neutral")
GROUP_WEIGHTS = {
    "green_real": 0.02,
    "green_synthetic": 0.35,
    "white": 0.43,
    "neutral": 0.20,
}


class Block(nn.Module):
    def __init__(self, input_channels: int, output_channels: int) -> None:
        super().__init__()
        self.net = nn.Sequential(
            nn.Conv2d(input_channels, output_channels, 3, padding=1),
            nn.GroupNorm(min(8, output_channels), output_channels),
            nn.SiLU(inplace=False),
            nn.Conv2d(output_channels, output_channels, 3, padding=1),
            nn.GroupNorm(min(8, output_channels), output_channels),
            nn.SiLU(inplace=False),
        )

    def forward(self, inputs: torch.Tensor) -> torch.Tensor:
        return self.net(inputs)


class Refiner(nn.Module):
    def __init__(self) -> None:
        super().__init__()
        self.e1 = Block(4, 32)
        self.e2 = Block(32, 64)
        self.e3 = Block(64, 128)
        self.d2 = Block(128 + 64, 64)
        self.d1 = Block(64 + 32, 32)
        self.out = nn.Conv2d(32, 1, 1)

    def forward(
        self,
        image_rgb01: torch.Tensor,
        base_mask: torch.Tensor,
    ) -> torch.Tensor:
        inputs = torch.cat((image_rgb01, base_mask), dim=1)
        e1 = self.e1(inputs)
        e2 = self.e2(F.avg_pool2d(e1, 2))
        e3 = self.e3(F.avg_pool2d(e2, 2))
        u2 = F.interpolate(
            e3,
            size=e2.shape[-2:],
            mode="bilinear",
            align_corners=False,
        )
        d2 = self.d2(torch.cat((u2, e2), dim=1))
        u1 = F.interpolate(
            d2,
            size=e1.shape[-2:],
            mode="bilinear",
            align_corners=False,
        )
        d1 = self.d1(torch.cat((u1, e1), dim=1))
        return self.out(d1)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate a stratified Cutout 1.1 review batch."
    )
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--batch-size", type=int, default=2)
    parser.add_argument("--seed", type=int, default=20260811)
    parser.add_argument(
        "--device",
        choices=("auto", "cuda", "cpu"),
        default="auto",
    )
    parser.add_argument(
        "--existing-base-only",
        action="store_true",
        help="Skip validation rows whose BiRefNet base mask is unavailable.",
    )
    return parser.parse_args()


def metric_group(row: dict[str, str]) -> str:
    screen_type = row.get("screen_type", "neutral")
    origin = row.get("screen_origin", "real")
    if screen_type == "green":
        return "green_synthetic" if origin == "synthetic" else "green_real"
    return screen_type


def read_validation_rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    selected = [
        row
        for row in rows
        if row.get("status") == "train" and row.get("split") == "val"
    ]
    if not selected:
        raise RuntimeError(f"manifest has no validation rows: {path}")
    return selected


def stratified_sample(
    rows: list[dict[str, str]],
    count: int,
    seed: int,
) -> list[dict[str, str]]:
    if count <= 0:
        raise ValueError("count must be positive")
    if count > len(rows):
        raise ValueError(f"requested {count} rows but only {len(rows)} are available")

    rng = random.Random(seed)
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        grouped[metric_group(row)].append(row)
    for group_rows in grouped.values():
        rng.shuffle(group_rows)

    active_groups = [group for group in GROUP_ORDER if grouped.get(group)]
    quotas = {
        group: min(
            len(grouped[group]),
            int(round(count * GROUP_WEIGHTS[group])),
        )
        for group in active_groups
    }
    if count >= len(active_groups):
        for group in active_groups:
            quotas[group] = max(1, quotas[group])
    while sum(quotas.values()) > count:
        candidates = [
            group
            for group in reversed(GROUP_ORDER)
            if quotas.get(group, 0) > 0
            and (
                count < len(active_groups)
                or quotas[group] > 1
            )
        ]
        if not candidates:
            break
        quotas[candidates[0]] -= 1

    chosen: list[dict[str, str]] = []
    offsets: dict[str, int] = {}
    for group in GROUP_ORDER:
        take = quotas.get(group, 0)
        chosen.extend(grouped.get(group, [])[:take])
        offsets[group] = take

    while len(chosen) < count:
        progressed = False
        for group in ("white", "green_synthetic", "neutral", "green_real"):
            offset = offsets.get(group, 0)
            group_rows = grouped.get(group, [])
            if offset >= len(group_rows):
                continue
            chosen.append(group_rows[offset])
            offsets[group] = offset + 1
            progressed = True
            if len(chosen) == count:
                break
        if not progressed:
            raise RuntimeError("could not fill the requested stratified sample")

    rng.shuffle(chosen)
    return chosen


def resolve_path(root: Path, raw_path: str) -> Path:
    path = Path(raw_path)
    return path if path.is_absolute() else root / path


def load_rgb(path: Path) -> Image.Image:
    return Image.open(path).convert("RGB")


def load_mask(path: Path) -> Image.Image:
    return Image.open(path).convert("L")


def image_tensor(image: Image.Image) -> torch.Tensor:
    array = np.asarray(image, dtype=np.float32) / 255.0
    return torch.from_numpy(array).permute(2, 0, 1).contiguous()


def mask_tensor(mask: Image.Image) -> torch.Tensor:
    array = np.asarray(mask, dtype=np.float32) / 255.0
    return torch.from_numpy(array)[None].contiguous()


def mask_image(mask: torch.Tensor) -> Image.Image:
    array = (
        mask.detach().cpu().squeeze().numpy() * 255.0
    ).clip(0, 255).astype(np.uint8)
    return Image.fromarray(array, mode="L")


def checkerboard(size: tuple[int, int], tile: int = 32) -> Image.Image:
    width, height = size
    y, x = np.indices((height, width))
    pattern = ((x // tile) + (y // tile)) % 2
    colors = np.where(pattern[..., None] == 0, 235, 195).astype(np.uint8)
    rgb = np.repeat(colors, 3, axis=2)
    return Image.fromarray(rgb, mode="RGB")


def composite_on(
    image: Image.Image,
    alpha: Image.Image,
    background: Image.Image,
) -> Image.Image:
    rgba = image.convert("RGBA")
    rgba.putalpha(alpha)
    return Image.alpha_composite(background.convert("RGBA"), rgba).convert("RGB")


def sample_metrics(
    prediction: torch.Tensor,
    target: torch.Tensor,
) -> tuple[float, float]:
    prediction = prediction.float()
    target = target.float()
    mae = float((prediction - target).abs().mean().item())
    intersection = float((prediction * target).sum().item())
    denominator = float(prediction.sum().item() + target.sum().item())
    dice = (2.0 * intersection + 1e-6) / (denominator + 1e-6)
    return mae, dice


def fit_tile(image: Image.Image, size: int) -> Image.Image:
    preview = image.copy()
    preview.thumbnail((size, size), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (size, size), "white")
    x = (size - preview.width) // 2
    y = (size - preview.height) // 2
    canvas.paste(preview.convert("RGB"), (x, y))
    return canvas


def make_contact_sheet(
    records: list[dict[str, Any]],
    output_path: Path,
    *,
    title: str,
    rows_per_page: int = 10,
) -> None:
    tile = 220
    label_height = 42
    header_height = 44
    columns = (
        ("input", "Input"),
        ("target", "Target alpha"),
        ("base", "BiRefNet"),
        ("refined", "Cutout 1.1"),
        ("checker", "Checker"),
        ("magenta", "Edge check"),
    )
    page_records = records[:rows_per_page]
    canvas = Image.new(
        "RGB",
        (
            tile * len(columns),
            header_height + (tile + label_height) * len(page_records),
        ),
        "white",
    )
    draw = ImageDraw.Draw(canvas)
    draw.text((8, 12), title, fill="black")
    for row_index, record in enumerate(page_records):
        y = header_height + row_index * (tile + label_height)
        for column_index, (key, column_title) in enumerate(columns):
            x = column_index * tile
            label = column_title
            if column_index == 0:
                label = (
                    f"{record['id']} [{record['group']}] "
                    f"MAE {record['mae']:.5f}"
                )
            draw.text((x + 5, y + 5), label, fill="black")
            image = Image.open(record[key]).convert("RGB")
            canvas.paste(fit_tile(image, tile), (x, y + label_height))
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="JPEG", quality=92)


def make_overview(records: list[dict[str, Any]], output_path: Path) -> None:
    columns = 10
    tile = 180
    label_height = 24
    rows = math.ceil(len(records) / columns)
    canvas = Image.new(
        "RGB",
        (columns * tile, rows * (tile + label_height)),
        "white",
    )
    draw = ImageDraw.Draw(canvas)
    for index, record in enumerate(records):
        x = (index % columns) * tile
        y = (index // columns) * (tile + label_height)
        draw.text(
            (x + 4, y + 4),
            f"{index + 1:03d} {record['group']}",
            fill="black",
        )
        image = Image.open(record["checker"]).convert("RGB")
        canvas.paste(fit_tile(image, tile), (x, y + label_height))
    canvas.save(output_path, format="JPEG", quality=92)


def aggregate_metrics(records: list[dict[str, Any]]) -> dict[str, Any]:
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    grouped["overall"] = records
    for record in records:
        grouped[record["group"]].append(record)

    result: dict[str, Any] = {}
    for group, group_records in grouped.items():
        result[group] = {
            "count": len(group_records),
            "base_mae": float(np.mean([row["base_mae"] for row in group_records])),
            "base_dice": float(np.mean([row["base_dice"] for row in group_records])),
            "refined_mae": float(np.mean([row["mae"] for row in group_records])),
            "refined_dice": float(np.mean([row["dice"] for row in group_records])),
            "mae_delta": float(
                np.mean([row["mae_delta"] for row in group_records])
            ),
            "improved_count": sum(row["mae_delta"] < 0 for row in group_records),
        }
    return result


def write_csv(records: list[dict[str, Any]], path: Path) -> None:
    fields = (
        "index",
        "id",
        "group",
        "mae",
        "dice",
        "base_mae",
        "base_dice",
        "mae_delta",
        "input",
        "target",
        "base",
        "refined",
        "cutout",
        "checker",
        "magenta",
    )
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for record in records:
            writer.writerow({field: record[field] for field in fields})


def write_html(records: list[dict[str, Any]], path: Path) -> None:
    rows: list[str] = []
    for record in records:
        cells = []
        for key in ("input", "target", "base", "refined", "checker", "magenta"):
            relative = Path(record[key]).relative_to(path.parent).as_posix()
            cells.append(
                f'<td><a href="{html.escape(relative)}">'
                f'<img loading="lazy" src="{html.escape(relative)}"></a></td>'
            )
        rows.append(
            "<tr>"
            f"<td>{record['index']:03d}</td>"
            f"<td>{html.escape(record['id'])}</td>"
            f"<td>{html.escape(record['group'])}</td>"
            f"<td>{record['mae']:.6f}</td>"
            f"<td>{record['dice']:.6f}</td>"
            f"<td>{record['mae_delta']:+.6f}</td>"
            + "".join(cells)
            + "</tr>"
        )

    document = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cutout 1.1 - 100 image review</title>
<style>
body {{ margin: 0; font-family: Arial, sans-serif; color: #161616; }}
header {{ position: sticky; top: 0; background: #fff; padding: 12px 16px;
  border-bottom: 1px solid #bbb; z-index: 2; }}
table {{ border-collapse: collapse; width: 100%; }}
th, td {{ border-bottom: 1px solid #ddd; padding: 6px; text-align: left;
  vertical-align: top; white-space: nowrap; }}
th {{ position: sticky; top: 49px; background: #f2f2f2; z-index: 1; }}
img {{ display: block; width: 150px; height: 150px; object-fit: contain;
  background: #eee; }}
</style>
</head>
<body>
<header><strong>Cutout 1.1 - stratified 100 image review</strong></header>
<table>
<thead><tr>
<th>#</th><th>ID</th><th>Group</th><th>MAE</th><th>Dice</th><th>MAE delta</th>
<th>Input</th><th>Target alpha</th><th>BiRefNet</th><th>Cutout 1.1</th>
<th>Checker</th><th>Edge check</th>
</tr></thead>
<tbody>
{''.join(rows)}
</tbody>
</table>
</body>
</html>
"""
    path.write_text(document, encoding="utf-8")


def simple_checkpoint_metadata(checkpoint: Any) -> dict[str, Any]:
    if not isinstance(checkpoint, dict):
        return {}
    metadata: dict[str, Any] = {}
    for key in ("epoch", "best_metric", "manifest_sha256"):
        value = checkpoint.get(key)
        if isinstance(value, (str, int, float, bool)) or value is None:
            metadata[key] = value
    return metadata


def main() -> None:
    args = parse_args()
    started = time.perf_counter()
    data_root = args.data_root.resolve()
    manifest = args.manifest.resolve()
    checkpoint_path = args.checkpoint.resolve()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    rows = read_validation_rows(manifest)
    skipped_missing_base = 0
    if args.existing_base_only:
        available_rows = [
            row
            for row in rows
            if resolve_path(data_root, row["base_mask"]).exists()
        ]
        skipped_missing_base = len(rows) - len(available_rows)
        rows = available_rows
        if not rows:
            raise RuntimeError("no validation rows have an existing base mask")
    selected = stratified_sample(rows, args.count, args.seed)
    if args.device == "cuda" and not torch.cuda.is_available():
        raise RuntimeError("CUDA was requested but is unavailable")
    if args.device == "cpu":
        device = torch.device("cpu")
    else:
        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    checkpoint = torch.load(
        checkpoint_path,
        map_location="cpu",
        weights_only=False,
    )
    state = (
        checkpoint["model"]
        if isinstance(checkpoint, dict) and "model" in checkpoint
        else checkpoint
    )
    model = Refiner().to(device)
    model.load_state_dict(state, strict=True)
    model.eval()

    records: list[dict[str, Any]] = []
    for batch_start in range(0, len(selected), args.batch_size):
        batch_rows = selected[batch_start : batch_start + args.batch_size]
        loaded: list[tuple[dict[str, str], Image.Image, Image.Image, Image.Image]] = []
        for row in batch_rows:
            loaded.append(
                (
                    row,
                    load_rgb(resolve_path(data_root, row["image"])),
                    load_mask(resolve_path(data_root, row["base_mask"])),
                    load_mask(resolve_path(data_root, row["mask"])),
                )
            )

        images = torch.stack([image_tensor(item[1]) for item in loaded]).to(device)
        bases = torch.stack([mask_tensor(item[2]) for item in loaded]).to(device)
        targets = torch.stack([mask_tensor(item[3]) for item in loaded]).to(device)
        with torch.inference_mode():
            with torch.autocast(
                device_type=device.type,
                dtype=torch.float16,
                enabled=device.type == "cuda",
            ):
                logits = model(images, bases)
            predictions = torch.sigmoid(logits.float())

        for item_index, (row, source, base_pil, target_pil) in enumerate(loaded):
            record_index = batch_start + item_index + 1
            sid = row["id"]
            group = metric_group(row)
            item_dir = output_dir / "items" / f"{record_index:03d}_{sid}"
            item_dir.mkdir(parents=True, exist_ok=True)

            prediction = predictions[item_index, 0].cpu()
            base = bases[item_index, 0].cpu()
            target = targets[item_index, 0].cpu()
            refined_pil = mask_image(prediction)
            mae, dice = sample_metrics(prediction, target)
            base_mae, base_dice = sample_metrics(base, target)

            input_path = item_dir / "input.jpg"
            target_path = item_dir / "target.png"
            base_path = item_dir / "birefnet.png"
            refined_path = item_dir / "cutout_1_1_alpha.png"
            cutout_path = item_dir / "cutout_1_1_rgba.png"
            checker_path = item_dir / "checker.jpg"
            magenta_path = item_dir / "magenta_edge_check.jpg"

            source.save(input_path, format="JPEG", quality=95)
            target_pil.save(target_path, format="PNG", optimize=True)
            base_pil.save(base_path, format="PNG", optimize=True)
            refined_pil.save(refined_path, format="PNG", optimize=True)
            rgba = source.convert("RGBA")
            rgba.putalpha(refined_pil)
            rgba.save(cutout_path, format="PNG", optimize=True)
            composite_on(
                source,
                refined_pil,
                checkerboard(source.size),
            ).save(checker_path, format="JPEG", quality=93)
            composite_on(
                source,
                refined_pil,
                Image.new("RGB", source.size, (196, 0, 74)),
            ).save(magenta_path, format="JPEG", quality=93)

            record = {
                "index": record_index,
                "id": sid,
                "group": group,
                "mae": mae,
                "dice": dice,
                "base_mae": base_mae,
                "base_dice": base_dice,
                "mae_delta": mae - base_mae,
                "input": str(input_path),
                "target": str(target_path),
                "base": str(base_path),
                "refined": str(refined_path),
                "cutout": str(cutout_path),
                "checker": str(checker_path),
                "magenta": str(magenta_path),
            }
            records.append(record)
            print(
                json.dumps(
                    {
                        "event": "review_item",
                        "index": record_index,
                        "count": len(selected),
                        "id": sid,
                        "group": group,
                        "mae": round(mae, 8),
                        "dice": round(dice, 8),
                        "mae_delta": round(mae - base_mae, 8),
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )

    write_csv(records, output_dir / "metrics.csv")
    write_html(records, output_dir / "index.html")
    make_overview(records, output_dir / "overview_100.jpg")
    contact_dir = output_dir / "contact_sheets"
    for page_start in range(0, len(records), 10):
        page = records[page_start : page_start + 10]
        make_contact_sheet(
            page,
            contact_dir / f"review_{page_start + 1:03d}_{page_start + len(page):03d}.jpg",
            title=(
                f"Cutout 1.1 review {page_start + 1:03d}-"
                f"{page_start + len(page):03d}"
            ),
        )
    worst = sorted(records, key=lambda row: row["mae"], reverse=True)[:20]
    make_contact_sheet(
        worst,
        output_dir / "worst_20.jpg",
        title="Cutout 1.1 worst 20 by validation MAE",
        rows_per_page=20,
    )
    regressions = sorted(
        (record for record in records if record["mae_delta"] > 0),
        key=lambda record: record["mae_delta"],
        reverse=True,
    )
    if regressions:
        make_contact_sheet(
            regressions,
            output_dir / "regressions.jpg",
            title="Cutout 1.1 regressions versus BiRefNet",
            rows_per_page=len(regressions),
        )

    summary = {
        "ok": True,
        "device": str(device),
        "gpu": torch.cuda.get_device_name(0) if device.type == "cuda" else None,
        "torch": torch.__version__,
        "cuda": torch.version.cuda,
        "count": len(records),
        "seed": args.seed,
        "existing_base_only": args.existing_base_only,
        "skipped_missing_base": skipped_missing_base,
        "checkpoint": str(checkpoint_path),
        "checkpoint_metadata": simple_checkpoint_metadata(checkpoint),
        "manifest": str(manifest),
        "group_counts": {
            group: sum(record["group"] == group for record in records)
            for group in GROUP_ORDER
        },
        "metrics": aggregate_metrics(records),
        "seconds": round(time.perf_counter() - started, 3),
    }
    (output_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({"event": "review_complete", **summary}, ensure_ascii=False))


if __name__ == "__main__":
    main()
