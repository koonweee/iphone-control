"""Deterministic tests for the simulator delegate's frame and input ownership."""

import asyncio
from builtins import ExceptionGroup
from collections import Counter
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from PIL import Image
from live import LiveFrames, changed
from worker import offer


class LiveTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.a = Image.new("RGB", (80, 120), "white")
        self.b = Image.new("RGB", self.a.size, "black")
        self.lab = SimpleNamespace(
            image=self.a, obs="one", sid="owner", calls=Counter()
        )
        self.frames = LiveFrames(self.lab)
        self.index = self.frames.index = Mock()
        self.frames.session = SimpleNamespace(
            frames=self.index, end=None, blocked=False
        )
        self.index.lookup.return_value = True

    def test_effort_and_motion(self):
        self.assertEqual(
            offer(low=True)._session["computer"]["reasoning_effort"], "low"
        )
        self.assertEqual(offer()._session["computer"]["reasoning_effort"], "xhigh")
        self.assertFalse(changed(self.a, self.a.copy()))
        self.assertTrue(changed(self.a, self.b))

    async def test_input_waiting_behind_changed_capture(self):
        entered, resume = asyncio.Event(), asyncio.Event()

        async def capture(*args, **kwargs):
            entered.set()
            await resume.wait()
            self.lab.image = self.b

        self.lab.call = capture
        self.index.invalidate.side_effect = lambda: setattr(
            self.index.lookup, "return_value", False
        )
        tap = AsyncMock()
        async with self.frames.track(self.frames.session):
            await asyncio.wait_for(entered.wait(), 1)
            task = asyncio.create_task(self.frames.apply([1, 2], tap))
            await asyncio.sleep(0)
            self.assertFalse(task.done())
            resume.set()
            self.assertFalse(await task)
        tap.assert_not_called()
        self.index.invalidate.assert_called_once()

    async def test_stable_post_input(self):
        async def tap():
            self.assertFalse(self.frames.ready.is_set())
            self.index.invalidate.assert_called_once()

        self.frames.observe = AsyncMock(side_effect=[self.b, self.b])
        self.assertTrue(await self.frames.apply([1], tap))
        self.assertTrue(self.frames.ready.is_set())
        self.assertEqual(self.frames.observe.await_count, 2)

    async def test_native_single_frame(self):
        self.frames.native = True
        self.frames.observe = AsyncMock()

        async def tap():
            self.assertFalse(self.frames.ready.is_set())
            self.lab.native_samples = 3
            self.lab.image = self.b
            self.lab.obs = "two"

        self.assertTrue(await self.frames.apply([1, 2], tap))
        self.frames.observe.assert_not_awaited()
        self.assertTrue(self.frames.wake.is_set())
        self.assertIs(self.frames.reference, self.b)
        self.assertEqual(self.lab.calls["tap_samples"], 3)

    async def test_native_missing_settle_stops_once(self):
        self.frames.native = True
        self.lab.native_samples = 0
        tap = AsyncMock()
        with self.assertRaisesRegex(ValueError, "missing native"):
            await self.frames.apply([1, 2], tap)
        tap.assert_awaited_once()
        self.assertIsNone(self.lab.obs)
        self.assertFalse(self.frames.ready.is_set())

    async def test_native_edge_change_blocks_old_input(self):
        self.frames.native = True
        edge = self.a.copy()
        edge.paste("black", (0, 30, 2, 60))
        self.assertTrue(changed(self.a, edge))
        self.frames.observe = AsyncMock(return_value=edge)
        self.index.invalidate.side_effect = lambda: self.frames.stop.set()
        self.frames.wake.set()
        await self.frames.capture()
        self.index.invalidate.assert_called_once()
        self.assertIs(self.frames.reference, edge)

    async def test_input_failure_not_replayed(self):
        tap = AsyncMock(side_effect=ConnectionError)
        with self.assertRaises(ConnectionError):
            await self.frames.apply([1], tap)
        tap.assert_awaited_once()
        self.assertFalse(self.frames.ready.is_set())

    async def test_stop_prevents_pending_input(self):
        self.frames.session.end = "computer.stop"
        tap = AsyncMock()
        self.assertFalse(await self.frames.apply([1], tap))
        tap.assert_not_called()

    async def test_motion_timeout_retires_observation(self):
        self.frames.observe = AsyncMock(return_value=self.b)
        tap = AsyncMock()
        with patch("live.time") as clock:
            clock.monotonic.side_effect = [0, 0, 0, 1.51]
            with self.assertRaisesRegex(ValueError, "still moving"):
                await self.frames.apply([1], tap)
        tap.assert_awaited_once()
        self.assertIsNone(self.lab.obs)
        self.assertFalse(self.frames.ready.is_set())

    async def test_missing_observation_halts(self):
        self.lab.call = AsyncMock()
        self.lab.obs = None
        with self.assertRaisesRegex(ValueError, "missing validated"):
            await self.frames.observe()

    async def test_capture_failure_cancels_session(self):
        self.lab.call = AsyncMock(side_effect=ConnectionError)
        with self.assertRaises(ExceptionGroup):
            async with self.frames.track(self.frames.session):
                await asyncio.wait_for(asyncio.Event().wait(), 1)
        self.assertTrue(self.frames.stop.is_set())
        self.lab.call.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
