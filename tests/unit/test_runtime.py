"""ISOLATED tests of config loading and credential wiring (no connections)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from sdio_federated_iot.domain import runtime  # noqa: E402

EXAMPLE = ROOT / "configs" / "domain-b.example.yaml"


class RuntimeConfigTest(unittest.TestCase):
    def setUp(self):
        self.cfg = runtime.load_config(str(EXAMPLE))
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        d = Path(folder.name)

        def put(name, text):
            (d / name).write_text(text, encoding="utf-8")
            return str(d / name)

        def creds(user):
            return put(f"{user}.json", json.dumps({"username": user, "password": "x"}))

        self.env = {
            "AGENT_MQTT_CREDENTIALS": creds("agent-b"),
            "REQUESTER_MQTT_CREDENTIALS": creds("requester-b"),
            "PEER_B_MQTT_CREDENTIALS": creds("peer-b"),
            "WAMP_SECRET": put("wamp", "shh\n"),
            "LAB_CA_PATH": put("ca.pem", "not a real certificate"),
        }

    def test_identities_and_tls(self):
        self.assertEqual(runtime.local_settings(self.cfg, self.env, "agent").username, "agent-b")
        self.assertEqual(runtime.local_settings(self.cfg, self.env, "requester").username, "requester-b")
        peer = runtime.peer_settings(self.cfg, self.env)["intersection-a"]
        self.assertEqual((peer.username, peer.ca_path), ("peer-b", self.env["LAB_CA_PATH"]))
        self.assertEqual(runtime.wamp_settings(self.cfg, self.env).authid, "intersection-b")

    def test_missing_credential_is_named(self):
        with self.assertRaisesRegex(runtime.ConfigError, "PEER_B_MQTT_CREDENTIALS"):
            runtime.peer_settings(self.cfg, {})

    def test_wrong_role_account_is_refused(self):
        env = dict(self.env, AGENT_MQTT_CREDENTIALS=self.env["PEER_B_MQTT_CREDENTIALS"])
        with self.assertRaises(runtime.ConfigError):
            runtime.local_settings(self.cfg, env, "agent")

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
