"""Regression tests for production UI pinning; no Docker daemon required."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(
    0, str(Path(__file__).resolve().parents[2] / "deploy/hopwhistle/cutover")
)
from pin_ui_image import pin, replace_ui_image

OLD = "dograh-ui:voicestudio"
NEW = "dograh-ui:netenroll-" + "a" * 40
OVERRIDE = """services:
  api:
    image: hopwhistle/dograh-api:abc
    environment:
      SECRET: not-printed
  ui:
    image: dograh-ui:voicestudio
    restart: unless-stopped
  postgres:
    image: postgres:17
"""


class PinUiTests(unittest.TestCase):
    def test_only_ui_image_changes(self):
        self.assertEqual(
            replace_ui_image(OVERRIDE, OLD, NEW), OVERRIDE.replace(OLD, NEW)
        )

    def test_wrong_old_image_rejected(self):
        with self.assertRaises(ValueError):
            replace_ui_image(OVERRIDE, "wrong", NEW)

    def test_missing_ui_rejected(self):
        with self.assertRaises(ValueError):
            replace_ui_image("services:\n  api:\n    image: api\n", OLD, NEW)

    def test_configuration_drift_restores_original(self):
        before = {"services": {"ui": {"image": OLD}, "api": {"image": "api"}}}
        after = {"services": {"ui": {"image": NEW}, "api": {"image": "changed"}}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "docker-compose.override.yaml"
            path.write_text(OVERRIDE)
            with patch("pin_ui_image.config", side_effect=[before, after]):
                with self.assertRaises(ValueError):
                    pin(Path(directory), OLD, NEW)
            self.assertEqual(path.read_text(), OVERRIDE)

    def test_verified_pin_persists(self):
        before = {"services": {"ui": {"image": OLD}, "api": {"image": "api"}}}
        after = {"services": {"ui": {"image": NEW}, "api": {"image": "api"}}}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "docker-compose.override.yaml"
            path.write_text(OVERRIDE)
            with patch("pin_ui_image.config", side_effect=[before, after]):
                pin(Path(directory), OLD, NEW)
            self.assertEqual(path.read_text(), OVERRIDE.replace(OLD, NEW))


if __name__ == "__main__":
    unittest.main()
