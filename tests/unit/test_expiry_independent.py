"""ISOLATED/MOCK: lease expiry must fire while a network call is stuck."""

import asyncio
import unittest

from .fakes import UID, Rig, assignment


class ExpiryIndependenceTest(unittest.IsolatedAsyncioTestCase):
    async def test_route_expires_while_poll_is_blocked_on_the_network(self):
        rig = Rig()
        await rig.ready(assignment(lease=2))
        self.assertTrue(rig.forwarder.has_route(UID, 1))
        rig.federation.gate = asyncio.Event()  # next poll never completes
        stop = asyncio.Event()
        runner = asyncio.create_task(rig.agent.run(stop, expiry_interval=0.01))
        try:
            await asyncio.sleep(0.05)
            rig.clock.t += 3  # past the 2 s lease
            for _ in range(100):
                if not rig.forwarder.has_route(UID, 1):
                    break
                await asyncio.sleep(0.01)
            self.assertFalse(rig.forwarder.has_route(UID, 1))
        finally:
            stop.set()
            rig.federation.gate.set()
            await asyncio.wait_for(runner, 5)
            await rig.local.close()


if __name__ == "__main__":
    unittest.main()
