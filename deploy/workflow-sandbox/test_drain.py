"""Exercise the exact fallback executed inside the API container on Linux."""

import os
import runpy
import socket
import sys
import threading
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

HERE = Path(__file__).resolve().parent
lab = ModuleType("lab")
vars(lab).update(runpy.run_path(str(HERE / "launch.py")))
with patch.dict(sys.modules, {"lab": lab}):
    cutover = runpy.run_path(str(HERE / "cutover.py"))
probe = {}
exec(cutover["VOICE_CHECK"], probe)


@unittest.skipUnless(sys.platform == "linux", "requires Linux TCP state")
class DrainTests(unittest.TestCase):
    def setUp(self):
        listener = socket.socket()
        self.addCleanup(listener.close)
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        self.ports = {listener.getsockname()[1]}
        self.client = socket.create_connection(listener.getsockname())
        self.addCleanup(self.client.close)
        self.server, _ = listener.accept()
        self.addCleanup(self.server.close)

    def test_persistent_connection_blocks(self):
        with self.assertRaisesRegex(SystemExit, "ESTABLISHED=1"):
            probe["wait_for_drain"](self.ports, timeout=0.3)

    def test_peer_half_close_still_blocks(self):
        self.client.shutdown(socket.SHUT_WR)
        self.assertEqual(self.server.recv(1), b"")
        with self.assertRaisesRegex(SystemExit, "CLOSE_WAIT=1"):
            probe["wait_for_drain"](self.ports, timeout=0.3)

    def test_local_half_close_still_owns_socket(self):
        self.server.shutdown(socket.SHUT_WR)
        self.assertEqual(self.client.recv(1), b"")
        with self.assertRaisesRegex(SystemExit, "FIN_WAIT"):
            probe["wait_for_drain"](self.ports, timeout=0.3)

    def test_short_request_drains(self):
        timer = threading.Timer(0.35, self.server.close)
        timer.start()
        self.addCleanup(timer.join)
        probe["wait_for_drain"](self.ports, timeout=3)
        self.assertEqual(self.client.recv(1), b"")

    def test_unknown_listener_blocks(self):
        with self.assertRaisesRegex(SystemExit, "Cannot verify"):
            probe["socket_counts"]({0})


class MaintenanceTests(unittest.TestCase):
    def test_redis_reservations(self):
        client = Mock()
        client.scan_iter.side_effect = [iter(["workflow_slot_mapping:1"])]
        with self.assertRaisesRegex(SystemExit, "workflow call reservation"):
            probe["check_global_slots"](client)
        client.scan_iter.side_effect = [iter([]), iter(["concurrent_calls:2"])]
        client.zcard.return_value = 1
        with self.assertRaisesRegex(SystemExit, "concurrent call reservation"):
            probe["check_global_slots"](client)
        client.scan_iter.side_effect = [iter([]), iter([])]
        probe["check_global_slots"](client)

    def test_configured_worker_activity_still_blocks(self):
        with (
            patch.dict(
                os.environ, {"DOGRAH_DEVOPS_SECRET": "test", "FASTAPI_WORKERS": "1"}
            ),
            patch("http.client.HTTPConnection") as http,
        ):
            res = http.return_value.getresponse.return_value
            res.status = 200
            res.read.return_value = b'{"active_calls":1}'
            with self.assertRaisesRegex(SystemExit, "busy"):
                probe["check_workers"](True)

    def test_only_explicitly_unconfigured_counter_accepts_attestation(self):
        with (
            patch.dict(
                os.environ, {"DOGRAH_DEVOPS_SECRET": "", "FASTAPI_WORKERS": "1"}
            ),
            patch("http.client.HTTPConnection") as http,
            patch.dict(probe, {"socket_counts": lambda p: {"ESTABLISHED": 11}}),
        ):
            res = http.return_value.getresponse.return_value
            res.read.return_value = b'{"detail":"unavailable"}'
            for res.status in (403, 404, 503):
                with self.assertRaisesRegex(SystemExit, "Unknown call-counter"):
                    probe["check_workers"](True)
            res.read.return_value = b'{"detail":"Devops secret is not configured"}'
            probe["check_workers"](True)
            with patch.dict(probe, {"socket_counts": lambda p: {"SYN_RECV": 1}}):
                with self.assertRaisesRegex(SystemExit, "connection state"):
                    probe["check_workers"](True)

    def test_no_implicit_confirmation(self):
        with patch("sys.stdin.isatty", return_value=False):
            with self.assertRaisesRegex(SystemExit, "interactive"):
                cutover["confirm_window"]("activate")
        with (
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", return_value=""),
        ):
            with self.assertRaisesRegex(SystemExit, "No changes"):
                cutover["confirm_window"]("activate")


if __name__ == "__main__":
    unittest.main()
