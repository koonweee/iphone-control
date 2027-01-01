"""No device or network needed."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch
import jsonschema
from bridge import Lab, describe


class Guards(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.lab = Lab("fixture", lambda history, report: {})
        self.lab.sid = "owner"
        self.lab.obs = "current"
        self.args = dict(
            session_id="owner",
            observation_id="current",
            actions=[dict(type="delegate", instruction="read")],
        )

    async def test_scroll_spans(self):
        for span, lo, hi in ((465, 325, 790), (620, 245, 865), (700, 200, 900)):
            lab = Lab("fixture", lambda *_: {}, scroll_span=span)
            lab.step = AsyncMock()
            await lab.scroll(-1)
            lab.step.assert_awaited_once_with(
                dict(type="drag", x=510, y=hi, to_x=510, to_y=lo)
            )
            lab.step.reset_mock()
            await lab.scroll(1)
            lab.step.assert_awaited_once_with(
                dict(type="drag", x=510, y=lo, to_x=510, to_y=hi)
            )

    async def test_owner_stop(self):
        started = asyncio.Event()

        async def wait(_):
            started.set()
            await asyncio.Future()

        self.lab.delegate = wait
        self.lab.call = AsyncMock(return_value={"content": [{"text": "released"}]})
        task = asyncio.create_task(self.lab.handle("iphone_act", self.args))
        await asyncio.wait_for(started.wait(), 1)
        for name, args in (
            ("iphone_finish", dict(session_id="other")),
            ("iphone_act", self.args),
        ):
            with self.assertRaises(ValueError):
                await self.lab.handle(name, args)
        self.assertFalse(task.done())
        await self.lab.handle("iphone_finish", dict(session_id="owner"))
        with self.assertRaises(ValueError):
            await task
        self.lab.call.assert_awaited_once_with(
            "finish", session_id="owner", destination="current"
        )
        self.assertIsNone(self.lab.obs)

    async def test_no_repeat(self):
        self.lab.call = AsyncMock()
        with (
            patch("bridge.credential", return_value=True),
            patch("bridge.run", side_effect=ConnectionError) as remote,
        ):
            with self.assertRaises(ConnectionError):
                await self.lab.handle("iphone_act", self.args)
            with self.assertRaises(ValueError):
                await self.lab.handle("iphone_act", self.args)
            self.assertEqual(remote.await_count, 1)

    async def test_stale_or_wrong_session(self):
        self.lab.delegate = AsyncMock()
        for extra in (
            dict(session_id="other"),
            dict(observation_id="previous"),
            dict(actions=self.args["actions"] * 2),
        ):
            with self.assertRaises(ValueError):
                await self.lab.handle("iphone_act", self.args | extra)
        self.lab.delegate.assert_not_called()

    async def test_delegate_rejects_missing_or_unsafe_capture(self):
        self.lab.active = asyncio.current_task()
        for visible in (
            {},
            {"status": "unavailable"},
            {"status": "blocked", "items": []},
            {"status": "ok", "items": [{"label": "unexpected"}]},
            {"status": "ok", "safety_only": True, "items": []},
        ):
            meta = dict(
                session_id="owner",
                screen_points=dict(app="fixture"),
                backend="runner",
                orientation="portrait",
                crop=[0, 0, 1000, 1000],
                visible=visible,
            )
            self.lab.obs = "prior"
            self.lab.rpc = AsyncMock(
                return_value={
                    "content": [{"text": json.dumps(meta)}, {"type": "image"}]
                }
            )
            with self.assertRaises(ValueError):
                await self.lab.call("observe", session_id="owner")
            self.assertIsNone(self.lab.obs)
            self.assertEqual(
                self.lab.rpc.await_args.args[1]["arguments"]["view"],
                {"safety_only": True},
            )

    async def test_native_requires_positive_sample_count(self):
        self.lab.active = asyncio.current_task()
        self.lab.native_settle = True
        meta = dict(
            session_id="owner",
            screen_points=dict(app="fixture"),
            backend="runner",
            orientation="portrait",
            crop=[0, 0, 1000, 1000],
            visible={"status": "ok", "safety_only": True},
        )
        for value in (None, 0, -1, True, "2"):
            self.lab.obs = "prior"
            if value is not None:
                meta["lab_samples"] = value
            self.lab.rpc = AsyncMock(
                return_value={
                    "content": [{"text": json.dumps(meta)}, {"type": "image"}]
                }
            )
            with self.assertRaisesRegex(ValueError, "missing native settle"):
                await self.lab.call("act", actions=[dict(type="tap")])
            self.lab.rpc.assert_awaited_once()
            self.assertIsNone(self.lab.obs)

    async def test_manual_and_comparison_keep_labels(self):
        for delegated in (False, True):
            self.lab.active = asyncio.current_task() if delegated else None
            self.lab.delegate_labels = delegated
            self.lab.rpc = AsyncMock(return_value={"isError": True})
            with self.assertRaises(ValueError):
                await self.lab.call("observe", session_id="owner")
            self.assertNotIn("view", self.lab.rpc.await_args.args[1]["arguments"])

    async def test_reject_unsafe_initial_observation(self):
        self.lab.last = {"content": [{"text": "{}"}]}
        with (
            patch("bridge.credential", return_value=True),
            patch("bridge.run") as remote,
        ):
            with self.assertRaisesRegex(ValueError, "initial screen safety"):
                await self.lab.handle("iphone_act", self.args)
            remote.assert_not_called()

    def test_schema(self):
        tool = {
            "name": "iphone_act",
            "inputSchema": {"type": "object", "properties": {k: {} for k in self.args}},
        }
        describe(tool, "fixture")
        schema = tool["inputSchema"]
        jsonschema.validate(self.args, schema)
        for a in (
            dict(type="delegate", instruction=""),
            dict(type="tap", x=-1, y=1),
            dict(type="type", text="anything"),
            dict(type="drag", x=1, y=1),
        ):
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(self.args | dict(actions=[a]), schema)


class SingleCall(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.lab = Lab("fixture", lambda *_: {})
        self.args = dict(
            app="fixture", delegate=dict(instruction="read", auto_release=True)
        )
        self.calls = []
        self.lab.call = self.call
        self.lab.delegate = AsyncMock(
            return_value=dict(status="reported", untrusted_report="answer")
        )

    async def call(self, name, **kwargs):
        self.calls.append(name)
        if name == "start":
            self.lab.sid = "lease"
            self.lab.obs = "obs"
            meta = dict(
                session_id="lease", observation_id="obs", visible={"status": "ok"}
            )
            self.lab.last = dict(
                content=[
                    {"type": "text", "text": json.dumps(meta)},
                    {"type": "image", "data": "fixture"},
                ]
            )
            return self.lab.last
        self.assertEqual(name, "finish")
        self.assertEqual(kwargs, dict(session_id="lease", destination="current"))
        self.lab.sid = self.lab.obs = self.lab.last = None
        return {}

    async def test_release_and_final_frame(self):
        reply = await self.lab.handle("iphone_start", self.args)
        meta = json.loads(reply["content"][0]["text"])
        self.assertTrue(meta["released"])
        self.assertEqual(meta["delegate"]["untrusted_report"], "answer")
        self.assertEqual(reply["content"][1]["type"], "image")
        self.assertNotIn("session_id", meta)
        self.assertNotIn("observation_id", meta)
        self.assertEqual(self.calls, ["start", "finish"])
        self.assertIsNone(self.lab.sid)

    async def test_manual_start_still_owns_lease(self):
        await self.lab.handle("iphone_start", {"app": "fixture"})
        with self.assertRaises(ValueError):
            await self.lab.handle("iphone_start", self.args)
        self.assertEqual(self.calls, ["start"])
        self.assertEqual(self.lab.sid, "lease")
        self.lab.delegate.assert_not_called()

    async def test_unsafe_final_frame_releases_without_returning_image(self):
        async def blocked(_):
            self.lab.last["content"][0]["text"] = json.dumps(
                {"visible": {"status": "blocked"}}
            )
            return dict(status="incomplete", untrusted_report="")

        self.lab.delegate = blocked
        with self.assertRaisesRegex(ValueError, "unsafe final frame"):
            await self.lab.handle("iphone_start", self.args)
        self.assertEqual(self.calls, ["start", "finish"])
        self.assertIsNone(self.lab.sid)

    async def test_error_releases_without_retry(self):
        self.lab.delegate.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            await self.lab.handle("iphone_start", self.args)
        self.assertEqual(self.calls, ["start", "finish"])
        self.lab.delegate.assert_awaited_once()

    async def test_acquisition_cancel(self):
        began = asyncio.Event()
        proceed = asyncio.Event()

        async def delayed(name, **kwargs):
            if name == "start":
                began.set()
                await proceed.wait()
            return await self.call(name, **kwargs)

        self.lab.call = delayed
        task = asyncio.create_task(self.lab.handle("iphone_start", self.args))
        await asyncio.wait_for(began.wait(), 1)
        task.cancel()
        proceed.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.lab.delegate.assert_not_called()
        self.assertEqual(self.calls, ["start", "finish"])

    async def test_cancel_and_exclusion(self):
        began = asyncio.Event()

        async def wait(_):
            began.set()
            await asyncio.Future()

        self.lab.delegate = wait
        task = asyncio.create_task(self.lab.handle("iphone_start", self.args))
        await asyncio.wait_for(began.wait(), 1)
        with self.assertRaises(ValueError):
            await self.lab.handle("iphone_start", self.args)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(self.calls, ["start", "finish"])
        self.assertIsNone(self.lab.active)

    async def test_release_failure_not_reported_as_success(self):
        async def fail(name, **kwargs):
            if name == "finish":
                raise ConnectionError
            return await self.call(name, **kwargs)

        self.lab.call = fail
        with self.assertRaises(ConnectionError):
            await self.lab.handle("iphone_start", self.args)

    async def test_schema_and_bad_requests(self):
        tool = {
            "name": "iphone_start",
            "inputSchema": {"properties": {"app": {}}, "type": "object"},
        }
        describe(tool, "fixture")
        schema = tool["inputSchema"]
        jsonschema.validate(self.args, schema)
        jsonschema.validate({"app": "fixture"}, schema)
        for bad in (
            {"instruction": "read"},
            {"instruction": "", "auto_release": True},
            {"instruction": "read", "auto_release": False},
        ):
            args = self.args | {"delegate": bad}
            with self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(args, schema)
            with self.assertRaises(ValueError):
                await self.lab.handle("iphone_start", args)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
