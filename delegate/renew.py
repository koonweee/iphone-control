"""Optional full OAuth grant for the pinned Skydive client, separate from SDK login."""

import fcntl
import json
import math
import os
import tempfile
import time
from pathlib import Path

import aiohttp
from skydive.oauth import CLIENT_ID, ISSUER


class Reauthenticate(Exception):
    pass


def save(path, data):
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "w") as file:
            json.dump(data, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(name).unlink(missing_ok=True)


async def exchange(refresh):
    data = {
        "client_id": CLIENT_ID,
        "grant_type": "refresh_token",
        "refresh_token": refresh,
    }
    async with (
        aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=6)) as http,
        http.post(ISSUER + "/oauth/token", data=data, allow_redirects=False) as r,
    ):
        if r.status in (400, 401, 403):
            raise Reauthenticate
        if r.status != 200:
            raise ConnectionError("Renewal unavailable")
        return await r.json()


def valid(value):
    return (
        isinstance(value, str)
        and value.isascii()
        and value.isprintable()
        and " " not in value
    )


async def access(path, refresh=exchange, *, force=False):
    # No fallback to another account once a managed grant exists.
    if not path.exists():
        return None
    parent = path.parent.stat()
    if parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        raise PermissionError("Private credential directory required")
    with os.fdopen(
        os.open(
            path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        ),
        "w",
    ) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW)) as file:
            meta = os.fstat(file.fileno())
            if meta.st_uid != os.getuid() or meta.st_mode & 0o077:
                raise PermissionError("Private grant required")
            grant = json.load(file)
        if grant.get("issuer") != ISSUER or grant.get("client_id") != CLIENT_ID:
            raise Reauthenticate
        expires = float(grant["expires_at"])
        if (
            not force
            and math.isfinite(expires)
            and expires > time.time() + 120
            and valid(grant.get("access_token"))
        ):
            return grant["access_token"]
        previous = grant.get("refresh_token")
        if not valid(previous):
            raise Reauthenticate
        # Crash or ambiguous response after sending a rotating token must not
        # replay that token on the next delegation.
        save(path, {"reauthenticate": True})
        start = time.time()
        try:
            reply = await refresh(previous)
            token = reply["access_token"]
            rotated = reply.get("refresh_token", previous)
            ttl = float(reply["expires_in"])
            if not (
                valid(token) and valid(rotated) and math.isfinite(ttl) and ttl > 120
            ):
                raise Reauthenticate
            save(
                path,
                {
                    "issuer": ISSUER,
                    "client_id": CLIENT_ID,
                    "access_token": token,
                    "refresh_token": rotated,
                    "expires_at": start + ttl,
                },
            )
        except Exception:  # noqa: BLE001 - never expose the OAuth response or reuse an ambiguous grant
            raise Reauthenticate from None
        return token
