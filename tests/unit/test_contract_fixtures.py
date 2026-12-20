"""ISOLATED/MOCK: B's wire messages as JSON fixtures for the A and Ubuntu owners to review.

The fixtures under tests/fixtures/contract are what B SENDS and EXPECTS today. They are
proposals until the shared-contract checkpoint agrees them. Regenerate after a reviewed
change with:  python -m tests.unit.test_contract_fixtures --write
"""

import json
import sys
import unittest
from pathlib import Path

from .fakes import A, B, UID, FakeFederation, Rig, assignment, observation
from sdio_federated_iot.common.models import Assignment, Observation  # noqa: E402
from sdio_federated_iot.common.topics import snapshot_request, snapshot_response  # noqa: E402
from sdio_federated_iot.domain.agent import AgentConfig, DomainAgent  # noqa: E402

DIR = Path(__file__).resolve().parents[1] / "fixtures" / "contract"
AGENT_INSTANCE = "ba5a89cf-5e1b-4745-a42c-bb6b31db48ca"
REQUEST_ID = "5d0c3f6e-8f6e-4d1c-9a55-2f2f6f3f9d10"


class Recording(FakeFederation):
    def __init__(self):
        super().__init__()
        self.calls = {}

    async def register(self, request):
        self.calls["register_request"] = request
        reply = await super().register(request)
        self.calls["register_reply"] = reply
        return reply

    async def poll(self, request):
        reply = await super().poll(request)
        self.calls.setdefault("poll_request", request)
        self.calls.setdefault("poll_reply", reply)
        return reply

    async def ack(self, request):
        self.calls.setdefault("ack_request", request)
        return await super().ack(request)

    async def discover(self, request):
        self.calls["discover_request"] = request
        reply = await super().discover(request)
        self.calls["discover_reply"] = reply
        return reply

    async def snapshot(self, request):
        self.calls["snapshot_request"] = request
        reply = await super().snapshot(request)
        self.calls["snapshot_reply"] = reply
        return reply


async def capture() -> dict:
    rig = Rig()
    rig.federation = Recording()
    rig.agent = DomainAgent(
        AgentConfig(B, "sensor-b", [
            {"id": "sensor-b", "kind": "sensor", "capability": "vehicle-count", "schema": "traffic.observation.v1", "export": True},
            {"id": "controller-b-remote-input", "kind": "controller-input", "capability": "vehicle-count",
             "schema": "traffic.observation.v1", "slot": "upstream-traffic", "export": False}], AGENT_INSTANCE),
        rig.federation, rig.local, rig.clock, forwarder=rig.forwarder)
    rig.forwarder._export_allowed = lambda r: rig.agent.export_allowed(r)
    await rig.ready(assignment())
    rig.sample(7)
    rig.federation.calls["observation"] = observation(rig.clock, 7)
    rig.federation.calls["route_envelope"] = rig.sent()[0][1]
    rig.federation.calls["route_envelope_topic"] = {"topic": rig.sent()[0][0]}
    rig.federation.resources = [{"domain_id": A, "resource_id": "sensor-a", "capability": "vehicle-count",
                                 "schema": "traffic.observation.v1", "available": True}]
    rig.federation.snapshot_reply = observation(rig.clock, 1, resource_id="sensor-a", domain_id=A)
    await rig.agent.get_snapshot(None, source_domain=A, request_id=REQUEST_ID)
    rig.federation.calls["mqtt_snapshot_request"] = {
        "topic": snapshot_request(B),
        "payload": {"request_id": REQUEST_ID, "source_domain": A, "capability": "vehicle-count", "schema": "traffic.observation.v1"}}
    rig.federation.calls["mqtt_snapshot_response_topic"] = {"topic": snapshot_response(B, REQUEST_ID)}
    rig.federation.calls["read_local_request"] = {"resource_id": "sensor-b", "request_id": REQUEST_ID}
    rig.federation.calls["read_local_reply"] = await rig.agent.read_local(rig.federation.calls["read_local_request"])
    return rig.federation.calls


class ContractFixtureTest(unittest.IsolatedAsyncioTestCase):
    async def test_fixtures_match_what_the_code_sends(self):
        actual = await capture()
        self.assertTrue(list(DIR.glob("*.json")), "no fixtures; run with --write")
        for name, value in actual.items():
            with self.subTest(fixture=name):
                self.assertEqual(json.loads((DIR / f"{name}.json").read_text(encoding="utf-8")), value)
        self.assertEqual({p.stem for p in DIR.glob("*.json")}, set(actual))

    def test_fixtures_are_accepted_by_the_strict_parsers(self):
        Observation.model_validate_json((DIR / "observation.json").read_text(encoding="utf-8"))
        first = json.loads((DIR / "poll_reply.json").read_text(encoding="utf-8"))["assignments"][0]
        self.assertEqual(Assignment.model_validate_json(json.dumps(first)).uid, UID)

    def test_fixtures_contain_no_secrets(self):
        text = " ".join(p.read_text(encoding="utf-8").lower() for p in DIR.glob("*.json"))
        for word in ("password", "secret", "token", "private"):
            self.assertNotIn(word, text)


if __name__ == "__main__":
    if "--write" in sys.argv:
        import asyncio

        DIR.mkdir(parents=True, exist_ok=True)
        for name, value in asyncio.run(capture()).items():
            (DIR / f"{name}.json").write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {len(list(DIR.glob('*.json')))} fixtures to {DIR}")
    else:
        unittest.main()
