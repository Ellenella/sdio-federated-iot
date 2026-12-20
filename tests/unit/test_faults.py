"""ISOLATED/MOCK fault tests (M5 groundwork) and same-code-for-domain-A checks."""

import asyncio
import tempfile
import unittest
from pathlib import Path

from .fakes import A, B, BOOT, UID, Rig, FakeBus, FakeClock, FakeFederation, assignment, observation

from sdio_federated_iot.domain import runtime  # noqa: E402
from sdio_federated_iot.domain.agent import AgentConfig, DomainAgent  # noqa: E402
from sdio_federated_iot.domain.forwarder import SourceForwarder  # noqa: E402
from sdio_federated_iot.domain.wamp_client import FederationError  # noqa: E402


OTHER_BOOT = "0b2a1c9e-6f0d-4c43-8f6e-0a58f4e0c001"
SOURCE = "domains/intersection-b/resources/sensor-b/observations"


class SensorFaultTest(unittest.IsolatedAsyncioTestCase):
    async def test_silent_sensor_goes_stale_in_health_and_read_local(self):
        rig = Rig()
        await rig.ready(assignment())
        rig.sample(1)
        self.assertTrue(rig.agent.report_health()["sensor_health"][0]["fresh"])
        rig.clock.t += 6  # agent alive, sensor silent
        health = rig.agent.report_health()["sensor_health"][0]
        self.assertFalse(health["fresh"])
        self.assertEqual(health["last_sample_age_ms"], 6000)
        with self.assertRaises(FederationError) as caught:
            await rig.agent.read_local({"resource_id": "sensor-b", "request_id": "r"})
        self.assertEqual(caught.exception.code, "sdio.error.unavailable")
        self.assertEqual(rig.agent.report_health()["route_health"][0]["uid"], UID)  # route itself is unaffected

    async def test_sensor_restart_with_new_boot_id_resets_sequence(self):
        rig = Rig()
        await rig.ready(assignment())
        rig.sample(50)
        rig.clock.t += 1
        rig.local.deliver(SOURCE, observation(rig.clock, 1, boot_id=OTHER_BOOT))  # restart: sequence back to 1
        self.assertEqual([(e["observation"]["boot_id"], e["observation"]["sequence"]) for _, e in rig.sent()],
                         [(BOOT, 50), (OTHER_BOOT, 1)])
        rig.clock.t += 1
        rig.local.deliver(SOURCE, observation(rig.clock, 1, boot_id=OTHER_BOOT))  # replay inside the new boot
        rig.local.deliver(SOURCE, observation(rig.clock, 0, boot_id=OTHER_BOOT))  # reordered
        self.assertEqual(len(rig.sent()), 2)

    async def test_peer_outage_drops_instead_of_queueing_and_recovers_fresh(self):
        rig = Rig()
        await rig.ready(assignment())
        peer = rig.peers[0]
        rig.sample(1)
        peer.connected = False  # peer link drops
        for n in (2, 3, 4):
            rig.clock.t += 1
            rig.sample(n)
        self.assertEqual(rig.forwarder.dropped.get("peer_unavailable"), 3)
        self.assertFalse(rig.agent.report_health()["route_health"][0]["connected"])
        peer.connected = True  # recovered: only new samples flow, nothing is replayed
        rig.clock.t += 1
        rig.sample(5)
        self.assertEqual([e["observation"]["sequence"] for _, e in rig.sent()], [1, 5])

    async def test_export_revocation_stops_an_active_route_and_health_says_so(self):
        rig = Rig()
        await rig.ready(assignment())
        rig.agent.revoke_export("sensor-b")
        rig.clock.t += 1
        rig.sample(1)
        self.assertEqual(rig.sent(), [])
        self.assertEqual(rig.forwarder.dropped.get("export_denied"), 1)
        self.assertFalse(rig.agent.report_health()["sensor_health"][0]["export"])
        with self.assertRaises(FederationError):
            await rig.agent.read_local({"resource_id": "sensor-b", "request_id": "r"})


