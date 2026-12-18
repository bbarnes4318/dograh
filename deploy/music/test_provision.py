import importlib.util
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import subprocess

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


class InventoryTest(unittest.TestCase):
    def params(self, inventory, mode="plan"):
        return ["provision.py", "--postgres-container", "dograh-fixture",
                "--db-user", "fixture", "--db-name", "fixture", mode,
                "--source-provider", "approved-source", "--ari-id", "17",
                "--ari-sha", "a"*64, "--model-sha", "b"*64,
                "--did", "+12025550101", "--sipsmart-inventory", str(inventory),
                "--hopp-postgres-container", "hopp-fixture", "--hopp-db-user", "fixture",
                "--hopp-db-name", "fixture", "--approve-shared-config-and-number"]

    def test_inventory_blocks_unreserved_did_without_db(self):
        with tempfile.TemporaryDirectory() as directory:
            inventory=Path(directory)/"reserved"
            inventory.write_text("+12025550102\n")
            with patch("sys.argv",self.params(inventory)), patch.object(provision.subprocess,"run") as run:
                with self.assertRaises(SystemExit): provision.main()
                run.assert_not_called()

    def test_hopp_collision_aborts_before_dograh(self):
        with tempfile.TemporaryDirectory() as directory:
            inventory=Path(directory)/"reserved"
            inventory.write_text("+12025550101\n")
            with patch("sys.argv",self.params(inventory)), patch.object(provision.subprocess,"run",side_effect=subprocess.CalledProcessError(1,["psql"])) as run:
                with self.assertRaises(subprocess.CalledProcessError): provision.main()
                run.assert_called_once()
                self.assertIn("hopp-fixture",run.call_args.args[0])
                self.assertIn("BEGIN READ ONLY",run.call_args.kwargs["input"])
                for table in ("phone_numbers", "did_routes", "carriers"):
                    self.assertIn("FROM "+table,run.call_args.kwargs["input"])

    def test_plan_checks_hopp_then_dograh_without_apply(self):
        with tempfile.TemporaryDirectory() as directory:
            inventory=Path(directory)/"reserved"
            inventory.write_text("+12025550101\n")
            with patch("sys.argv",self.params(inventory)), patch.object(provision.subprocess,"run") as run:
                provision.main()
                self.assertEqual(run.call_count,2)
                self.assertIn("hopp-fixture",run.call_args_list[0].args[0])
                self.assertIn("dograh-fixture",run.call_args_list[1].args[0])
                self.assertIn("apply=false",run.call_args_list[1].args[0])
                self.assertIn("= 'sipsmart'",run.call_args_list[1].kwargs["input"])

if __name__ == "__main__":
    unittest.main()

