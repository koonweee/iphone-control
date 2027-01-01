import hashlib
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch
import oauth_login
from onboard import invite


class SetupTests(unittest.IsolatedAsyncioTestCase):
    def test_qr_is_short_lived_and_never_contains_runner_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            url = invite(root, "https://example.org/mcp")
            endpoint, code = url.split("#")
            self.assertEqual(endpoint, "https://example.org/control-event")
            record = json.loads((root / "invite.json").read_text())
            self.assertEqual(record["digest"], hashlib.sha256(code.encode()).hexdigest())
            self.assertNotIn(code, str(record))
            self.assertTrue(295 < record["expires"] - time.time() <= 300)
            self.assertNotEqual(url, invite(root, "https://example.org/mcp"))
            for bad in ("http://example.org/mcp", "https://user@example.org/mcp", "https://example.org/mcp?x"):
                with self.assertRaises(ValueError):
                    invite(root, bad)

    async def test_device_login(self):
        from unittest.mock import MagicMock
        def reply(status, data):
            r = MagicMock()
            r.__aenter__.return_value.status = status
            r.__aenter__.return_value.json = AsyncMock(return_value=data)
            return r
        with patch("oauth_login.aiohttp.ClientSession") as session, patch("builtins.print"), \
                patch("oauth_login.asyncio.sleep", new_callable=AsyncMock) as sleep, \
                patch("oauth_login.exchange", new_callable=AsyncMock) as exchange:
            http = session.return_value.__aenter__.return_value
            http.post = MagicMock(side_effect=[
                reply(200, dict(user_code="TEST", device_auth_id="id", interval="3")),
                reply(403, {}), reply(404, {}),
                reply(200, dict(authorization_code="code", code_verifier="verifier"))])
            await oauth_login.device_login()
            self.assertEqual(sleep.await_count, 3)
            exchange.assert_awaited_once_with("code", "verifier", oauth_login.ISSUER + "/deviceauth/callback")
            self.assertTrue(all(not c.kwargs["allow_redirects"] for c in http.post.call_args_list))
