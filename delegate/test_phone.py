import time
import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from phone import Phone
from worker import final


class StreamTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.p = Phone()
        self.live = self.p.continuous
        now = time.monotonic()
        self.p.display.latest = 3, now, None
        self.p.display.boundary = 3
        self.p.display.binding = dict(stream="one")
        self.live.session = SimpleNamespace(
            end=None, blocked=False, help=None, command_id=1, _pending_results={1},
            frames=SimpleNamespace(lookup=lambda r: True),
            bindings={1: (3, now, now), 2: (3, now, now)},
        )

    async def test_context_binding(self):
        action = AsyncMock()
        do = lambda: self.live.apply([1, 2], action)
        saved = self.live.session.bindings[1]
        for metadata in [(2, *saved[1:]), None]:
            self.live.session.bindings[1] = metadata
            self.assertFalse(await do())
        self.live.session.bindings[1] = (3, saved[1]-4, saved[2]-4)
        self.p.display.latest = 3, time.monotonic()-1, None
        self.assertTrue(await do())
        self.assertTrue(await do())
        self.assertEqual(action.await_count, 2)

    async def test_same_stream_references_survive_scroll(self):
        live = self.live
        with patch.object(self.p, "step", AsyncMock(return_value=42.0)) as step:
            self.assertTrue(await live.apply([1], self.p.scroll, -600))
            step.assert_awaited_with(dict(type="drag", x=510, y=789.5, to_x=510, to_y=324.5))
            # Older cursor bindings remain usable within this coordinate mapping.
            live.session.frames.lookup = lambda ref: ref == 2
            self.assertTrue(await live.apply([1, 2], self.p.tap, 1, 2))
            self.assertTrue(await live.apply([2], self.p.scroll, 600))
            self.p.display.boundary = 4
            live.session.bindings[2] = (4, 0, 0)
            self.assertFalse(await live.apply([1, 2], self.p.tap, 1, 2))
            self.assertTrue(await live.apply([2], self.p.tap, 1, 2))
            self.assertEqual(step.await_count, 4)

    async def test_video_disconnect(self):
        source = self.p.display
        source.publish(3, 0, time.monotonic()-1, None)
        self.assertIs(await self.live.pull(), source.latest)
        source.changed.set()
        source.received -= 4
        with self.assertRaises(TimeoutError):
            await self.live.pull()

    async def test_no_replay_or_guessing(self):
        for reply in ['{"outcome":"rejected","reason":"stream_changed"}', '{}']:
            with patch("builtins.print") as send, patch("phone.asyncio.to_thread", AsyncMock(return_value=reply)):
                if reply == '{}':
                    with self.assertRaisesRegex(ValueError, "unconfirmed"):
                        await self.live.apply([1], self.p.tap, 1, 2)
                else:
                    self.assertFalse(await self.live.apply([1], self.p.tap, 1, 2))
                    self.assertEqual(self.live.session.skip_reason, "stream_changed")
                send.assert_called_once()
        self.live.session._pending_results.clear()
        with patch("builtins.print") as send:
            self.assertFalse(await self.live.apply([1], self.p.tap, 1, 2))
            send.assert_not_called()

    def test_final_prefix(self):
        for line in ["FINAL 665", "final: 665", " FINAL\n665"]:
            self.assertTrue(final(line))
        for line in ["not final", "finally 665", "FINAL", "FINAL:", "pre FINAL 665"]:
            self.assertFalse(final(line))

    async def test_video_open_and_resume(self):
        import asyncio
        import io
        from unittest.mock import Mock
        from PIL import Image
        from phone import Video

        jpeg = io.BytesIO()
        Image.new("RGB", (400, 950)).save(jpeg, "JPEG")
        body = jpeg.getvalue()
        for _ in range(2):
            video = Video()
            r = asyncio.StreamReader()
            w = Mock(drain=AsyncMock(), wait_closed=AsyncMock())
            r.feed_data(f"live 400 950\none 11 12 13 14 {len(body)}\n".encode()+body)
            cfg = dict(ip="localhost", port=42, stream="one", key="lab")
            with patch("phone.asyncio.open_connection", AsyncMock(return_value=(r, w))):
                async with video.open(cfg):
                    self.assertEqual(w.write.call_count, 1)
                    self.assertEqual(json.loads(w.write.call_args.args[0]), {
                        "op": "skydive_video", "key": "lab", "stream": "one"
                    })
                    self.assertEqual(video.latest[1], 11)
            self.assertIsNone(video.latest)

    async def test_only_newest_unseen_frame(self):
        import asyncio
        source = self.p.display
        source.publish(1, 1, 1, None)
        self.assertEqual((await self.live.pull())[0], 1)
        pending = asyncio.create_task(self.live.pull())
        await asyncio.sleep(0)
        self.assertFalse(pending.done())
        source.publish(2, 2, 2, None)
        source.publish(3, 3, 3, None)
        self.assertEqual((await pending)[0], 3)

    async def test_stalled_read_exits_even_with_blocked_pull(self):
        import asyncio
        from unittest.mock import Mock
        r = asyncio.StreamReader()
        r.feed_data(b"live 400 950\n")
        w = Mock(drain=AsyncMock(), wait_closed=AsyncMock())
        with patch("phone.asyncio.open_connection", AsyncMock(return_value=(r, w))):
            with self.assertRaises(ExceptionGroup) as err:
                async with self.p.display.open(dict(ip="localhost",port=42,stream="s",key="k")):
                    await self.live.pull()
            self.assertIsInstance(err.exception.exceptions[0], TimeoutError)

    async def test_targeted_scroll(self):
        with patch.object(self.p,"drag", AsyncMock()) as drag:
            await self.p.scroll(0, -600, 500, 300)
            drag.assert_awaited_once_with(732.5, 300, 267.5, 300)

    async def test_scroll_inset_and_reversal(self):
        with patch.object(self.p, "drag", AsyncMock()) as drag:
            for landscape, bottom in [(False, 950), (True, 900)]:
                self.p.display.landscape = landscape
                top = 1000 - bottom
                for distance in (0.5, 600, 1000):
                    travel = min(distance * 465 / 600, bottom - top)
                    await self.p.scroll(-distance, x=215, y=990)
                    self.assertEqual(drag.await_args.args[:3], (215, bottom, 215))
                    self.assertAlmostEqual(drag.await_args.args[3], bottom - travel)
                    await self.p.scroll(distance, x=215, y=990)
                    self.assertAlmostEqual(drag.await_args.args[1], bottom - travel)
                    self.assertEqual(drag.await_args.args[2:], (215, bottom))
                    await self.p.scroll(distance, x=215, y=0)
                    self.assertEqual(drag.await_args.args[:3], (215, top, 215))
                    self.assertAlmostEqual(drag.await_args.args[3], top + travel)
                await self.p.scroll(0, 200, 720, 990)
                drag.assert_awaited_with(642.5, bottom, 797.5, bottom)

    async def test_oversized_vertical_scroll(self):
        with patch.object(self.p, "step", AsyncMock()) as step:
            for landscape, bottom in [(False, 950), (True, 900)]:
                self.p.display.landscape = landscape
                top = 1000 - bottom
                for sign, start, end in [(-1, bottom, top), (1, top, bottom)]:
                    speeds = []
                    for distance in (1644, 5000, 10000):
                        await self.p.scroll(sign * distance, x=215, y=990)
                        action = step.await_args.args[0]
                        self.assertEqual((action["type"], action["lift_ms"]), ("stroke", 200))
                        points = action["points"]
                        self.assertEqual([(x, t) for x, _, t in points],
                                         [(215, 200 * i / 12) for i in range(13)])
                        self.assertAlmostEqual(points[0][1], start)
                        self.assertAlmostEqual(points[-1][1], end)
                        speeds.append(sign * (points[-1][1] - points[-2][1]))
                    self.assertGreater(speeds[0], 0)
                    self.assertGreater(speeds[1], speeds[0])
                    self.assertEqual(speeds[2], speeds[1])

    async def test_scroll_region_and_diagonals(self):
        with patch.object(self.p, "drag", AsyncMock()) as drag:
            # Reverse within a small interior pane without re-centering on screen.
            await self.p.scroll(80, -40, 779, 413)
            drag.assert_awaited_with(794.5, 382, 763.5, 444)
            await self.p.scroll(-80, 40, 779, 413)
            drag.assert_awaited_with(763.5, 444, 794.5, 382)
            await self.p.scroll(-2000, 1000, 500, 990)
            self.assertEqual(drag.await_args.args[:3], (275, 950, 725))
            self.assertAlmostEqual(drag.await_args.args[3], 50)
            await self.p.scroll(1000, -2000, 500, 990)
            drag.assert_awaited_with(1000, 450, 0, 950)

    async def test_explicit_edge_drag_unchanged(self):
        with patch.object(self.p, "step", AsyncMock()) as step:
            await self.p.drag(500, 1000, 500, 0)
            step.assert_awaited_once_with(dict(type="drag", x=500, y=1000, to_x=500, to_y=0))

    async def test_rotation_requires_new_stream(self):
        import asyncio
        import io
        from PIL import Image
        from phone import Video

        video = Video()
        reader = asyncio.StreamReader()
        for stream, size in [("a", (439, 950)), ("b", (950, 439)), ("b", (439, 950))]:
            jpeg = io.BytesIO()
            Image.new("RGB", size).save(jpeg, "JPEG")
            body = jpeg.getvalue()
            reader.feed_data(f"{stream} 11 12 13 14 {len(body)}\n".encode() + body)
        with self.assertRaisesRegex(ValueError, "unbound geometry"):
            await video.read(reader, (438, 950))
        self.assertEqual(video.boundary, 2)
        self.assertEqual(video.latest[2].size, (950, 438))
        self.assertTrue(video.landscape)

    async def test_late_previous_stream_ack(self):
        with patch("builtins.print") as submit, patch("phone.asyncio.to_thread", AsyncMock(
            return_value='{"outcome":"rejected","reason":"stream_changed"}'
        )):
            self.assertFalse(await self.live.apply([1], self.p.tap, 1, 2))
            self.assertEqual(self.live.session.skip_reason, "stream_changed")
            submit.assert_called_once()

    async def test_launch_passes_number(self):
        with patch.object(self.p, "step", AsyncMock()) as step:
            await self.p.switch("2")
            step.assert_awaited_once_with({"type": "launch", "app": "2"})
