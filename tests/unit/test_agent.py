"""ISOLATED/MOCK tests for session fencing, polling and ACKs."""

import asyncio
import unittest

from .fakes import B, Rig, assignment, observation, FakeClock
from sdio_federated_iot.domain.wamp_client import FederationError


class AgentTest(unittest.IsolatedAsyncioTestCase):
    async def test_failed_poll_is_not_an_empty_assignment_set(self):
        rig = Rig()
        await rig.ready(assignment())
        rig.federation.poll_error = FederationError("sdio.error.timeout")
        rig.federation.assignments = []
        self.assertFalse(await rig.agent.poll())
        rig.sample()
        self.assertEqual(len(rig.sent()), 1)

    async def test_stale_in_flight_response_is_discarded(self):
        rig = Rig()
        await rig.ready()
        rig.federation.assignments = [assignment()]
        rig.federation.gate = asyncio.Event()
        task = asyncio.create_task(rig.agent.poll())
        await asyncio.sleep(0)
        self.assertFalse(await rig.agent.poll())  # one poll in flight
        self.assertEqual(rig.federation.polls, 2)
        rig.agent.session_lost()
        rig.federation.gate.set()
        self.assertFalse(await task)
        self.assertEqual(rig.peers, [])

    async def test_new_session_drops_old_routes(self):
        rig = Rig()
        await rig.ready(assignment())
        rig.agent.session_lost()
        rig.sample(1)  # lease still valid during a WAMP outage
        self.assertEqual(len(rig.sent()), 1)
        await rig.agent.register()
        rig.clock.t += 1
        rig.sample(2)
        self.assertEqual(len(rig.sent()), 1)
        self.assertTrue(rig.peers[0].closed)

    async def test_late_install_completion_is_removed_not_acked(self):
        rig = Rig()
        rig.peer_gate = asyncio.Event()
        await rig.agent.start_local()
        await rig.agent.register()
        rig.federation.assignments = [assignment(lease=2)]
        task = asyncio.create_task(rig.agent.poll())
        await asyncio.sleep(0)
        rig.clock.t += 3
        rig.peer_gate.set()
        await task
        rig.sample()
        self.assertEqual((rig.sent(), rig.federation.acks), ([], []))
        self.assertTrue(rig.peers[0].closed)

    async def test_removal_ack_is_retried_and_stale_session_resets(self):
        rig = Rig()
        await rig.ready(assignment())
        rig.federation.assignments = []
        rig.federation.ack_error = FederationError("sdio.error.timeout")
        await rig.agent.poll()
        rig.federation.ack_error = None
        await rig.agent.poll()
        self.assertEqual(rig.federation.acks[-1]["operation"], "remove")
        rig.federation.poll_error = FederationError("sdio.error.stale_session")
        await rig.agent.poll()
        self.assertIsNone(rig.agent.session_id)

    async def test_successful_ack_is_sent_once_per_revision_and_session(self):
        """Amendment A2: renewals of an ACKed revision send no further ACK."""
        import uuid

        from sdio_federated_iot.common.models import Ack, AckResult, Operation, Role

        rig = Rig()
        await rig.ready()

        def ack(revision, result=AckResult.OK):
            return Ack(session_id=uuid.UUID(rig.agent.session_id), uid="flow-1", revision=revision,
                       role=Role.DESTINATION, operation=Operation.INSTALL, result=result, reason=None)

        before = len(rig.federation.acks)
        rig.agent._queue(ack(1))
        await rig.agent.flush_acks()
        rig.agent._queue(ack(1))  # same-revision renewal
        await rig.agent.flush_acks()
        self.assertEqual(len(rig.federation.acks), before + 1)
        rig.agent._queue(ack(2))  # a new revision is ACKed
        await rig.agent.flush_acks()
        self.assertEqual(len(rig.federation.acks), before + 2)
        await rig.agent.register()  # a new session ACKs again
        rig.agent._queue(ack(2))
        await rig.agent.flush_acks()
        self.assertEqual(len(rig.federation.acks), before + 3)

    async def test_read_local_and_health(self):
        rig = Rig()
        await rig.ready()
        with self.assertRaises(FederationError):
            await rig.agent.read_local({"resource_id": "sensor-b", "request_id": "5d0c3f6e-8f6e-4d1c-9a55-2f2f6f3f9d10"})
        rig.sample()
        reply = await rig.agent.read_local({"resource_id": "sensor-b", "request_id": "5d0c3f6e-8f6e-4d1c-9a55-2f2f6f3f9d10"})
        self.assertEqual(reply["observation"]["vehicle_count"], 25)
        self.assertNotIn("vehicle_count", str(rig.agent.report_health()))
        with self.assertRaises(FederationError):
            await rig.agent.read_local({"resource_id": "light-b", "request_id": "5d0c3f6e-8f6e-4d1c-9a55-2f2f6f3f9d10"})
        rig.clock.t += 6
        self.assertFalse(rig.agent.report_health()["sensor_health"][0]["fresh"])
        with self.assertRaises(FederationError):
            await rig.agent.read_local({"resource_id": "sensor-b", "request_id": "5d0c3f6e-8f6e-4d1c-9a55-2f2f6f3f9d10"})


if __name__ == "__main__":
    unittest.main()
