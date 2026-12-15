from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
import signal
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image, ImageDraw
from torch.utils.data import DataLoader, Dataset, WeightedRandomSampler
from transformers import AutoModelForImageSegmentation


MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)
STOP_REQUESTED = False


def request_stop(signum: int, _frame: object) -> None:
    global STOP_REQUESTED
    STOP_REQUESTED = True
    print(
        json.dumps(
            {"event": "stop_requested", "signal": signum},
            ensure_ascii=False,
        ),
        flush=True,
    )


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


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_manifest(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle))
    trainable = [row for row in rows if row.get("status") == "train"]
    if not trainable:
        raise RuntimeError(f"manifest has no trainable rows: {path}")
    return trainable


def resolve_path(root: Path, raw_path: str) -> Path:
    path = Path(raw_path)
    return path if path.is_absolute() else root / path


def metric_group(row: dict[str, str]) -> str:
    screen_type = row.get("screen_type", "neutral")
    origin = row.get("screen_origin", "real")
    if screen_type == "green":
        return "green_synthetic" if origin == "synthetic" else "green_real"
    return screen_type


class CutoutDataset(Dataset):
    def __init__(
        self,
        rows: list[dict[str, str]],
        data_root: Path,
        augment: bool,
    ) -> None:
        self.rows = rows
        self.data_root = data_root
        self.augment = augment

    def __len__(self) -> int:
        return len(self.rows)

    def __getitem__(
        self,
        index: int,
    ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor, str, str]:
        row = self.rows[index]
        image_path = resolve_path(self.data_root, row["image"])
        mask_path = resolve_path(self.data_root, row["mask"])
        base_path = resolve_path(self.data_root, row["base_mask"])

        image = Image.open(image_path).convert("RGB")
        target = Image.open(mask_path).convert("L")
        base = Image.open(base_path).convert("L")
        image_array = np.asarray(image, dtype=np.float32) / 255.0
        target_array = np.asarray(target, dtype=np.float32) / 255.0
        base_array = np.asarray(base, dtype=np.float32) / 255.0

        image_tensor = torch.from_numpy(image_array).permute(2, 0, 1).contiguous()
        target_tensor = torch.from_numpy(target_array)[None].contiguous()
        base_tensor = torch.from_numpy(base_array)[None].contiguous()
        if self.augment and torch.rand(()) < 0.5:
            image_tensor = torch.flip(image_tensor, dims=(2,))
            target_tensor = torch.flip(target_tensor, dims=(2,))
            base_tensor = torch.flip(base_tensor, dims=(2,))

        return (
            image_tensor,
            base_tensor,
            target_tensor,
            row["id"],
            metric_group(row),
        )


class CacheDataset(Dataset):
    def __init__(
        self,
        rows: list[dict[str, str]],
        data_root: Path,
    ) -> None:
        self.rows = rows
        self.data_root = data_root

    def __len__(self) -> int:
        return len(self.rows)

    def __getitem__(
        self,
        index: int,
    ) -> tuple[torch.Tensor, str, str]:
        row = self.rows[index]
        image_path = resolve_path(self.data_root, row["image"])
        image = Image.open(image_path).convert("RGB")
        rgb01 = np.asarray(image, dtype=np.float32) / 255.0
        normalized = (rgb01 - MEAN) / STD
        return (
            torch.from_numpy(normalized).permute(2, 0, 1).contiguous(),
            row["id"],
            row["base_mask"],
        )


def collect_tensors(value: object, output: list[torch.Tensor]) -> None:
    if value is None:
        return
    if torch.is_tensor(value):
        output.append(value)
    elif isinstance(value, dict):
        for child in value.values():
            collect_tensors(child, output)
    elif isinstance(value, (list, tuple)):
        for child in value:
            collect_tensors(child, output)


