"""Use only fake grants and in-memory displays. No sign-in or network."""

import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
import weakref
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from phone import Phone, Video, failure, main, serve
from renew import CLIENT_ID, ISSUER, save
from skydive.signaling import SignalingError


class WarmWorker(unittest.TestCase):
    def test_assistance_terminates_segment(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from worker import Operation, TypedSession, PhoneActions

        for text, expected in [("HELP: Sign in.", "Sign in."), ("HELP:", ""), (None, "")]:
            session = Mock(_space=PhoneActions(), direct=False, timing=None, trace=None, can_assist=True, lines=[])
            command = ({"type": "computer.ink", "tool": "text1", "text": text, "points":["1,2"]}
                       if text else {"type": "computer.confirm"})
            update = SimpleNamespace(op=Operation.READY, command=command, capture_ms=1,command_type=None)
            session.frames.lookup.return_value = SimpleNamespace(width=8,height=8)
            batch = SimpleNamespace(updates=[update])
            TypedSession._deliver(session, batch, 0)
            session._begin_shutdown.assert_called_once()
            self.assertEqual(session.help, expected)
            self.assertFalse(session.lines)

    def test_help_requires_prefix_and_survives_prior_lines(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from worker import Operation, TypedSession, PhoneActions, SkydiveSession

        session = object.__new__(TypedSession)
        session.direct, session.can_assist = False, True
        session._space = PhoneActions()
        session.frames, session._begin_shutdown = Mock(), Mock()
        session.frames.lookup.return_value = SimpleNamespace(width=8,height=8)
        session.lines, session.help = ["note"] * 8, None
        with patch.object(SkydiveSession, "_deliver"):
            for text in ["no HELP: here", "HELP", "HELP: Check the screen"]:
                command = {"type":"computer.ink", "tool":"text1", "text":text, "points":["1,2"]}
                update = SimpleNamespace(op=Operation.READY, command=command, capture_ms=1,command_type=None)
                TypedSession._deliver(session, SimpleNamespace(updates=[update]), 0)
        session._begin_shutdown.assert_called_once()
        self.assertEqual(session.help, "Check the screen")

    def test_fresh_session_state(self):
        # Exercise the actual worker entry point twice, replacing only video
        # transport and the external signaling call.
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        refs = []
        sessions = []
        tokens = []
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "skydive.json"

            def write(token):
                save(
                    path,
                    {
                        "issuer": ISSUER,
                        "client_id": CLIENT_ID,
                        "access_token": token,
                        "expires_at": time.time() + 600,
                    },
                )

            @asynccontextmanager
            async def open_video(video, cfg):
                self.assertIsNone(video.latest)
                self.assertIsNone(video.stream)
                self.assertTrue(all(ref() is None for ref in refs))
                video.latest = object()
                video.binding = {"stream": cfg["stream"]}
                refs.append(weakref.ref(video))
                yield

            async def model(signal, phone, *args, **kwargs):
                phone.continuous.session = SimpleNamespace(rtc_events=[], rtc_cause=None)
                self.assertIsInstance(phone, Phone)
                self.assertTrue(phone.can_assist)
                if sessions:
                    self.assertEqual(phone.shortcuts, set())
                else:
                    self.assertEqual(phone.shortcuts, {"1", "2"})
                    for invalid in ["0", "01", "3", "-1", "", "１"]:
                        self.assertNotIn(invalid, phone.shortcuts)
                self.assertNotIn("budget", kwargs)
                self.assertTrue(all(loop.is_closed() for loop in sessions))
                sessions.append(asyncio.get_running_loop())
                tokens.append(os.environ["SKYDIVE_TOKEN"])
                write("second")
                return {"status": "reported", "report": "FINAL test"}

            write("first")
            lines = "".join(
                "begin\n"
                + json.dumps(
                    {
                        "names": ["A", "B"] if i == 1 else [],
                        "instruction": "test",
                        "stream": i,
                    }
                )
                + "\n"
                for i in [1, 2]
            )
            output = StringIO()
            with (
                patch.dict(os.environ, {"HOME": tmp}, clear=True),
                patch.object(sys, "argv", ["phone.py", "--warm"]),
                patch.object(sys, "stdin", StringIO(lines)),
                patch.object(Video, "open", open_video),
                patch("phone.run", model),
                redirect_stdout(output),
            ):
                serve(main)
                self.assertNotIn("SKYDIVE_TOKEN", os.environ)
            results = output.getvalue().splitlines()
            self.assertEqual(results[::3], ["ready", "ready"])
            self.assertEqual(results[2::3], ["idle", "idle"])
            self.assertEqual([json.loads(r)["stream"] for r in results[1::3]], [1, 2])
            self.assertEqual(tokens, ["first", "second"])
            self.assertTrue(all(ref() is None for ref in refs))

    def test_worker_failure_preserves_timing(self):
        from contextlib import asynccontextmanager
        from types import SimpleNamespace

        @asynccontextmanager
        async def opened(video, cfg):
            try:
                yield
            except Exception as exc:
                raise ExceptionGroup("private", [exc]) from None

        rows = {1: dict(kind="click", result="invalid_command", ready_ms=200)}
        async def model(signal, phone, *args, **kwargs):
            phone.continuous.session = SimpleNamespace(timing=SimpleNamespace(rows=rows), rtc_events=[], rtc_cause=None)
            raise ValueError("action validation failed")

        cfg = dict(names=[], instruction="private")
        output = StringIO()
        with (
            patch.object(sys, "argv", ["phone.py", "--warm"]),
            patch.object(sys, "stdin", StringIO("begin\n" + json.dumps(cfg) + "\n")),
            patch.object(Video, "open", opened),
            patch("phone.access", return_value="fake"),
            patch("phone.credential", return_value=True),
            patch("phone.run", model),
            patch.dict(os.environ, {}, clear=True),
            redirect_stdout(output),
        ):
            serve(main)
        ready, result = output.getvalue().splitlines()
        self.assertEqual(ready, "ready")
        message = json.loads(result)
        self.assertEqual(message["failure"], "sdk_validation_failed")
        self.assertEqual(message["timing"], [rows[1]])
        self.assertEqual(message["rtc"][-1]["event"], "worker_exception")
        self.assertEqual(message["rtc"][-1]["exception"], "ValueError")
        self.assertNotIn("private", result)

    def test_safe_failure(self):
        self.assertEqual(failure(SignalingError(401)), "credential_unavailable")
        self.assertEqual(failure(SignalingError(503)), "negotiation_failed")
        self.assertEqual(failure(RuntimeError("private content")), "worker_error")
        self.assertEqual(failure(ValueError("source expired")), "source_expired")


if __name__ == "__main__":
    unittest.main()
