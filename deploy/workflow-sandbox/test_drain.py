"""Exercise the exact fallback executed inside the API container on Linux."""

import runpy
import socket
import sys
import threading
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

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


if __name__ == "__main__":
    unittest.main()