def raw_model_mask(
    model: torch.nn.Module,
    inputs: torch.Tensor,
) -> torch.Tensor:
    outputs = model(inputs)
    tensors: list[torch.Tensor] = []
    collect_tensors(outputs, tensors)
    candidates: list[torch.Tensor] = []
    for tensor in tensors:
        if (
            tensor.ndim == 4
            and tensor.shape[0] == inputs.shape[0]
            and tensor.shape[1] == 1
            and min(tensor.shape[-2:]) > 8
        ):
            candidates.append(tensor)
        elif (
            tensor.ndim == 3
            and tensor.shape[0] == inputs.shape[0]
            and min(tensor.shape[-2:]) > 8
        ):
            candidates.append(tensor)
    if not candidates:
        shapes = [tuple(tensor.shape) for tensor in tensors]
        raise RuntimeError(f"BiRefNet returned no mask tensor; shapes={shapes}")
    mask = candidates[-1]
    if mask.ndim == 3:
        mask = mask.unsqueeze(1)
    if mask.shape[-2:] != inputs.shape[-2:]:
        mask = F.interpolate(
            mask,
            size=inputs.shape[-2:],
            mode="bilinear",
            align_corners=False,
        )
    return mask.float().contiguous()


def to_probability(raw: torch.Tensor) -> torch.Tensor:
    minimum = float(raw.detach().amin().cpu())
    maximum = float(raw.detach().amax().cpu())
    if minimum >= 0.0 and maximum <= 1.0:
        return raw.clamp(0.0, 1.0)
    return torch.sigmoid(raw)


