import asyncio
from collections import Counter
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, Mock
from continuous import Continuous
from feedback import Feedback
from bridge import STREAM_CONTEXT, scroll_path


class StreamingTests(IsolatedAsyncioTestCase):
    def setUp(self):
        t = self.trace = Feedback()
        self.lab = SimpleNamespace(feedback=t, durations=Counter(), calls=Counter())
        self.source = SimpleNamespace(check=Mock(), ready=asyncio.Event(), latest=None)
        self.live = Continuous(self.lab, self.source)
        self.session = self.live.session = SimpleNamespace(
            end=None,
            blocked=False,
            frames=SimpleNamespace(lookup=lambda k: k == 8, generation=0),
            _pending_results={"a"},
        )
        t.current = t.commands["a"] = {"order": 0}
        t.frames[8] = {"index": 0, "selected": t.ms()}

    async def test_capture_and_input_independent(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def tap():
            entered.set()
            await release.wait()

        task = asyncio.create_task(self.live.apply([8], tap))
        await asyncio.wait_for(entered.wait(), 1)
        self.source.latest = 1
        self.assertEqual(await self.live.pull(), 1)
        self.source.latest = 2
        self.source.latest = 3
        self.assertEqual(await self.live.pull(), 3)
        second = AsyncMock()
        self.assertFalse(await self.live.apply([8], second))
        release.set()
        self.assertTrue(await task)
        self.assertFalse(await self.live.apply([8], second))
        second.assert_not_awaited()

    async def test_stale_or_stopped(self):
        action = AsyncMock()
        self.assertFalse(await self.live.apply([10], action))
        self.trace.frames[8]["selected"] = -2000
        self.assertFalse(await self.live.apply([8], action))
        self.session.end = "computer.stop"
        self.trace.frames[8]["selected"] = 0
        self.assertFalse(await self.live.apply([8], action))
        action.assert_not_awaited()

    async def test_reencoded_old_source_rejected(self):
        self.live.last_submission = 1
        self.trace.frames[8].update(selected=2, captured=0)
        action = AsyncMock()
        self.assertFalse(await self.live.apply([8], action))
        action.assert_not_called()

    async def test_revoked_before_dispatch(self):
        self.session._pending_results.clear()
        action = AsyncMock()
        with self.assertRaisesRegex(ValueError, "revoked"):
            await self.live.apply([8], action)
        action.assert_not_awaited()

    async def test_ambiguous_action(self):
        async def uncertain():
            self.trace.current["submitted"] = self.trace.ms()
            raise ConnectionError()

        action = AsyncMock(side_effect=uncertain)
        with self.assertRaises(ConnectionError):
            await self.live.apply([8], action)
        action.assert_awaited_once()
        self.assertEqual(self.trace.current["outcome"], "uncertain")

    def test_direct_post_lift(self):
        self.live.barrier = 50
        self.live.last_submission = 10
        self.live.lift = 30
        frame = {"captured": 31, "selected": 40}
        self.assertFalse(self.live.fresh(frame))
        self.live.direct = True
        self.assertTrue(self.live.fresh(frame))
        self.assertFalse(self.live.fresh(dict(frame, captured=29)))
        self.assertFalse(self.live.fresh(dict(frame, captured=29, selected=55)))
        self.assertFalse(self.live.fresh({"selected": 55}))
        self.live.lift = None
        self.assertFalse(self.live.fresh(frame))

    def test_scroll_scale(self):
        self.assertEqual(scroll_path(-600), (790, 325))
        self.assertEqual(scroll_path(600), (325, 790))
        for dy, span in [(1, 100), (300, 232), (800, 620), (1000, 700)]:
            a, b = scroll_path(dy)
            self.assertEqual(b - a, span)
            self.assertEqual(scroll_path(-dy), (b, a))
        with self.assertRaises(ValueError):
            scroll_path(0)

    async def test_no_cadence(self):
        self.assertNotIn("wait", STREAM_CONTEXT.lower())


if __name__ == "__main__":
    import unittest

    unittest.main()
