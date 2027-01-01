"""Exercise SDK shutdown and reporting with fake transport, no device access."""
import asyncio
import json
import time
import unittest
from skydive.actions import ProtocolError, RemoteError, CloseReason, SessionClosed
from skydive import SkydiveSession
from test_commands import Peer, move
from worker import TypedSession, run
from phone import Phone, failure_message


class ChannelPeer(Peer):
    _report = TypedSession._report

    def _send(self, event):
        if self._channel.readyState != "open" or self._closed:
            return SkydiveSession._send(self, event)
        return event.event_id


class Diagnostics(unittest.IsolatedAsyncioTestCase):
    async def attempt(self, interrupt):
        phone = Phone()
        live = phone.continuous
        live.started = asyncio.Event()
        live.batches = []
        live.session_type = ChannelPeer
        phone.display.latest = (1, time.monotonic(), None)
        calls = []

        async def step(action):
            calls.append(action["type"])
            interrupt(live.session)
            return time.monotonic()

        phone.step = step
        task = asyncio.create_task(run(None, phone, "private", phone.tap, 2,
                                       scroll=phone.scroll, live=live))
        await live.started.wait()
        session = live.session
        session.feed(move(30, 50), dict(type="computer.drag", button="left"),
                     move(20, 40), dict(type="computer.release"))
        with self.assertRaises(Exception) as caught:
            await task
        self.assertEqual(calls, ["drag"])
        exc = caught.exception
        exc.rtc_events = session.rtc_events
        exc.rtc_cause = session.rtc_cause
        data = failure_message(exc)
        self.assertNotIn("private", json.dumps(data))
        self.assertIn("result_send_failed", [e["event"] for e in data["rtc"]])
        return data

    async def test_channel_closes_during_drag(self):
        result = await self.attempt(lambda s: setattr(s._channel, "readyState", "closed"))
        self.assertEqual(result["failure"], "channel_not_open")
        self.assertEqual(result["rtc"][0]["channel"], "closed")

    async def test_session_end_precedes_result_error(self):
        result = await self.attempt(lambda s: s._dispatch(
            SessionClosed(CloseReason.SERVER_CLOSED), time.monotonic(), False))
        self.assertEqual(result["failure"], "server_closed")
        self.assertEqual(result["rtc"][0]["event"], "server_closed")

    async def test_transport_failure(self):
        result = await self.attempt(lambda s: s._connection_changed("failed"))
        self.assertEqual(result["failure"], "peer_disconnected")

    async def test_sdk_and_remote_errors(self):
        for error, code in [(ProtocolError("private"), "sdk_protocol_error"),
                            (ProtocolError("consumer queue full"), "queue_full"),
                            (RemoteError("private", "private", None, None), "remote_error")]:
            result = await self.attempt(lambda s: s._fail(error))
            self.assertEqual(result["failure"], code)
            self.assertEqual(result["rtc"][0]["cause"], code)
