"""ISOLATED tests of config loading and wiring helpers (no connections)."""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

try:
    import yaml  # noqa: F401
except ImportError:
    yaml = None

from sdio_federated_iot.domain import runtime  # noqa: E402

EXAMPLE = ROOT / "configs" / "domain-b.example.yaml"


@unittest.skipIf(yaml is None, "pyyaml not installed")
class RuntimeConfigTest(unittest.TestCase):
    def setUp(self):
        self.cfg = runtime.load_config(str(EXAMPLE))
        ca = tempfile.NamedTemporaryFile(delete=False)
        ca.close()
        self.addCleanup(Path(ca.name).unlink)
        self.env = {
            "LOCAL_MQTT_AGENT_B": "x",
            "LOCAL_MQTT_REQUESTER_B": "y",
            "PEER_MQTT_PEER_B": "z",
            "WAMP_SECRET_B": "w",
            "LAB_CA_PATH": ca.name,
        }

    def test_identities_and_tls(self):
        self.assertEqual(runtime.local_settings(self.cfg, self.env, "agent").username, "agent-b")
        self.assertEqual(runtime.local_settings(self.cfg, self.env, "requester").username, "requester-b")
        peer = runtime.peer_settings(self.cfg, self.env)["intersection-a"]
        self.assertEqual((peer.username, peer.ca_path), ("peer-b", self.env["LAB_CA_PATH"]))
        self.assertEqual(runtime.wamp_settings(self.cfg, self.env).authid, "intersection-b")

    def test_missing_credential_is_named(self):
        with self.assertRaisesRegex(runtime.ConfigError, "PEER_MQTT_PEER_B"):
            runtime.peer_settings(self.cfg, {})

    def test_inventory_exports_only_the_sensor(self):
        self.assertEqual([r["export"] for r in runtime.inventory(self.cfg)], [True, False])

    def test_non_loopback_local_broker_rejected(self):
        text = EXAMPLE.read_text(encoding="utf-8").replace("local_host: 127.0.0.1", "local_host: 0.0.0.0")
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "c.yaml")
            path.write_text(text, encoding="utf-8")
            with self.assertRaises(runtime.ConfigError):
                runtime.load_config(str(path))


if __name__ == "__main__":
    unittest.main()
