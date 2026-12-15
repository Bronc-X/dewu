from __future__ import annotations

import argparse
import json
from pathlib import Path

import torch

from train_refiner import Refiner, load_model_state, loss_fn


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Strictly load a Cutout 1.1 checkpoint and run a CUDA smoke test."
    )
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--size", type=int, default=128)
    parser.add_argument("--backward", action="store_true")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is unavailable.")
    device = torch.device("cuda")
    model = Refiner().to(device)
    checkpoint = load_model_state(model, args.checkpoint.resolve())
    model.train(args.backward)

    image = torch.rand(1, 3, args.size, args.size, device=device)
    base = torch.rand(1, 1, args.size, args.size, device=device)
    target = torch.rand(1, 1, args.size, args.size, device=device)
    logits = model(image, base)
    loss = loss_fn(logits, target)
    if args.backward:
        loss.backward()
        gradient_tensors = sum(
            1
            for parameter in model.parameters()
            if parameter.grad is not None
        )
    else:
        gradient_tensors = 0

    print(
        json.dumps(
            {
                "ok": True,
                "checkpoint": str(args.checkpoint.resolve()),
                "checkpoint_epoch": checkpoint.get("epoch"),
                "checkpoint_metrics": checkpoint.get("metrics"),
                "gpu": torch.cuda.get_device_name(0),
                "torch": torch.__version__,
                "cuda": torch.version.cuda,
                "output_shape": list(logits.shape),
                "loss": float(loss.item()),
                "backward": args.backward,
                "gradient_tensors": gradient_tensors,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
