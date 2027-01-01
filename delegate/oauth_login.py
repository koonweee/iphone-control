"""Interactive PKCE login for an isolated Skydive grant. Never prints credentials."""

import argparse
import asyncio
import base64
import hashlib
import json
import os
import secrets
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlencode

import aiohttp
from aiohttp import web
from renew import access, save, valid
from skydive.oauth import CALLBACK, CLIENT_ID, ISSUER


async def authorize():
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .decode()
        .rstrip("=")
    )
    result = asyncio.get_running_loop().create_future()

    async def callback(request):
        params = request.query
        if (
            request.host != "127.0.0.1:1455"
            or result.done()
            or params.getall("state", []) != [state]
        ):
            raise web.HTTPBadRequest()
        result.set_result(None if "error" in params else params.get("code"))
        return web.Response(
            text="Sign-in response received. Return to Codex.",
            headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    app = web.Application()
    app.router.add_get("/auth/callback", callback, allow_head=False)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    try:
        await web.TCPSite(runner, "127.0.0.1", 1455).start()
        query = urlencode(
            {
                "client_id": CLIENT_ID,
                "redirect_uri": CALLBACK,
                "response_type": "code",
                "scope": "openid profile email offline_access",
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        if not await asyncio.to_thread(
            webbrowser.open, ISSUER + "/oauth/authorize?" + query
        ):
            raise SystemExit("Could not open browser")
        print("Waiting for browser approval", flush=True)
        code = await asyncio.wait_for(result, 300)
        if not code:
            raise SystemExit("Authorization declined")
    finally:
        await runner.cleanup()

    return await exchange(code, verifier, CALLBACK)


async def device_login():
    # Codex device authorization uses a provider-issued PKCE verifier.
    base = ISSUER + "/api/accounts/deviceauth/"
    async with asyncio.timeout(900), aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=20), raise_for_status=False
    ) as http:
        async with http.post(base + "usercode", json={"client_id": CLIENT_ID},
                             allow_redirects=False) as r:
            if r.status != 200:
                raise SystemExit(f"Device login unavailable (HTTP {r.status})")
            info = await r.json()
        code = info.get("user_code") or info["usercode"]
        print(f"Open {ISSUER}/codex/device and enter {code}. Do not share this code.", flush=True)
        interval = max(1, int(info.get("interval") or 5))
        while True:
            await asyncio.sleep(interval)
            async with http.post(base + "token", allow_redirects=False, json={
                "device_auth_id": info["device_auth_id"], "user_code": code
            }) as r:
                if r.status in (403, 404):
                    continue
                if r.status != 200:
                    raise SystemExit(f"Device approval failed (HTTP {r.status})")
                result = await r.json()
                break
    return await exchange(result["authorization_code"], result["code_verifier"],
                          ISSUER + "/deviceauth/callback")


async def exchange(code, verifier, redirect):
    body = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": CLIENT_ID,
        "redirect_uri": redirect,
        "code_verifier": verifier,
    }
    start = time.time()
    async with (
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15)) as http,
        http.post(
            ISSUER + "/oauth/token", data=body, allow_redirects=False
        ) as response,
    ):
        if response.status != 200:
            raise SystemExit(f"Authorization exchange HTTP {response.status}")
        grant = await response.json()
    if not valid(grant.get("refresh_token")) or not valid(grant.get("access_token")):
        raise SystemExit("No usable refresh grant issued")
    return {
        "issuer": ISSUER,
        "client_id": CLIENT_ID,
        "access_token": grant["access_token"],
        "refresh_token": grant["refresh_token"],
        "expires_at": start + int(grant["expires_in"]),
    }


async def verify(path):
    before = json.loads(path.read_text())
    token = await access(path, force=True)
    after = json.loads(path.read_text())
    changed = token != before["access_token"]
    print(
        "Refresh succeeded. Access changed",
        changed,
        "refresh rotated",
        before["refresh_token"] != after["refresh_token"],
        "TTL",
        round(after["expires_at"] - time.time()),
        flush=True,
    )
    if not changed or token != after["access_token"]:
        raise SystemExit("Cannot demonstrate distinct refreshed access")
    os.environ.pop("SKYDIVE_ACCOUNT_ID", None)
    os.environ["SKYDIVE_TOKEN"] = token
    try:
        from probe import credential, probe

        if credential() != token:
            raise SystemExit("Unexpected SDK credential")
        result = await probe()
        print("Synthetic Skydive card", result["status"], flush=True)
        if result["status"] != "verified":
            raise SystemExit(1)
    finally:
        os.environ.pop("SKYDIVE_TOKEN", None)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument(
        "--verify",
        action="store_true",
        help="Force renewal and verify a synthetic card",
    )
    parser.add_argument(
        "--existing", action="store_true", help="Verify a previously isolated grant"
    )
    parser.add_argument("--device", action="store_true", help="Sign in from another device")
    args = parser.parse_args()
    path = args.directory / "skydive.json"
    if args.existing:
        if not args.verify or not path.is_file():
            parser.error("Expected --verify and an existing grant")
    else:
        args.directory.mkdir(mode=0o700, exist_ok=True)
        if path.exists() or args.directory.stat().st_mode & 0o077:
            parser.error("Use a private directory without an existing grant")
        grant = await (device_login() if args.device else authorize())
        save(path, grant)
        print("New grant saved. Refresh token present.", flush=True)
    if args.verify:
        await verify(path)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as exc:  # noqa: BLE001 - never expose provider error bodies
        raise SystemExit(
            f"Login or verification failed ({type(exc).__name__}, HTTP {getattr(exc, 'status', None)})"
        ) from None
