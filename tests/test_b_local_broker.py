"""Isolated test of the broker helper: setup in a temporary folder, no broker is started."""

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("b_local_broker", ROOT / "scripts" / "b_local_broker.py")
helper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(helper)


@unittest.skipUnless((Path(r"C:\Program Files\mosquitto\mosquitto_passwd.exe")).is_file(), "Mosquitto not installed")
class SetupTest(unittest.TestCase):
    def test_setup_is_loopback_hashed_ignored_and_not_repeatable(self):
        with tempfile.TemporaryDirectory() as d:
            local = Path(d) / ".local"
            helper.setup(local, 18999)
            conf = (local / "broker-b.conf").read_text(encoding="utf-8")
            self.assertIn("listener 18999 127.0.0.1", conf)
            self.assertIn("allow_anonymous false", conf)
            self.assertEqual((local / ".gitignore").read_text(), "*\n")
            hashed = (local / "passwords").read_text(encoding="utf-8")
            plain = (local / "b-local.env").read_text(encoding="utf-8")
            for line in plain.splitlines():
                self.assertNotIn(line.split("=", 1)[1], hashed)  # only hashes in the password file
            self.assertEqual(sorted(l.split("=")[0] for l in plain.splitlines()), ["LOCAL_MQTT_AGENT_B", "LOCAL_MQTT_REQUESTER_B"])
            with self.assertRaises(SystemExit):
                helper.setup(local, 18999)


if __name__ == "__main__":
    unittest.main()