def ensure_base_masks(
    rows: list[dict[str, str]],
    data_root: Path,
    model_dir: Path,
    device: torch.device,
    cache_batch_size: int,
    workers: int,
) -> int:
    missing = [
        row
        for row in rows
        if not resolve_path(data_root, row["base_mask"]).exists()
    ]
    print(
        json.dumps(
            {
                "event": "base_cache_check",
                "total": len(rows),
                "missing": len(missing),
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    if not missing:
        return 0
    if device.type != "cuda":
        raise RuntimeError(
            "Missing BiRefNet base masks require a CUDA device for this cloud run."
        )

    model = AutoModelForImageSegmentation.from_pretrained(
        model_dir,
        trust_remote_code=True,
        local_files_only=True,
    )
    model.to(device).eval()
    loader = DataLoader(
        CacheDataset(missing, data_root),
        batch_size=cache_batch_size,
        shuffle=False,
        num_workers=max(0, min(workers, 2)),
        pin_memory=True,
    )
    completed = 0
    with torch.inference_mode():
        for normalized, ids, relative_paths in loader:
            normalized = normalized.to(device, non_blocking=True)
            with torch.cuda.amp.autocast(enabled=True):
                masks = to_probability(raw_model_mask(model, normalized))
            masks = masks.detach().cpu().clamp(0.0, 1.0)
            for batch_index, relative_path in enumerate(relative_paths):
                output_path = resolve_path(data_root, relative_path)
                output_path.parent.mkdir(parents=True, exist_ok=True)
                array = (
                    masks[batch_index, 0].numpy() * 255.0
                ).round().astype(np.uint8)
                Image.fromarray(array, mode="L").save(
                    output_path,
                    format="PNG",
                    optimize=True,
                )
                completed += 1
            if completed % 50 == 0 or completed == len(missing):
                print(
                    json.dumps(
                        {
                            "event": "base_cache_progress",
                            "completed": completed,
                            "total": len(missing),
                            "last_ids": list(ids)[-3:],
                        },
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
    del model
    torch.cuda.empty_cache()
    return completed


def dice_loss(logits: torch.Tensor, target: torch.Tensor) -> torch.Tensor:
    prediction = torch.sigmoid(logits)
    intersection = (prediction * target).sum((1, 2, 3))
    denominator = prediction.sum((1, 2, 3)) + target.sum((1, 2, 3))
    return (
        1.0 - (2.0 * intersection + 1e-6) / (denominator + 1e-6)
    ).mean()


def boundary(values: torch.Tensor) -> torch.Tensor:
    maximum = F.max_pool2d(values, 3, 1, 1)
    minimum = -F.max_pool2d(-values, 3, 1, 1)
    return maximum - minimum


def loss_fn(logits: torch.Tensor, target: torch.Tensor) -> torch.Tensor:
    prediction = torch.sigmoid(logits)
    return (
        F.binary_cross_entropy_with_logits(logits, target)
        + dice_loss(logits, target)
        + 0.5 * F.l1_loss(prediction, target)
        + 0.25 * F.l1_loss(boundary(prediction), boundary(target))
    )


def _empty_metric() -> dict[str, float]:
    return {"loss": 0.0, "mae": 0.0, "dice": 0.0, "count": 0.0}


@torch.no_grad()
def evaluate(
    model: nn.Module,
    loader: DataLoader,
    device: torch.device,
    use_amp: bool,
) -> dict[str, Any]:
    model.eval()
    aggregates: dict[str, dict[str, float]] = defaultdict(_empty_metric)
    for image, base, target, _ids, groups in loader:
        image = image.to(device, non_blocking=True)
        base = base.to(device, non_blocking=True)
        target = target.to(device, non_blocking=True)
        with torch.cuda.amp.autocast(enabled=use_amp):
            logits = model(image, base)
            batch_loss = loss_fn(logits, target)
        prediction = torch.sigmoid(logits.float())
        sample_mae = (prediction - target).abs().mean((1, 2, 3))
        intersection = (prediction * target).sum((1, 2, 3))
        denominator = prediction.sum((1, 2, 3)) + target.sum((1, 2, 3))
        sample_dice = (2.0 * intersection + 1e-6) / (denominator + 1e-6)
        batch_size = image.shape[0]

        overall = aggregates["overall"]
        overall["loss"] += float(batch_loss.item()) * batch_size
        overall["mae"] += float(sample_mae.sum().item())
        overall["dice"] += float(sample_dice.sum().item())
        overall["count"] += batch_size
        for item_index, group in enumerate(groups):
            aggregate = aggregates[str(group)]
            aggregate["mae"] += float(sample_mae[item_index].item())
            aggregate["dice"] += float(sample_dice[item_index].item())
            aggregate["count"] += 1.0

    result: dict[str, Any] = {"groups": {}}
    for name, aggregate in sorted(aggregates.items()):
        count = max(aggregate["count"], 1.0)
        metrics = {
            "count": int(aggregate["count"]),
            "mae": aggregate["mae"] / count,
            "dice": aggregate["dice"] / count,
        }
        if name == "overall":
            metrics["loss"] = aggregate["loss"] / count
            result["overall"] = metrics
        else:
            result["groups"][name] = metrics

    target_maes = [
        result["groups"][name]["mae"]
        for name in ("green_real", "white")
        if name in result["groups"] and result["groups"][name]["count"] > 0
    ]
    if not target_maes:
        target_maes = [result["overall"]["mae"]]
    result["macro_target_mae"] = float(sum(target_maes) / len(target_maes))
    return result


def image_to_pil(tensor: torch.Tensor) -> Image.Image:
    array = (
        tensor.detach().cpu().permute(1, 2, 0).numpy() * 255.0
    ).clip(0, 255).astype(np.uint8)
    return Image.fromarray(array, mode="RGB")


def mask_to_pil(tensor: torch.Tensor) -> Image.Image:
    if tensor.ndim == 3:
        tensor = tensor[0]
    array = (
        tensor.detach().cpu().numpy() * 255.0
    ).clip(0, 255).astype(np.uint8)
    return Image.fromarray(array, mode="L").convert("RGB")


@torch.no_grad()
def save_preview(
    model: nn.Module,
    items: list[tuple[torch.Tensor, torch.Tensor, torch.Tensor, str, str]],
    device: torch.device,
    output_path: Path,
    use_amp: bool,
) -> None:
    model.eval()
    tile = 256
    label_height = 24
    columns = ("input", "target", "birefnet", "refined")
    canvas = Image.new(
        "RGB",
        (tile * len(columns), (tile + label_height) * len(items)),
        "white",
    )
    draw = ImageDraw.Draw(canvas)
    for row_index, (image, base, target, sid, group) in enumerate(items):
        with torch.cuda.amp.autocast(enabled=use_amp):
            logits = model(
                image.unsqueeze(0).to(device),
                base.unsqueeze(0).to(device),
            )
        prediction = torch.sigmoid(logits.float())[0, 0].cpu()
        images = (
            image_to_pil(image),
            mask_to_pil(target),
            mask_to_pil(base),
            mask_to_pil(prediction),
        )
        y = row_index * (tile + label_height)
        for column_index, preview in enumerate(images):
            x = column_index * tile
            label = f"{sid} [{group}]" if column_index == 0 else columns[column_index]
            draw.text((x + 5, y + 4), label, fill=(0, 0, 0))
            canvas.paste(
                preview.resize((tile, tile), Image.Resampling.BILINEAR),
                (x, y + label_height),
            )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(output_path, format="JPEG", quality=92)


def preview_items(
    dataset: CutoutDataset,
) -> list[tuple[torch.Tensor, torch.Tensor, torch.Tensor, str, str]]:
    selected: dict[str, tuple[torch.Tensor, torch.Tensor, torch.Tensor, str, str]] = {}
    for index in range(len(dataset)):
        item = dataset[index]
        group = item[-1]
        if group not in selected:
            selected[group] = item
        if len(selected) >= 4:
            break
    return list(selected.values())


def load_model_state(
    model: nn.Module,
    checkpoint_path: Path,
) -> dict[str, Any]:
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
    missing, unexpected = model.load_state_dict(state, strict=False)
    if missing or unexpected:
        raise RuntimeError(
            f"checkpoint mismatch: missing={missing}, unexpected={unexpected}"
        )
    return checkpoint if isinstance(checkpoint, dict) else {"model": checkpoint}


def save_checkpoint(
    path: Path,
    *,
    epoch: int,
    model: nn.Module,
    optimizer: torch.optim.Optimizer,
    scheduler: torch.optim.lr_scheduler.LRScheduler,
    scaler: torch.cuda.amp.GradScaler,
    best_metric: float,
    args: argparse.Namespace,
    metrics: dict[str, Any],
    manifest_sha256: str,
    partial_epoch: bool = False,
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    torch.save(
        {
            "epoch": epoch,
            "partial_epoch": partial_epoch,
            "model": model.state_dict(),
            "optimizer": optimizer.state_dict(),
            "scheduler": scheduler.state_dict(),
            "scaler": scaler.state_dict(),
            "best_metric": best_metric,
            "args": vars(args),
            "metrics": metrics,
            "manifest_sha256": manifest_sha256,
        },
        temporary,
    )
    temporary.replace(path)


def append_metrics(
    output_dir: Path,
    payload: dict[str, Any],
) -> None:
    jsonl_path = output_dir / "metrics.jsonl"
    with jsonl_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, ensure_ascii=False) + "\n")

    csv_path = output_dir / "metrics.csv"
    groups = payload["validation"]["groups"]
    flat = {
        "epoch": payload["epoch"],
        "train_loss": payload["train_loss"],
        "val_loss": payload["validation"]["overall"]["loss"],
        "val_mae": payload["validation"]["overall"]["mae"],
        "val_dice": payload["validation"]["overall"]["dice"],
        "macro_target_mae": payload["validation"]["macro_target_mae"],
        "green_real_mae": groups.get("green_real", {}).get("mae", ""),
        "green_real_dice": groups.get("green_real", {}).get("dice", ""),
        "green_synthetic_mae": groups.get("green_synthetic", {}).get("mae", ""),
        "green_synthetic_dice": groups.get("green_synthetic", {}).get("dice", ""),
        "white_mae": groups.get("white", {}).get("mae", ""),
        "white_dice": groups.get("white", {}).get("dice", ""),
        "neutral_mae": groups.get("neutral", {}).get("mae", ""),
        "neutral_dice": groups.get("neutral", {}).get("dice", ""),
        "lr": payload["lr"],
        "seconds": payload["seconds"],
    }
    write_header = not csv_path.exists()
    with csv_path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(flat))
        if write_header:
            writer.writeheader()
        writer.writerow(flat)


def make_train_loader(
    dataset: CutoutDataset,
    batch_size: int,
    workers: int,
    seed: int,
) -> DataLoader:
    class_counts = Counter(metric_group(row) for row in dataset.rows)
    sampler_weights = []
    for row in dataset.rows:
        group = metric_group(row)
        configured_weight = float(row.get("weight") or 1.0)
        sampler_weights.append(
            configured_weight / max(math.sqrt(class_counts[group]), 1.0)
        )
    generator = torch.Generator().manual_seed(seed)
    sampler = WeightedRandomSampler(
        weights=torch.as_tensor(sampler_weights, dtype=torch.double),
        num_samples=len(dataset),
        replacement=True,
        generator=generator,
    )
    return DataLoader(
        dataset,
        batch_size=batch_size,
        sampler=sampler,
        num_workers=workers,
        pin_memory=True,
        persistent_workers=workers > 0,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Continue training Cutout 1.1 on green and white screen data."
    )
    parser.add_argument("--data-root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--init-checkpoint", type=Path)
    parser.add_argument(
        "--resume",
        default="auto",
        help="'auto', 'none', or a checkpoint path.",
    )
    parser.add_argument("--epochs", type=int, default=24)
    parser.add_argument("--batch-size", type=int, default=4)
    parser.add_argument("--grad-accum", type=int, default=2)
    parser.add_argument("--cache-batch-size", type=int, default=1)
    parser.add_argument("--num-workers", type=int, default=4)
    parser.add_argument("--lr-min", type=float, default=1e-5)
    parser.add_argument("--lr-max", type=float, default=1.5e-4)
    parser.add_argument("--weight-decay", type=float, default=1e-4)
    parser.add_argument("--preview-every", type=int, default=2)
    parser.add_argument("--max-hours", type=float, default=8.0)
    parser.add_argument("--seed", type=int, default=20260811)
    parser.add_argument("--no-amp", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    signal.signal(signal.SIGINT, request_stop)
    signal.signal(signal.SIGTERM, request_stop)
    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    torch.backends.cudnn.benchmark = True

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is required for the Alibaba DSW training run.")
    device = torch.device("cuda")
    use_amp = not args.no_amp
    started = time.monotonic()
    deadline = started + args.max_hours * 3600.0
    data_root = args.data_root.resolve()
    manifest_path = args.manifest.resolve()
    output_dir = args.output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest_digest = sha256(manifest_path)
    rows = read_manifest(manifest_path)
    train_rows = [row for row in rows if row.get("split") == "train"]
    val_rows = [row for row in rows if row.get("split") == "val"]
    if not train_rows or not val_rows:
        raise RuntimeError(
            f"fixed split is incomplete: train={len(train_rows)}, val={len(val_rows)}"
        )

    print(
        json.dumps(
            {
                "event": "run_start",
                "device": str(device),
                "gpu": torch.cuda.get_device_name(0),
                "cuda": torch.version.cuda,
                "torch": torch.__version__,
                "train": len(train_rows),
                "val": len(val_rows),
                "train_groups": dict(Counter(metric_group(row) for row in train_rows)),
                "val_groups": dict(Counter(metric_group(row) for row in val_rows)),
                "manifest_sha256": manifest_digest,
                "max_hours": args.max_hours,
            },
            ensure_ascii=False,
        ),
        flush=True,
    )

    ensure_base_masks(
        rows,
        data_root,
        args.model_dir.resolve(),
        device,
        args.cache_batch_size,
        args.num_workers,
    )
    if time.monotonic() >= deadline:
        raise RuntimeError("Time budget was exhausted while generating BiRefNet caches.")

    train_dataset = CutoutDataset(train_rows, data_root, augment=True)
    val_dataset = CutoutDataset(val_rows, data_root, augment=False)
    train_loader = make_train_loader(
        train_dataset,
        args.batch_size,
        args.num_workers,
        args.seed,
    )
    val_loader = DataLoader(
        val_dataset,
        batch_size=args.batch_size,
        shuffle=False,
        num_workers=args.num_workers,
        pin_memory=True,
        persistent_workers=args.num_workers > 0,
    )

    model = Refiner().to(device)
    optimizer = torch.optim.AdamW(
        model.parameters(),
        lr=args.lr_min,
        weight_decay=args.weight_decay,
    )
    optimizer_steps_per_epoch = max(
        1,
        math.ceil(len(train_loader) / max(args.grad_accum, 1)),
    )
    scheduler = torch.optim.lr_scheduler.OneCycleLR(
        optimizer,
        max_lr=args.lr_max,
        total_steps=max(1, optimizer_steps_per_epoch * args.epochs),
        pct_start=0.20,
        final_div_factor=25.0,
    )
    scaler = torch.cuda.amp.GradScaler(enabled=use_amp)
    start_epoch = 1
    best_metric = float("inf")

    latest_path = output_dir / "latest.pt"
    resume_path: Path | None = None
    if args.resume == "auto" and latest_path.exists():
        resume_path = latest_path
    elif args.resume not in {"auto", "none", ""}:
        resume_path = Path(args.resume).resolve()

    if resume_path is not None:
        checkpoint = load_model_state(model, resume_path)
        if checkpoint.get("manifest_sha256") not in {None, manifest_digest}:
            raise RuntimeError(
                "Resume checkpoint manifest hash differs from the current manifest."
            )
        optimizer.load_state_dict(checkpoint["optimizer"])
        scheduler.load_state_dict(checkpoint["scheduler"])
        if checkpoint.get("scaler"):
            scaler.load_state_dict(checkpoint["scaler"])
        start_epoch = int(checkpoint.get("epoch", 0)) + 1
        best_metric = float(checkpoint.get("best_metric", best_metric))
        print(
            json.dumps(
                {
                    "event": "resume_loaded",
                    "checkpoint": str(resume_path),
                    "start_epoch": start_epoch,
                    "best_metric": best_metric,
                },
                ensure_ascii=False,
            ),
            flush=True,
        )
    elif args.init_checkpoint:
        checkpoint = load_model_state(model, args.init_checkpoint.resolve())
        print(
            json.dumps(
                {
                    "event": "init_checkpoint_loaded",
                    "checkpoint": str(args.init_checkpoint.resolve()),
                    "source_epoch": checkpoint.get("epoch"),
                    "source_metrics": checkpoint.get("metrics"),
                },
                ensure_ascii=False,
            ),
            flush=True,
        )

    previews = preview_items(val_dataset)
    baseline = evaluate(model, val_loader, device, use_amp)
    print(
        json.dumps(
            {"event": "baseline_validation", "validation": baseline},
            ensure_ascii=False,
        ),
        flush=True,
    )
    save_preview(
        model,
        previews,
        device,
        output_dir / "previews" / "baseline.jpg",
        use_amp,
    )
    if not (output_dir / "best.pt").exists():
        best_metric = min(best_metric, float(baseline["macro_target_mae"]))
        save_checkpoint(
            output_dir / "best.pt",
            epoch=start_epoch - 1,
            model=model,
            optimizer=optimizer,
            scheduler=scheduler,
            scaler=scaler,
            best_metric=best_metric,
            args=args,
            metrics=baseline,
            manifest_sha256=manifest_digest,
        )

    last_validation = baseline
    for epoch in range(start_epoch, args.epochs + 1):
        if STOP_REQUESTED or time.monotonic() >= deadline:
            break
        epoch_started = time.monotonic()
        model.train()
        optimizer.zero_grad(set_to_none=True)
        total_loss = 0.0
        seen = 0
        partial_epoch = False
        for step, (image, base, target, _ids, _groups) in enumerate(
            train_loader,
            start=1,
        ):
            if STOP_REQUESTED or time.monotonic() >= deadline:
                partial_epoch = True
                break
            image = image.to(device, non_blocking=True)
            base = base.to(device, non_blocking=True)
            target = target.to(device, non_blocking=True)
            with torch.cuda.amp.autocast(enabled=use_amp):
                logits = model(image, base)
                loss = loss_fn(logits, target) / max(args.grad_accum, 1)
            scaler.scale(loss).backward()
            if step % args.grad_accum == 0 or step == len(train_loader):
                scaler.unscale_(optimizer)
                torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
                scaler.step(optimizer)
                scaler.update()
                optimizer.zero_grad(set_to_none=True)
                scheduler.step()

            batch_size = image.shape[0]
            total_loss += float(loss.item()) * max(args.grad_accum, 1) * batch_size
            seen += batch_size

        if partial_epoch:
            save_checkpoint(
                output_dir / "interrupted.pt",
                epoch=epoch - 1,
                model=model,
                optimizer=optimizer,
                scheduler=scheduler,
                scaler=scaler,
                best_metric=best_metric,
                args=args,
                metrics=last_validation,
                manifest_sha256=manifest_digest,
                partial_epoch=True,
            )
            print(
                json.dumps(
                    {
                        "event": "partial_epoch_saved",
                        "epoch": epoch,
                        "seen": seen,
                        "reason": "signal" if STOP_REQUESTED else "max_hours",
                    },
                    ensure_ascii=False,
                ),
                flush=True,
            )
            break

        validation = evaluate(model, val_loader, device, use_amp)
        last_validation = validation
        train_loss = total_loss / max(seen, 1)
        seconds = time.monotonic() - epoch_started
        current_lr = optimizer.param_groups[0]["lr"]
        payload = {
            "epoch": epoch,
            "train_loss": train_loss,
            "validation": validation,
            "lr": current_lr,
            "seconds": round(seconds, 2),
            "elapsed_hours": round((time.monotonic() - started) / 3600.0, 4),
        }
        append_metrics(output_dir, payload)
        print(json.dumps(payload, ensure_ascii=False), flush=True)

        selection_metric = float(validation["macro_target_mae"])
        if selection_metric < best_metric:
            best_metric = selection_metric
            save_checkpoint(
                output_dir / "best.pt",
                epoch=epoch,
                model=model,
                optimizer=optimizer,
                scheduler=scheduler,
                scaler=scaler,
                best_metric=best_metric,
                args=args,
                metrics=validation,
                manifest_sha256=manifest_digest,
            )
        save_checkpoint(
            latest_path,
            epoch=epoch,
            model=model,
            optimizer=optimizer,
            scheduler=scheduler,
            scaler=scaler,
            best_metric=best_metric,
            args=args,
            metrics=validation,
            manifest_sha256=manifest_digest,
        )
        if (
            epoch == start_epoch
            or epoch % args.preview_every == 0
            or epoch == args.epochs
        ):
            save_preview(
                model,
                previews,
                device,
                output_dir / "previews" / f"epoch_{epoch:03d}.jpg",
                use_amp,
            )

    complete = {
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "best_checkpoint": str((output_dir / "best.pt").resolve()),
        "latest_checkpoint": str(latest_path.resolve()),
        "best_macro_target_mae": best_metric,
        "last_validation": last_validation,
        "elapsed_hours": round((time.monotonic() - started) / 3600.0, 4),
        "stop_requested": STOP_REQUESTED,
        "time_budget_reached": time.monotonic() >= deadline,
        "action_required": "Stop the DSW instance after downloading checkpoints.",
    }
    (output_dir / "TRAINING_COMPLETE.json").write_text(
        json.dumps(complete, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({"event": "run_complete", **complete}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
