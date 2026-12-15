from __future__ import annotations

import sys
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from prepare_dataset import (  # noqa: E402
    _assign_stratified_splits,
    _green_background,
    _screen_metrics,
)


class PrepareDatasetTests(unittest.TestCase):
    def test_screen_type_detection(self) -> None:
        green = Image.new("RGB", (96, 128), (42, 185, 52))
        white = Image.new("RGB", (96, 128), (236, 239, 242))
        neutral = Image.new("RGB", (96, 128), (80, 75, 70))

        self.assertEqual(_screen_metrics(green)["screen_type"], "green")
        self.assertEqual(_screen_metrics(white)["screen_type"], "white")
        self.assertEqual(_screen_metrics(neutral)["screen_type"], "neutral")

    def test_stratified_split_is_deterministic(self) -> None:
        base_rows = [
            {
                "id": f"CUTOUT_{index:06d}",
                "status": "train",
                "screen_type": "white" if index < 10 else "green",
                "split": "",
            }
            for index in range(20)
        ]
        first = [dict(row) for row in base_rows]
        second = [dict(row) for row in base_rows]
        _assign_stratified_splits(first, val_ratio=0.2, seed=42)
        _assign_stratified_splits(second, val_ratio=0.2, seed=42)

        self.assertEqual(
            [(row["id"], row["split"]) for row in first],
            [(row["id"], row["split"]) for row in second],
        )
        for screen_type in ("green", "white"):
            splits = {
                row["split"]
                for row in first
                if row["screen_type"] == screen_type
            }
            self.assertEqual(splits, {"train", "val"})

    def test_synthetic_background_is_green_dominant(self) -> None:
        background = _green_background(
            64,
            np.random.default_rng(123),
        )
        means = background.mean(axis=(0, 1))
        self.assertEqual(background.shape, (64, 64, 3))
        self.assertGreater(means[1], means[0] * 1.5)
        self.assertGreater(means[1], means[2] * 1.5)


if __name__ == "__main__":
    unittest.main()
