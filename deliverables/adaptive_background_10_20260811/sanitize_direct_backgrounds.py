from __future__ import annotations

import argparse
import json
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image
from transformers import AutoModelForImageSegmentation


MEAN = np.array([0.485, 0.456, 0.406], dtype=np.float32)
STD = np.array([0.229, 0.224, 0.225], dtype=np.float32)


def collect_tensors(value: object, output: list[torch.Tensor]) -> None:
    if torch.is_tensor(value):
        output.append(value)
    elif isinstance(value, dict):
        for child in value.values():
            collect_tensors(child, output)
    elif isinstance(value, (list, tuple)):
        for child in value:
            collect_tensors(child, output)


def model_mask(model: torch.nn.Module, tensor: torch.Tensor) -> torch.Tensor:
    tensors: list[torch.Tensor] = []
    collect_tensors(model(tensor), tensors)
    candidates = [
        value
        for value in tensors
        if value.ndim in {3, 4} and min(value.shape[-2:]) > 8
    ]
    if not candidates:
        raise RuntimeError("BiRefNet returned no usable mask tensor.")
    mask = candidates[-1]
    if mask.ndim == 3:
        mask = mask.unsqueeze(1)
    if mask.shape[-2:] != tensor.shape[-2:]:
        mask = torch.nn.functional.interpolate(
            mask,
            size=tensor.shape[-2:],
            mode="bilinear",
            align_corners=False,
        )
    minimum = float(mask.amin().cpu())
    maximum = float(mask.amax().cpu())
    if minimum < 0.0 or maximum > 1.0:
        mask = torch.sigmoid(mask)
    return mask.clamp(0.0, 1.0)


def inference_tensor(image: Image.Image, width: int, height: int) -> torch.Tensor:
    resized = image.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
    rgb = np.asarray(resized, dtype=np.float32) / 255.0
    normalized = (rgb - MEAN) / STD
    return torch.from_numpy(normalized).permute(2, 0, 1).unsqueeze(0).contiguous()


def clean_background(
    model: torch.nn.Module,
    background_path: Path,
    subject_path: Path,
    output_path: Path,
    evidence_dir: Path,
    inference_size: tuple[int, int],
) -> dict[str, object]:
    background_pil = Image.open(background_path).convert("RGB")
    subject = Image.open(subject_path).convert("RGBA")
    if background_pil.size != subject.size:
        raise ValueError(f"Size mismatch for {background_path.name}")

    tensor = inference_tensor(background_pil, *inference_size)
    with torch.inference_mode():
        prediction = model_mask(model, tensor)[0, 0].cpu().numpy()
    prediction = cv2.resize(
        prediction,
        background_pil.size,
        interpolation=cv2.INTER_LINEAR,
    )

    original_alpha = np.asarray(subject.getchannel("A"), dtype=np.uint8)
    original = original_alpha > 4
    original_near = cv2.dilate(
        original.astype(np.uint8),
        np.ones((9, 9), np.uint8),
        iterations=1,
    ).astype(bool)
    original_roi = cv2.dilate(
        original.astype(np.uint8),
        np.ones((129, 129), np.uint8),
        iterations=1,
    ).astype(bool)
    generated = prediction >= 0.38
    removal = generated & original_roi & ~original_near
    removal = cv2.morphologyEx(
        removal.astype(np.uint8),
        cv2.MORPH_OPEN,
        np.ones((3, 3), np.uint8),
    )
    removal = cv2.dilate(
        removal,
        np.ones((7, 7), np.uint8),
        iterations=1,
    )

    background_bgr = cv2.cvtColor(
        np.asarray(background_pil),
        cv2.COLOR_RGB2BGR,
    )
    cleaned_bgr = cv2.inpaint(
        background_bgr,
        removal.astype(np.uint8) * 255,
        5.0,
        cv2.INPAINT_TELEA,
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(
        cv2.cvtColor(cleaned_bgr, cv2.COLOR_BGR2RGB)
    ).save(output_path)

    evidence_dir.mkdir(parents=True, exist_ok=True)
    Image.fromarray(
        np.clip(prediction * 255.0, 0, 255).astype(np.uint8),
        mode="L",
    ).save(evidence_dir / f"{background_path.stem}_generated_mask.png")
    Image.fromarray(
        removal.astype(np.uint8) * 255,
        mode="L",
    ).save(evidence_dir / f"{background_path.stem}_removal_mask.png")

    return {
        "name": background_path.name,
        "generated_mask_pixels": int(generated.sum()),
        "removal_pixels": int(removal.sum()),
        "removal_fraction": round(float(removal.mean()), 6),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--backgrounds-dir", type=Path, required=True)
    parser.add_argument("--subjects-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    parser.add_argument("--inference-width", type=int, default=512)
    parser.add_argument("--inference-height", type=int, default=768)
    args = parser.parse_args()

    torch.set_num_threads(max(1, min(8, torch.get_num_threads())))
    model = AutoModelForImageSegmentation.from_pretrained(
        args.model_dir.resolve(),
        trust_remote_code=True,
        local_files_only=True,
    ).cpu().eval()

    records: list[dict[str, object]] = []
    args.output_dir.mkdir(parents=True, exist_ok=True)
    for background_path in sorted(args.backgrounds_dir.glob("*.png")):
        output_path = args.output_dir / background_path.name
        subject_path = args.subjects_dir / background_path.name
        if "_direct" not in background_path.stem:
            Image.open(background_path).convert("RGB").save(output_path)
            continue
        record = clean_background(
            model,
            background_path,
            subject_path,
            output_path,
            args.evidence_dir,
            (args.inference_width, args.inference_height),
        )
        records.append(record)
        print(json.dumps(record), flush=True)

    summary = {
        "model_dir": str(args.model_dir.resolve()),
        "direct_count": len(records),
        "records": records,
    }
    (args.output_dir / "sanitization_summary.json").write_text(
        json.dumps(summary, indent=2),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
