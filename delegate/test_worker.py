"""Local WebRTC peer. No credentials or phone required."""
import asyncio
import json
import time
import unittest
from unittest.mock import patch
from aiortc import RTCPeerConnection, RTCConfiguration, RTCSessionDescription
from PIL import Image
from skydive.client import Answer
from skydive.frame_timing import FrameIndex
from worker import offer, run
from phone import Phone

class TestWorker(unittest.IsolatedAsyncioTestCase):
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

        instruction = "Read the display"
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
                        screen.tap, 10, live=live, scroll=screen.scroll,
                    )
                )
        return task.result()

    async def test_fractional_peer(self):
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
        from unittest.mock import AsyncMock, call

        phone = Phone()
        phone.image = Image.new("RGB", (438, 950), "red")
        phone.display.publish(1, 1, 1, phone.image)
        phone.display.ready.set()
        phone.tap = AsyncMock(return_value=1.2)
        await self.exchange(phone, "rotation", live=phone.continuous)
        self.assertEqual(phone.tap.await_args_list, [call(500, 500), call(500, 500)])

    async def test_skip_is_sent_to_peer_without_replaying(self):
        from unittest.mock import AsyncMock
        import time

        phone = Phone()
        phone.image = Image.new("RGB", (540,960), "white")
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
        phone.image = Image.new("RGB", (540,960), "white")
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

    async def test_typing_dispatch_timing(self):
        from types import SimpleNamespace
        from io import StringIO
        phone = Phone()
        phone.display.binding = {"stream": "sample"}
        timing = SimpleNamespace(rows={7: {"ready_ms": 120}}, ms=lambda: 157)
        phone.continuous.session = SimpleNamespace(command_id=7, timing=timing)
        with patch("sys.stdout", new_callable=StringIO) as out, patch(
            "sys.stdin", StringIO('{"outcome":"executed","input_start":3.5}\n')
        ):
            self.assertEqual(await phone.type_text("example"), 3.5)
        message = json.loads(out.getvalue())
        self.assertEqual(message["ready_to_dispatch_ms"], 37)
        self.assertEqual(message["action"], {"type": "type", "text": "example"})

    async def test_command_timing(self):

        phone = Phone()
        phone.image = Image.new("RGB", (540,960), "white")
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

    def test_tools(self):
        self.assertIn("ink", offer()._session["computer"]["drawing"]["supported"])


if __name__ == "__main__":
    unittest.main()
