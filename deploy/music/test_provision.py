import importlib.util
import os
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("provision", Path(__file__).with_name("provision.py"))
provision = importlib.util.module_from_spec(spec)
spec.loader.exec_module(provision)


class CredentialsTest(unittest.TestCase):
    def test_new_key_is_private_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "music.key"
            first = provision.key_file(path)
            self.assertRegex(first, r"^dgr_[A-Za-z0-9_-]{43}$")
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(first, provision.key_file(path))

    def test_wrong_permissions_and_symlink_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "music.key"
            provision.key_file(path)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                provision.key_file(path)
            target = Path(directory) / "link"
            target.symlink_to(path)
            with self.assertRaises(OSError):
                provision.key_file(target)


if __name__ == "__main__":
    unittest.main()
