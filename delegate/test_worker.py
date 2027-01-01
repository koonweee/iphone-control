"""Local peer and disposable mock only. No account, desktop or phone."""

import asyncio
import base64
import io
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import patch

import aiohttp
from aiortc import RTCPeerConnection, RTCConfiguration, RTCSessionDescription
from PIL import Image
from skydive.client import Answer
from skydive.frame_timing import FrameIndex

from feedback import Feedback
from live import LiveFrames
from probe import Card
from lab_worker import offer, run
from worker import final

ROOT = Path(__file__).resolve().parents[1]


class Mock:
    async def call(self, tool, **args):
        req = dict(
            jsonrpc="2.0",
            id=1,
            method="tools/call",
            params=dict(name="iphone_" + tool, arguments=args),
        )
        async with self.http.post(self.url, json=req, allow_redirects=False) as resp:
            resp.raise_for_status()
            result = (await resp.json())["result"]
        if result.get("isError"):
            raise RuntimeError("mock rejected operation")
        if tool == "finish":
            return
        info, image = result["content"][:2]
        meta = json.loads(info["text"])
        if meta["backend"] != "mock":
            raise RuntimeError("unexpected backend")
        self.sid, self.obs = meta["session_id"], meta["observation_id"]
        self.image = Image.open(io.BytesIO(base64.b64decode(image["data"]))).convert(
            "RGB"
        )
        self.image = self.image.resize((390, 844))

    async def tap(self, x, y):
        obs, self.obs = self.obs, None
        await self.call(
            "act",
            session_id=self.sid,
            observation_id=obs,
            actions=[dict(type="tap", x=x, y=y)],
        )


