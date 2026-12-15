from __future__ import annotations

import sys
import unittest
from pathlib import Path

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "adaptive_background"))

from build_teacher_requests import infer_pose  # noqa: E402


class BackgroundRequestTests(unittest.TestCase):
    def test_tall_subject_is_standing(self) -> None:
        image = Image.new("RGBA", (100, 160), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rectangle((36, 8, 64, 154), fill=(120, 120, 120, 255))
        pose, geometry = infer_pose(image)
        self.assertEqual(pose, "standing")
        self.assertGreater(geometry["bbox_height_ratio"], 0.8)

    def test_wide_lower_subject_is_sitting(self) -> None:
        image = Image.new("RGBA", (160, 160), (0, 0, 0, 0))
        draw = ImageDraw.Draw(image)
        draw.rectangle((30, 34, 130, 150), fill=(120, 120, 120, 255))
        pose, geometry = infer_pose(image)
        self.assertEqual(pose, "sitting")
        self.assertGreater(geometry["bbox_width_ratio"], 0.58)


if __name__ == "__main__":
    unittest.main()
