"""No browser, provider requests or user login files."""

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from renew import CLIENT_ID, ISSUER, Reauthenticate, access, save


class Renewal(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "skydive.json"
        self.grant = {
            "issuer": ISSUER,
            "client_id": CLIENT_ID,
            "access_token": "first",
            "refresh_token": "refresh1",
            "expires_at": time.time() + 40,
        }
        save(self.path, self.grant)

    async def test_rotate_and_reuse(self):
        mock = AsyncMock(
            return_value={
                "access_token": "second",
                "refresh_token": "refresh2",
                "expires_in": 3600,
            }
        )
        self.assertEqual(await access(self.path, mock), "second")
        self.assertEqual(await access(self.path, mock), "second")
        mock.assert_awaited_once_with("refresh1")
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(self.path.read_text())["refresh_token"], "refresh2")

    async def test_explicit_probe_rotates_even_when_fresh(self):
        save(self.path, {**self.grant, "expires_at": time.time() + 864000})
        mock = AsyncMock(
            side_effect=[
                {
                    "access_token": "second",
                    "refresh_token": "refresh2",
                    "expires_in": 864000,
                },
                {
                    "access_token": "third",
                    "refresh_token": "refresh3",
                    "expires_in": 864000,
                },
            ]
        )
        self.assertEqual(await access(self.path, mock), "first")
        mock.assert_not_awaited()
        self.assertEqual(await access(self.path, mock, force=True), "second")
        self.assertEqual(await access(self.path, mock, force=True), "third")
        self.assertEqual(
            [c.args[0] for c in mock.await_args_list], ["refresh1", "refresh2"]
        )
        self.assertEqual(await access(self.path, mock), "third")

    async def test_no_rotation(self):
        mock = AsyncMock(return_value={"access_token": "second", "expires_in": 3600})
        await access(self.path, mock)
        self.assertEqual(json.loads(self.path.read_text())["refresh_token"], "refresh1")

    async def test_revoke_timeout_bad_response(self):
        for error in (Reauthenticate(), TimeoutError(), {}):
            save(self.path, self.grant)
            mock = AsyncMock(side_effect=[error])
            for _ in range(2):
                with self.assertRaises(Reauthenticate):
                    await access(self.path, mock)
            mock.assert_awaited_once()
            self.assertNotIn("refresh1", self.path.read_text())

    async def test_wrong_client(self):
        save(self.path, dict(self.grant, client_id="other"))
        mock = AsyncMock()
        with self.assertRaises(Reauthenticate):
            await access(self.path, mock)
        mock.assert_not_awaited()

    async def test_concurrent(self):
        async def refresh(_):
            with self.assertRaises(BlockingIOError):
                await access(self.path, refresh)
            return {"access_token": "second", "expires_in": 3600}

        await access(self.path, refresh)

    async def test_permissions(self):
        self.path.chmod(0o644)
        with self.assertRaises(PermissionError):
            await access(self.path, AsyncMock())


if __name__ == "__main__":
    unittest.main()