class SessionFaultTest(unittest.IsolatedAsyncioTestCase):
    async def test_poll_reply_for_another_session_changes_nothing(self):
        rig = Rig()
        await rig.ready(assignment())
        await rig.agent.apply_assignments({"session_id": "someone-else", "assignments": []}, poll_started=rig.clock.t)
        self.assertTrue(rig.forwarder.has_route(UID, 1))

    async def test_wrong_session_ack_rejection_forces_reregistration(self):
        rig = Rig()
        rig.federation.ack_error = FederationError("sdio.error.stale_session")
        await rig.ready(assignment())  # the install ACK is rejected as a stale session
        self.assertIsNone(rig.agent.session_id)
        rig.federation.ack_error = None
        await rig.agent.register()
        self.assertEqual(rig.agent.session_id, "s2")
        self.assertFalse(rig.forwarder.has_route(UID, 1))  # new session: old route and ACKs are gone
        self.assertEqual(rig.federation.acks, [])

    async def test_lost_ack_is_retried_and_does_not_duplicate_the_route(self):
        rig = Rig()
        rig.federation.ack_error = FederationError("sdio.error.timeout")
        await rig.ready(assignment())
        self.assertTrue(rig.forwarder.has_route(UID, 1))
        self.assertEqual(rig.federation.acks, [])
        rig.federation.ack_error = None
        await rig.agent.poll()
        self.assertEqual([a["operation"] for a in rig.federation.acks], ["install"])
        self.assertEqual(len(rig.peers), 1)


YAML_A = None


class SameCodeForDomainATest(unittest.IsolatedAsyncioTestCase):
    """The agent class is not forked: only configuration differs between A and B."""

    def a_config(self):
        try:
            import yaml  # noqa: F401
        except ImportError:
            self.skipTest("pyyaml not installed")
        text = (Path(__file__).resolve().parents[2] / "configs/domain-b.example.yaml").read_text(encoding="utf-8")
        for old, new in (("intersection-b", "intersection-a"), ("sensor-b", "sensor-a"), ("controller-b", "controller-a"),
                         ("light-b", "light-a"), ("export: true", "export: false")):
            text = text.replace(old, new)
        with tempfile.TemporaryDirectory() as d:
            path = Path(d, "a.yaml")
            path.write_text(text, encoding="utf-8")
            return runtime.load_config(str(path))

    async def test_domain_a_config_builds_the_same_agent_without_export(self):
        cfg = self.a_config()
        self.assertEqual(cfg["domain_id"], "intersection-a")
        inv = runtime.inventory(cfg)
        self.assertEqual([(r["id"], r["export"]) for r in inv], [("sensor-a", False), ("controller-a-remote-input", False)])
        clock, local, federation = FakeClock(), FakeBus(), FakeFederation()
        agent = None
        forwarder = SourceForwarder(A, local, lambda t: FakeBus(), {B: ("intersection-b.lab", 8883)},
                                    lambda r: agent.export_allowed(r), clock)
        agent = DomainAgent(AgentConfig(A, "sensor-a", inv), federation, local, clock, forwarder=forwarder)
        self.assertIs(type(agent), DomainAgent)
        await agent.start_local()
        await agent.register()
        self.assertFalse(agent.export_allowed("sensor-a"))
        with self.assertRaises(FederationError):
            await agent.read_local({"resource_id": "sensor-a", "request_id": "r"})
        # A source assignment that names domain B must not be installed on domain A, and a source grant
        # for A's non-exported sensor must be refused.
        federation.assignments = [
            assignment(),
            assignment(source_domain=A, source_resource="sensor-a", target_domain=B,
                       source_topic="domains/intersection-a/resources/sensor-a/observations",
                       ingress_topic=f"domains/{B}/federation/ingress/{A}/{UID}/1"),
        ]
        await agent.poll()
        self.assertEqual(federation.acks, [])
        self.assertEqual(agent.invalid_assignments, 1)
        self.assertEqual(forwarder.route_health(), [])


if __name__ == "__main__":
    unittest.main()
