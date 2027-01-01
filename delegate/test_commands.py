"""Use SDK decoding, command collection, projection and result handling without a network."""

import asyncio
import json
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from av import VideoFrame
from skydive import ProtocolError

from phone import Phone
from worker import TypedSession, run


def move(x, y, mode="absolute"):
    return dict(type="computer.move", x={mode: x}, y={mode: y})


def sleep(ms):
    return dict(type="computer.sleep", ms=ms)


def ink(text, point="1,2"):
    return dict(type="computer.ink", tool="text1", text=text, points=[point])


click = dict(type="computer.click", button="left")
finish = ink("FINAL: verified")


class Peer(TypedSession):
    async def __aenter__(self):
        self.connected_at = time.monotonic()
        self.session = object()
        self._active = True
        self._channel = SimpleNamespace(readyState="open")
        self.seq = 0
        self.ref = self.frames.record(VideoFrame(400, 800), 0).capture_ms
        self.bind(self.frames.lookup(self.ref), (1, 1, 1))
        for commands in self.live.batches:
            self.feed(*commands)
        self.live.started.set()
        return self

    def feed(self, *commands, unstamped=False):
        self.seq += 1
        updates = [
            dict(
                op="ready",
                command_id=f"{self.seq}.{i}",
                command=c,
                input_video_capture_ntp_ms=self.ref,
            )
            for i, c in enumerate(commands)
        ]
        if unstamped:
            for update in updates:
                del update["input_video_capture_ntp_ms"]
        raw = json.dumps(
            dict(type="computer.commands", batch_seq=self.seq, updates=updates)
        )
        self._dispatch(self._decode_message(raw), time.monotonic(), False)

    def _report(self, **fields):
        self.live.results.append(
            (fields["command_id"], fields["status"], time.monotonic())
        )

    def _send(self, event):
        return event.event_id

    async def _finish_shutdown(self):
        pass

    async def __aexit__(self, *args):
        await self.close()


class CommandTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.p = Phone()
        self.live = self.p.continuous
        self.live.started = asyncio.Event()
        self.live.session_type = Peer
        self.live.results = []
        self.p.step = AsyncMock(return_value=2.0)

    async def execute(self, *batches, timeout=2):
        self.live.batches = batches
        return await run(
            None,
            self.p,
            "fixture",
            self.p.tap,
            timeout,
            scroll=self.p.scroll,
            live=self.live,
        )

    async def test_steer_interrupts_sleep_and_discards_queued_input(self):
        task = asyncio.create_task(self.execute([sleep(5000),
            dict(type="computer.text", text="obsolete"), finish]))
        await self.live.started.wait()
        session = self.live.session
        async with asyncio.timeout(1):
            while not session._interrupts:
                await asyncio.sleep(0)
            self.p.display.correction = (1, "New objective")
            self.p.display.steered.set()
            while not session._pending:
                await asyncio.sleep(0)
            key, submission = session._pending
            session._accept(SimpleNamespace(client_event_id=key, submission_id=submission))
            session.feed(dict(type="computer.text", text="updated"),
                         ink("FINAL: corrected"), unstamped=True)
            result = await task
        self.assertEqual(result["report"], "FINAL: corrected")
        self.p.step.assert_awaited_once_with({"type":"type", "text":"updated"})

    async def test_steer_during_input_drains_ack_once_before_corrected_action(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def step(action):
            entered.set()
            await release.wait()
            return 2.0

        self.p.step.side_effect = step
        task = asyncio.create_task(self.execute([
            dict(type="computer.text", text="in-flight"),
            dict(type="computer.text", text="obsolete")]))
        async with asyncio.timeout(1):
            await entered.wait()
            session = self.live.session
            self.p.display.correction = (1, "Revised objective")
            self.p.display.steered.set()
            while not session._pending:
                await asyncio.sleep(0)
            key, submission = session._pending
            session._accept(SimpleNamespace(client_event_id=key, submission_id=submission))
            session.feed(dict(type="computer.text", text="new"), finish, unstamped=True)
            await asyncio.sleep(0)
            self.assertEqual(self.p.step.await_count, 1)
            release.set()
            result = await task
        self.assertEqual(result["report"], "FINAL: verified")
        self.assertEqual([c.args[0]["text"] for c in self.p.step.await_args_list],
                         ["in-flight", "new"])

    async def test_clipboard_is_explicit_and_preserves_lines(self):
        task = asyncio.create_task(self.execute())
        await self.live.started.wait()
        literal = 'CLIPBOARD:["ordinary"]'
        lines = ['Café 🥭', '', '東京 "a" \\folder']
        self.live.session.feed(
            ink('CLIPBOARD:' + json.dumps(lines)),
            dict(type="computer.text", text=literal), finish, unstamped=True)
        result = await task
        self.assertEqual(result["report"], "FINAL: verified")
        self.assertEqual([c.args[0] for c in self.p.step.await_args_list], [
            {"type":"clipboard", "text":"\n".join(lines)},
            {"type":"type", "text":literal}])

    async def test_invalid_clipboard_never_becomes_input_or_report(self):
        args = ["bad", "[]", '[""]', '[3]', r'["\t"]', r'["\ud800"]', json.dumps(["茶"*1400])]
        result = await self.execute([*(ink("CLIPBOARD:"+v) for v in args), finish])
        self.assertEqual(result["report"], "FINAL: verified")
        self.p.step.assert_not_awaited()

    async def test_clipboard_rejection_does_not_type_or_retry(self):
        self.p.step.return_value = "clipboard_target_unavailable"
        await self.execute([ink('CLIPBOARD:["sample"]'), finish])
        self.p.step.assert_awaited_once_with({"type":"clipboard", "text":"sample"})
        self.assertEqual(self.live.results[0][1], "skipped")

    async def test_expired_report_with_and_without_stop(self):
        for suffix in ([], [dict(type="computer.stop")]):
            task = asyncio.create_task(self.execute())
            await self.live.started.wait()
            session = self.live.session
            for _ in range(65):
                session.frames.record(VideoFrame(4, 4), 0)
            self.assertIsNone(session.frames.lookup(session.ref))
            report = "FINAL: " + "item " * 1200 + "end"
            session.feed(ink(report, "999,999"), *suffix)
            self.assertEqual((await task)["report"], report)
            self.live.started.clear()
        self.p.step.assert_not_awaited()

    async def test_frame_history_boundary_only_affects_gestures(self):
        for newer in (63, 64):
            self.live.started.clear()
            task = asyncio.create_task(self.execute())
            await self.live.started.wait()
            session = self.live.session
            for i in range(newer):
                stamp = session.frames.record(VideoFrame(400, 800), 0)
                session.bind(stamp, (i + 2, 1, 1))
            session.feed(move(100, 200), click, finish)
            result = await task
            self.assertEqual(result["actions"], int(newer == 63))
            self.assertEqual(result["report"], "FINAL: verified")
        self.p.step.assert_awaited_once_with(dict(type="tap", x=250, y=250))

    async def test_unstamped_control_messages(self):
        task = asyncio.create_task(self.execute())
        await self.live.started.wait()
        session = self.live.session
        session.feed(sleep(5.5),
                     dict(type="computer.press", key="Home"), finish, unstamped=True)
        self.assertEqual((await task)["actions"], 1)
        self.assertEqual([c.args[0] for c in self.p.step.await_args_list], [dict(type="home")])
        self.assertEqual([r[1] for r in self.live.results],
                         ["succeeded", "succeeded", "succeeded"])

    async def test_spotlight_and_direct_typing(self):
        def press(key):
            return dict(type="computer.press", key=key)
        result = await self.execute([press("Cmd+Space"), press("cmd+a"),
                                     dict(type="computer.text", text="Phone Lab"),
                                     press("cmd+tab"), press("Return"), finish])
        self.assertEqual(result["actions"], 2)
        self.assertEqual([c.args[0] for c in self.p.step.await_args_list],
                         [dict(type="spotlight"),
                          dict(type="type", text="Phone Lab")])

    async def test_spotlight_hotkey_and_modifier_chord(self):
        result = await self.execute([
            dict(type="computer.hotkey", name="spotlight"),
            dict(type="computer.hold", key="Command"),
            dict(type="computer.press", key="space"),
            dict(type="computer.release", key="Command"), finish])
        self.assertEqual(result["actions"], 2)
        self.assertEqual([c.args[0]["type"] for c in self.p.step.await_args_list],
                         ["spotlight", "spotlight"])
        self.assertTrue(all(r[1] == "succeeded" for r in self.live.results))

    async def test_editing_shortcuts_cannot_issue_input(self):
        await self.execute([
            dict(type="computer.hotkey", name="select_all"),
            dict(type="computer.hotkey", name="cmd_a"),
            dict(type="computer.press", key="command+a"),
            dict(type="computer.hold", key="Command"),
            dict(type="computer.press", character="a"),
            dict(type="computer.release", key="Command"), finish])
        self.p.step.assert_not_awaited()

    async def test_modifier_cannot_leak_to_unrelated_press(self):
        await self.execute([dict(type="computer.hold", key="cmd"), sleep(1),
                            dict(type="computer.press", key="a"),
                            dict(type="computer.hotkey", name="paste"), finish])
        self.p.step.assert_not_awaited()

    async def test_text_and_shortcuts_do_not_require_frame_history(self):
        task = asyncio.create_task(self.execute())
        await self.live.started.wait()
        session = self.live.session
        for _ in range(65):
            session.frames.record(VideoFrame(4, 4), 0)
        session.feed(dict(type="computer.press", key="cmd+space"))
        session.feed(dict(type="computer.hotkey", name="spotlight"),
                     dict(type="computer.text", text="Café\n東京 🥭"), finish, unstamped=True)
        self.assertEqual((await task)["actions"], 3)
        self.assertEqual([c.args[0]["type"] for c in self.p.step.await_args_list],
                         ["spotlight", "spotlight", "type"])

    async def test_unstamped_help_interrupts(self):
        task = asyncio.create_task(self.execute([sleep(60000), move(1, 1), click]))
        await self.live.started.wait()
        self.live.session.feed(ink("HELP: owner"), unstamped=True)
        self.assertEqual(await task, {"status": "assistance", "help": "owner"})
        self.p.step.assert_not_awaited()

    async def test_visual_commands_still_require_reference(self):
        task = asyncio.create_task(self.execute())
        await self.live.started.wait()
        session = self.live.session
        session.frames.invalidate()
        session.feed(move(1, 2), click,
                     ink("ordinary annotation"), finish)
        self.assertEqual((await task)["report"], "FINAL: verified")
        self.assertEqual([r[1] for r in self.live.results], ["skipped"] * 3 + ["succeeded"])
        self.p.step.assert_not_awaited()

    async def test_text_previews_do_not_fill_consumer_queue(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def input_ack(action):
            entered.set()
            await release.wait()
            return 1.0

        self.p.step.side_effect = input_ack
        task = asyncio.create_task(self.execute([dict(type="computer.text", text="first")]))
        await asyncio.wait_for(entered.wait(), 1)
        session = self.live.session

        def deliver(*updates):
            session.seq += 1
            raw = json.dumps(dict(type="computer.commands", batch_seq=session.seq,
                                  updates=updates))
            session._dispatch(session._decode_message(raw), time.monotonic(), False)

        begin = dict(op="begin", command_id="draft", command_type="computer.text",
                     input_video_capture_ntp_ms=session.ref)
        delta = dict(op="delta", command_id="draft", field="text", append="a")
        deliver(begin, delta, delta)
        for _ in range(42):
            deliver(delta, delta, delta)
        self.assertTrue(session._queue.empty())
        deliver(dict(op="cancelled", command_id="draft"))
        self.assertIn("draft", session._cancelled)
        session.feed(dict(type="computer.text", text="second"), finish)
        release.set()
        self.assertEqual((await task)["actions"], 2)
        self.assertEqual([c.args[0]["text"] for c in self.p.step.await_args_list],
                         ["first", "second"])

    async def test_relative_sleep_between_actions(self):
        times = []

        async def step(action):
            await asyncio.sleep(0.02)
            times.append(time.monotonic())
            return 1.0

        self.p.step.side_effect = step
        result = await self.execute(
            [move(10, 10), click, sleep(250.0), click, sleep(250.5), click, finish]
        )
        self.assertEqual(result["actions"], 3)
        self.assertEqual([r[1] for r in self.live.results], ["succeeded"] * 7)
        for index, ms, before, after in [(2, 250, 0, 1), (4, 250.5, 1, 2)]:
            ack = self.live.results[index][2]
            self.assertGreaterEqual(ack - times[before], ms / 1000 - 0.001)
            self.assertLess(ack, times[after])

    async def test_stop_interrupts_sleep_and_cancels_queue(self):
        task = asyncio.create_task(self.execute([sleep(60000), move(10, 10), click]))
        await self.live.started.wait()
        self.live.session.feed(dict(type="computer.stop"))
        self.assertEqual((await asyncio.wait_for(task, 0.5))["status"], "incomplete")
        self.p.step.assert_not_awaited()
        self.assertNotIn("1.0", [r[0] for r in self.live.results])

    async def test_cancel_and_deadline(self):
        task = asyncio.create_task(self.execute([sleep(60000), move(10, 10), click]))
        await self.live.started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        with self.assertRaises(TimeoutError):
            await self.execute([sleep(60000), move(10, 10), click], timeout=0.03)
        self.p.step.assert_not_awaited()
        self.assertEqual(self.live.results, [])

    async def test_help_interrupts_sleep(self):
        task = asyncio.create_task(self.execute([sleep(60000), move(10, 10), click]))
        await self.live.started.wait()
        self.live.session.feed(ink("HELP: owner"))
        self.assertEqual((await asyncio.wait_for(task, 0.5))["status"], "assistance")
        self.p.step.assert_not_awaited()

    async def test_recovery_after_invalid_input(self):
        result = await self.execute(
            [
                sleep(-0.5),
                sleep(True),
                sleep("1"),
                dict(type="computer.click", button="other"),
                ink("FINAL: invalid", "bad"),
                move(2, 2),
                click,
            ],
            [finish],
        )
        self.assertEqual(result["actions"], 1)
        self.assertEqual(
            [s for _, s, _ in self.live.results], ["failed"] * 5 + ["succeeded"] * 3
        )
        self.assertEqual(result["report"], "FINAL: verified")
        for bad in (float("nan"), float("inf"), -float("inf")):
            with self.assertRaises(ProtocolError):
                self.live.session.feed(sleep(bad))

    async def test_fractional_move_and_queued_final(self):
        result = await self.execute(
            [move(10.2, 20.5), move(0.15, -0.25, "relative"), click], [finish]
        )
        self.assertEqual(result["status"], "reported")
        self.assertEqual(result["actions"], 1)
        point = self.p.step.await_args.args[0]
        self.assertAlmostEqual(point["x"], 25.875)
        self.assertAlmostEqual(point["y"], 25.3125)

    async def test_fractional_scroll(self):
        await self.execute(
            [move(200, 400), dict(type="computer.scroll", dx=7.5, dy=-60.5), finish]
        )
        path = self.p.step.await_args.args[0]
        self.assertAlmostEqual(path["to_x"] - path["x"], 7.5 * 0.775)
        self.assertAlmostEqual(path["to_y"] - path["y"], -60.5 * 0.775)

    async def test_sdk_valid_click_after_scroll_uses_bound_cursor(self):
        await self.execute([move(40, 80), dict(type="computer.scroll", dx=0, dy=-600),
                            move(80, 160), click, finish])
        self.assertEqual(self.p.step.await_count, 2)
        self.p.step.assert_awaited_with(dict(type="tap", x=200, y=200))
        self.assertTrue(all(status == "succeeded" for _, status, _ in self.live.results))

    async def test_timed_contacts(self):
        down = dict(type="computer.drag", button="left")
        up = dict(type="computer.release")
        await self.execute([move(40,80), down, sleep(1000.5), up,
                            move(40,80), down, sleep(250.5), move(80,40),
                            sleep(250), move(120,80), sleep(50), up, finish])
        hold, curve = [call.args[0] for call in self.p.step.await_args_list]
        self.assertEqual(hold, dict(type="stroke", points=[(100,100,0)], lift_ms=1000.5))
        self.assertEqual(curve["points"], [(100,100,0),(200,50,250.5),(300,100,500.5)])
        self.assertEqual(curve["lift_ms"], 550.5)
        self.assertEqual([status for _, status, _ in self.live.results], ["succeeded"]*13)

    async def test_untimed_curve_and_oversize_hold(self):
        down = dict(type="computer.drag", button="left")
        up = dict(type="computer.release")
        await self.execute([move(40,80), down, move(80,40), move(120,80), up,
                            move(40,80), down, sleep(60000), up, finish])
        self.p.step.assert_awaited_once()
        self.assertEqual(self.p.step.await_args.args[0], dict(type="stroke",
                         points=[(100,100,0),(200,50,130),(300,100,260)], lift_ms=380))

    async def test_drag_waits_for_release_outcome(self):
        self.p.step.return_value = "stream_changed"
        await self.execute(
            [
                move(15, 30),
                dict(type="computer.drag", button="left"),
                move(0.75, 10.25, "relative"),
                dict(type="computer.release"),
                finish,
            ]
        )
        self.p.step.assert_awaited_once()
        results = {k: status for k, status, _ in self.live.results}
        self.assertEqual((results["1.1"], results["1.3"]), ("skipped", "skipped"))

    async def test_sdk_interruption_retires_sleep_and_queue(self):
        task = asyncio.create_task(self.execute([sleep(60000), move(10, 10), click]))
        await self.live.started.wait()
        session = self.live.session
        session._dispatch(
            dict(type="computer.safety.started", check_id="a"), time.monotonic(), False
        )
        session._dispatch(
            dict(type="computer.safety.finished", check_id="a", outcome="allowed"),
            time.monotonic(),
            False,
        )
        await asyncio.sleep(0)
        session.feed(dict(type="computer.stop"))
        await asyncio.wait_for(task, 0.5)
        self.p.step.assert_not_awaited()
        self.assertNotIn("1.0", [r[0] for r in self.live.results])
        self.assertIn(("1.2", "skipped"), [(k, s) for k, s, _ in self.live.results])