class TestWorker(unittest.IsolatedAsyncioTestCase):
    async def mock(self, smoke=False):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "token"
        token = secrets.token_hex(32)
        path.write_text(token)
        path.chmod(0o600)
        env = dict(
            BACKEND="mock",
            AUTH_MODE="local",
            PORT=str(port),
            BIND="127.0.0.1",
            TOKEN_FILE=str(path),
            MAX_EDGE="844",
        )
        proc = subprocess.Popen(
            [ROOT / "target/debug/iphone-control"],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(proc.wait, 5)
        self.addCleanup(proc.terminate)
        mock = Mock()
        mock.url = f"http://127.0.0.1:{port}/mcp"
        mock.http = aiohttp.ClientSession(
            headers={
                "Authorization": "Bearer " + token,
                "Accept": "application/json, text/event-stream",
            }
        )
        self.addAsyncCleanup(mock.http.close)
        for _ in range(100):
            self.assertIsNone(proc.poll())
            try:
                async with mock.http.get(f"http://127.0.0.1:{port}/health") as response:
                    response.raise_for_status()
                    break
            except aiohttp.ClientConnectionError:
                await asyncio.sleep(0.05)
        else:
            self.fail("mock startup timed out")
        if smoke:
            await asyncio.to_thread(
                subprocess.run,
                [sys.executable, "tests/smoke.py"],
                cwd=ROOT,
                env=env,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            return
        await mock.call("start", app="org.example.fixture0")
        self.addAsyncCleanup(mock.call, "finish", session_id=mock.sid)
        return mock

    async def exchange(self, screen, scenario, *, live=None):
        if hasattr(screen, "display") and screen.display.latest:
            async def capture():
                while True:
                    await asyncio.sleep(1/15)
                    n,t,img = screen.display.latest
                    screen.display.publish(n+1,t,t,img)
            producer = asyncio.create_task(capture())
            self.addCleanup(producer.cancel)
        pc = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        self.addAsyncCleanup(pc.close)
        incoming = asyncio.Queue()
        marks = []
        record = FrameIndex.record

        # Share only the frame reference with the test peer in lieu of parsing SEI.
        def observe(index, frame, generation):
            stamp = record(index, frame, generation)
            marks.append(stamp.capture_ms)
            return stamp

        async def signal(offer):
            await pc.setRemoteDescription(RTCSessionDescription(offer.sdp, "offer"))
            self.dc = dc = pc.createDataChannel(
                offer.label, negotiated=True, id=offer.channel_id
            )
            dc.on("message", lambda raw: incoming.put_nowait(json.loads(raw)))
            dc.on(
                "open",
                lambda: dc.send(
                    json.dumps(
                        dict(type="session.created", session={"id": "local-session"})
                    )
                ),
            )
            await pc.setLocalDescription(await pc.createAnswer())
            return Answer(pc.localDescription.sdp, session_id="local-session")

        instruction = (
            "Read the display" if not isinstance(screen, Mock) else "Toggle once"
        )

        async def peer():
            while (message := await incoming.get())["type"] != "input.text.append":
                pass
            self.assertEqual(message["text"], instruction)
            self.dc.send(
                json.dumps(
                    dict(
                        type="input.accepted",
                        delivery="inference_transport",
                        client_event_id=message["event_id"],
                        submission_id=message["submission_id"],
                    )
                )
            )
            video = next(
                r.track
                for r in pc.getReceivers()
                if r.track and r.track.kind == "video"
            )
            frame = await video.recv()
            self.assertEqual((frame.width, frame.height), screen.image.size)
            seq = 0

            def send(*commands, stale=False):
                nonlocal seq
                seq += 1
                updates = [
                    dict(
                        op="ready",
                        command_id=f"id-{seq}-{i}",
                        command=cmd,
                        input_video_capture_ntp_ms=1 if stale else marks[-1],
                    )
                    for i, cmd in enumerate(commands)
                ]
                self.dc.send(
                    json.dumps(
                        dict(type="computer.commands", batch_seq=seq, updates=updates)
                    )
                )

            stop = dict(type="computer.stop")
            ink = dict(
                type="computer.ink", tool="text1", points=["40,40"], text="green"
            )
            if scenario == "rotation":
                for i, size in enumerate([(950, 438), (438, 950)], 2):
                    screen.display.boundary = i
                    screen.display.publish(i, i, i, Image.new("RGB", size, "blue"))
                    while True:
                        received = await video.recv()
                        if (received.width, received.height) == size:
                            break
                    send(dict(type="computer.move", x={"absolute": size[0] // 2},
                              y={"absolute": size[1] // 2}),
                         dict(type="computer.click", button="left"))
                    for _ in range(2):
                        self.assertEqual((await incoming.get())["results"][0]["status"], "succeeded")
                send(ink, stop)
            elif scenario in ("pair", "drag"):
                move = dict(
                    type="computer.move", x={"absolute": 272}, y={"absolute": 580}
                )
                click = dict(type="computer.click", button="left")
                if scenario == "pair":
                    send(move, click, click)
                else:
                    send(
                        move,
                        dict(type="computer.drag", button="left"),
                        dict(
                            type="computer.move",
                            x={"absolute": 101},
                            y={"absolute": 200},
                        ),
                        dict(type="computer.release", button="left"),
                    )
                for _ in range(3 if scenario == "pair" else 4):
                    reply = await incoming.get()
                    self.assertEqual(reply["results"][0]["status"], "succeeded")
                await video.recv()
                send(ink, stop)
            elif scenario == "tap":

                def green(frame):
                    r, g, _ = frame.to_image().getpixel((272, 580))
                    return g > r

                self.assertFalse(green(frame))
                send(
                    dict(
                        type="computer.move", x={"absolute": 272}, y={"absolute": 580}
                    ),
                    dict(type="computer.click", button="left"),
                )
                while not green(await video.recv()):
                    pass
                send(ink, stop)
            elif scenario == "fractional":
                import time
                start = time.monotonic()
                send(dict(type="computer.sleep", ms=250.5),
                     dict(type="computer.move", x={"absolute": 10.25}, y={"absolute": 20.5}),
                     dict(type="computer.click", button="left"))
                for i in range(3):
                    reply = (await incoming.get())["results"][0]
                    self.assertEqual(reply["status"], "succeeded")
                    self.assertEqual(reply["command_id"], f"id-1-{i}")
                    self.assertGreaterEqual(time.monotonic() - start, .2495)
                send(dict(ink, text="FINAL: received"), stop)
            elif scenario == "invalid_after_tap":
                send(dict(type="computer.move", x={"absolute": 272}, y={"absolute": 580}),
                     dict(type="computer.click", button="left"))
                for _ in range(2):
                    self.assertEqual((await incoming.get())["results"][0]["status"], "succeeded")
                send(dict(type="computer.click", button="invalid_private_value"))
                failure = (await incoming.get())["results"][0]
                self.assertEqual((failure["status"], failure["code"]), ("failed","invalid_command"))
                send(dict(ink,text="FINAL: recovered"),stop)
            elif scenario == "timing":
                move = dict(type="computer.move", x={"absolute": 272}, y={"absolute": 580})
                click = dict(type="computer.click", button="left")
                send(click, stale=True)
                self.assertEqual((await incoming.get())["results"][0]["status"], "skipped")
                send(move, click)
                await screen.started.wait()
                send(move, click)
                send(dict(ink, text="FINAL private"), stop)
            elif scenario == "skip":
                send(dict(type="computer.move", x={"absolute": 272}, y={"absolute": 580}),
                     dict(type="computer.click", button="left"))
                await incoming.get()
                outcome = (await incoming.get())["results"][0]
                self.assertEqual(outcome["status"], "skipped")
                self.assertEqual(outcome["code"], "stream_changed")
                await video.recv()
                send(dict(ink, text="FINAL skipped"), stop)
            elif scenario == "unfinished":
                send(dict(ink, text="not FINAL yet"), stop)
            elif scenario == "answer_only":
                send(ink)
            elif scenario == "expired_report":
                send(dict(ink, text="FINAL: " + "item " * 1100 + "end"), stop, stale=True)
            elif scenario == "stale":
                send(ink, stop, stale=True)
            elif scenario == "confirm":
                send(dict(type="computer.confirm"))
            elif scenario == "wrong_channel":
                send(dict(type="computer.text", text="green"), stop)
            elif scenario == "hangup":
                send(ink, dict(type="computer.hangup"))
            elif scenario == "receipt":
                send(stop)

        with (
            patch.object(FrameIndex, "record", observe),
            patch("aioice.ice.get_host_addresses", return_value=["127.0.0.1"]),
        ):
            async with asyncio.timeout(12), asyncio.TaskGroup() as group:
                group.create_task(peer())
                task = group.create_task(
                    run(
                        signal,
                        screen,
                        instruction,
                        getattr(screen, "tap", None),
                        live=live,
                        done=(lambda lines: bool(lines and final(lines[-1])))
                        if scenario in ("skip", "unfinished") else None,
                        budget=4 if scenario in ("pair", "drag", "rotation") else 1,
                        verify=(lambda text: text == "green")
                        if scenario == "answer_only"
                        else None,
                    )
                )
        return task.result()

    @unittest.skipUnless(
        os.getenv("DELEGATE_SMOKE") == "1", "optional relay regression"
    )
    async def test_smoke(self):
        await self.mock(smoke=True)

    @unittest.skipUnless(
        os.getenv("DELEGATE_LIVE_MOCK") == "1", "explicit live synthetic session only"
    )
    async def test_live_mock(self):
        from skydive.login import credential

        if not credential():
            self.fail("Skydive login required")
        mock = await self.mock()

        def green():
            r, g, _ = mock.image.getpixel((272, 580))
            return g > r

        self.assertFalse(green())
        initial = mock.obs
        result = await run(
            offer(),
            mock,
            "Move the cursor to the center of the orange circle and left click once. "
            "Wait for the screen to change. Report only the new color in English using text1.",
            mock.tap,
            verify=lambda text: green() and text.lower().strip(" .") == "green",
        )
        self.assertEqual(result["actions"], 1)
        self.assertTrue(initial != mock.obs and green())
        self.assertEqual(result["status"], "verified")

    async def test_tap(self):
        mock = await self.mock()
        result = await self.exchange(mock, "tap")
        self.assertEqual(result, dict(status="reported", report="green", actions=1))

    async def test_realtime_tap(self):
        mock = await self.mock()
        mock.calls = Counter()
        mock.feedback = Feedback()
        result = await self.exchange(mock, "tap", live=LiveFrames(mock))
        self.assertTrue(any("sent" in item for item in mock.feedback.frames.values()))
        self.assertEqual(len(mock.feedback.actions), 1)
        self.assertEqual(result, dict(status="reported", report="green", actions=1))
        self.assertGreaterEqual(mock.calls["background"], 1)
        self.assertGreaterEqual(mock.calls["settle_samples"], 1)

    async def test_direct_peer(self):
        for case in ("pair", "drag"):
            mock = await self.mock()
            mock.calls = Counter()
            mock.feedback = Feedback()
            live = LiveFrames(mock)
            live.direct = True
            calls = []

            async def record(*coords):
                calls.append(coords)
                await mock.tap(*coords[:2])

            mock.drag = mock.double_tap = record
            result = await self.exchange(mock, case, live=live)
            self.assertEqual(result["actions"], 2 if case == "pair" else 1)
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(calls[0]), 2 if case == "pair" else 4)
            if case == "drag":
                self.assertLess(calls[0][2], calls[0][0])
                self.assertLess(calls[0][3], calls[0][1])

    async def test_fractional_peer(self):
        from phone import Phone
        from unittest.mock import AsyncMock

        phone = Phone()
        phone.image = Image.new("RGB", (400, 800))
        phone.display.publish(1, 1, 1, phone.image)
        phone.display.ready.set()
        phone.tap = AsyncMock(return_value=1.2)
        result = await self.exchange(phone, "fractional", live=phone.continuous)
        self.assertEqual(result["report"], "FINAL: received")
        phone.tap.assert_awaited_once_with(25.625, 25.625)

    async def test_rotation(self):
        from phone import Phone
        from unittest.mock import AsyncMock, call

        phone = Phone()
        phone.image = Image.new("RGB", (438, 950), "red")
        phone.display.publish(1, 1, 1, phone.image)
        phone.display.ready.set()
        phone.tap = AsyncMock(return_value=1.2)
        await self.exchange(phone, "rotation", live=phone.continuous)
        self.assertEqual(phone.tap.await_args_list, [call(500, 500), call(500, 500)])

    async def test_verified_without_stop(self):
        result = await self.exchange(Card(), "answer_only")
        self.assertEqual(result["status"], "verified")

    async def test_skip_is_sent_to_peer_without_replaying(self):
        from phone import Phone
        from unittest.mock import AsyncMock
        import time

        phone = Phone()
        phone.image = Card().image
        phone.display.ready.set()
        phone.tap = AsyncMock(return_value="stream_changed")

        async def frame():
            phone.display.latest = (1, time.monotonic(), phone.image)
            await asyncio.sleep(0.03)
            return phone.display.latest

        phone.continuous.pull = frame
        result = await self.exchange(phone, "skip", live=phone.continuous)
        self.assertEqual(result, dict(status="reported", report="FINAL skipped", actions=0))
        phone.tap.assert_awaited_once()

    async def test_invalid_command_after_tap(self):
        from phone import Phone, command_timing
        from unittest.mock import AsyncMock

        phone = Phone()
        phone.image = Card().image
        phone.display.ready.set()
        phone.display.publish(1, 51, 51, phone.image)
        phone.tap = AsyncMock(return_value=51.125)
        result = await self.exchange(phone, "invalid_after_tap", live=phone.continuous)
        self.assertEqual(result["report"], "FINAL: recovered")
        phone.tap.assert_awaited_once()
        rows = command_timing(phone)
        self.assertEqual(rows[1]["input_start_ms"], 125)
        self.assertEqual(rows[2]["result"], "invalid_command")
        self.assertNotIn("private", json.dumps(rows))

    async def test_command_timing(self):
        from phone import Phone

        phone = Phone()
        phone.image = Card().image
        phone.started = asyncio.Event()
        phone.display.ready.set()
        phone.display.publish(1, 51, 51, phone.image)

        async def slow_tap(*args):
            phone.started.set()
            await asyncio.sleep(.25)
            return 51.125

        phone.tap = slow_tap
        await self.exchange(phone, "timing", live=phone.continuous)
        rows = list(phone.continuous.session.timing.rows.values())
        self.assertNotIn("private", json.dumps(rows))
        self.assertEqual(rows[0]["result"], "sdk_frame_missing")
        self.assertEqual(rows[2]["result"], "pending_interrupt")
        self.assertEqual(rows[2]["input_start_ms"], 125)
        self.assertEqual(rows[4]["result"], "queued_interrupt")
        self.assertEqual(rows[-2]["kind"], "final")
        self.assertEqual(rows[-2]["capture_ms"], 0)
        self.assertLess(rows[-2]["ready_ms"], rows[2]["ack_ms"])
        self.assertEqual(rows[-1]["kind"], "stop")

    async def test_report_survives_missing_frame_over_webrtc(self):
        result = await self.exchange(Card(), "expired_report")
        self.assertEqual(result["status"], "reported")
        self.assertEqual(result["report"], "FINAL: " + "item " * 1100 + "end")
        self.assertEqual(result["actions"], 0)

    async def test_unfinished_report(self):
        result = await self.exchange(Card(), "unfinished")
        self.assertEqual(result["status"], "incomplete")

    async def test_incomplete(self):
        for case in ("receipt", "stale", "wrong_channel", "hangup", "confirm"):
            with self.subTest(case=case):
                result = await self.exchange(Card(), case)
                self.assertEqual(
                    result["status"],
                    "confirmation_required" if case == "confirm" else "incomplete",
                )
                self.assertEqual(result["actions"], 0)

    def test_tools(self):
        self.assertIn("ink", offer()._session["computer"]["drawing"]["supported"])


if __name__ == "__main__":
    unittest.main()
