import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock
from skydive_mcp import Skydive, TOOL


class Contract(IsolatedAsyncioTestCase):
    def setUp(self):
        self.args = dict(app="org.example.fixture", instruction="Read the heading")
        self.phone = SimpleNamespace(
            app=self.args["app"],
            direct=True,
            display=True,
            sid=None,
            handle=AsyncMock(),
        )
        self.meta = dict(
            released=True,
            session_id="private",
            delegate=dict(status="reported", untrusted_report="Done"),
        )

        @asynccontextmanager
        async def session(app):
            yield self.phone

        self.api = Skydive(session)

    async def call(self):
        return await self.api.invoke(TOOL.name, self.args)

    async def test_contract(self):
        def reply():
            return dict(
                content=[
                    dict(type="text", text=json.dumps(self.meta)),
                    dict(type="image", mimeType="image/jpeg", data="YQ=="),
                ]
            )

        self.phone.handle.return_value = reply()
        response = await self.call()
        self.assertFalse(response.isError)
        self.assertEqual(
            json.loads(response.content[0].text),
            dict(released=True, status="reported", untrusted_report="Done"),
        )
        self.phone.handle.assert_awaited_once_with(
            "iphone_start",
            dict(
                app=self.args["app"],
                delegate=dict(instruction=self.args["instruction"], auto_release=True),
            ),
        )
        self.meta["released"] = False
        self.phone.handle.return_value = reply()
        self.assertTrue((await self.call()).isError)

    async def test_reject_and_cancel(self):
        self.assertTrue((await self.api.invoke("iphone_act", self.args)).isError)
        self.assertTrue(
            (await self.api.invoke(TOOL.name, dict(self.args, actions=[]))).isError
        )
        self.phone.handle.assert_not_awaited()
        started = asyncio.Event()

        async def wait(*args):
            started.set()
            await asyncio.Future()

        self.phone.handle.side_effect = wait
        pending = asyncio.create_task(self.call())
        await started.wait()
        self.assertTrue((await self.call()).isError)
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await pending
        self.phone.handle.assert_awaited_once()
        self.assertFalse(self.api.lock.locked())

    async def test_no_replay(self):
        self.phone.handle.side_effect = TimeoutError("private")
        result = await self.call()
        self.assertTrue(result.isError)
        self.assertNotIn("private", result.content[0].text)
        self.phone.handle.assert_awaited_once()
