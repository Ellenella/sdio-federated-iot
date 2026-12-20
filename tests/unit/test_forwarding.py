"""ISOLATED/MOCK tests: no broker, router or network. Not LAN or R01-R10 evidence."""

import unittest

from .fakes import A, B, SOURCE_TOPIC, UID, Rig, assignment, ingress_topic, observation


class ForwardingTest(unittest.IsolatedAsyncioTestCase):
    async def test_allowed_forward_preserves_source_identity(self):
        rig = Rig()
        await rig.ready(assignment())
        rig.sample(7)
        ((topic, envelope),) = rig.sent()
        self.assertEqual(topic, ingress_topic(A, B, UID, 1))
        self.assertEqual(envelope["observation"], observation(rig.clock, 7))
        self.assertEqual(envelope["assignment_revision"], 1)
        self.assertEqual(rig.federation.acks[0]["operation"], "install")

    async def test_denied_cases(self):
        bad = [
            assignment(peer_endpoint={"host": "evil.example", "port": 8883}),
            assignment(ingress_topic=f"domains/{A}/controllers/controller-a/inputs/upstream-traffic"),
            assignment(source_topic="domains/#"),
            assignment(source_domain=A),
            assignment(lease=0),
            assignment(lease=11),
        ]
        for case in bad:
            rig = Rig()
            await rig.ready(case)
            rig.sample()
            self.assertEqual(rig.sent(), [], case)
            self.assertEqual(rig.federation.acks, [], case)

    async def test_invalid_stale_duplicate_and_rate_limited_samples_are_dropped(self):
        rig = Rig()
        await rig.ready(assignment())
        rig.local.deliver(SOURCE_TOPIC, b"not json")
        rig.sample(1, vehicle_count=True)
        rig.sample(1, traffic_density="LOW")
        rig.sample(1, extra=1)
        rig.sample(1, observed_at="2026-12-16T11:59:00Z")
        self.assertEqual(rig.sent(), [])
        rig.sample(1)
        rig.clock.t += 1
        rig.sample(1)  # duplicate
        rig.sample(2)
        rig.sample(3)  # same instant: rate limited
        self.assertEqual([e["observation"]["sequence"] for _, e in rig.sent()], [1, 2])

    async def test_export_revoked(self):
        rig = Rig()
        await rig.ready(assignment())
        rig.agent.revoke_export("sensor-b")
        rig.sample()
        self.assertEqual(rig.sent(), [])

    async def test_lease_expiry_from_poll_start_and_new_revision_needed(self):
        rig = Rig()
        await rig.ready(assignment(lease=5))
        rig.clock.t += 5
        rig.sample()
        self.assertEqual(rig.sent(), [])
        await rig.agent.expire()
        self.assertTrue(rig.peers[0].closed)
        self.assertNotIn(rig.forwarder._on_local_message, rig.local.handlers.get(SOURCE_TOPIC, []))
        await rig.agent.poll()  # same revision again: refused, removal ACKed
        rig.sample(2)
        self.assertEqual(rig.sent(), [])
        self.assertEqual(rig.federation.acks[-1]["operation"], "remove")
        rig.federation.assignments = [assignment(revision=2)]
        await rig.agent.poll()
        rig.sample(3)
        self.assertEqual(len(rig.sent()), 1)

    async def test_same_revision_renewal_does_not_resubscribe(self):
        rig = Rig()
        await rig.ready(assignment(lease=5))
        calls, peers = rig.local.subscribe_calls, len(rig.peers)
        rig.clock.t += 4
        await rig.agent.poll()
        rig.clock.t += 4
        await rig.agent.expire()
        rig.sample()
        self.assertEqual((rig.local.subscribe_calls, len(rig.peers), len(rig.sent())), (calls, peers, 1))
        self.assertEqual(len(rig.federation.acks), 1)

    async def test_authoritative_omission_removes_route(self):
        rig = Rig()
        await rig.ready(assignment())
        rig.federation.assignments = []
        await rig.agent.poll()
        rig.sample()
        self.assertEqual(rig.sent(), [])
        self.assertEqual([a["operation"] for a in rig.federation.acks], ["install", "remove"])

    async def test_failed_peer_connect_is_not_acked_and_is_retried(self):
        rig = Rig()
        rig.peer_fails = True
        await rig.ready(assignment())
        self.assertEqual(rig.federation.acks, [])
        rig.peer_fails = False
        await rig.agent.poll()
        self.assertEqual(rig.federation.acks[0]["operation"], "install")


if __name__ == "__main__":
    unittest.main()
