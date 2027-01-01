"""Synthetic simulator only. Continuous display source independent of XCTest."""

import asyncio
from feedback import MeasuredSession
import os
import struct
import time
from contextlib import asynccontextmanager
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]


class LabDisplay:
    size = (438, 950)

    def __init__(self, heartbeat):
        self.path = heartbeat
        self.latest = None
        self.ready = asyncio.Event()
        self.count = 0

    def check(self):
        stamp = int.from_bytes(os.pread(self.fd, 8, 0), "little")
        if not 0 <= time.monotonic_ns() - stamp <= 300_000_000:
            raise ValueError("inactive or sensitive simulator")

    async def read(self, pipe):
        w, h = self.size
        while True:
            raw = await pipe.readexactly(8 + 4 * w * h)
            self.check()
            stamp = struct.unpack_from("<d", raw)[0]
            if not 0 <= time.monotonic() - stamp < 0.3:
                raise ValueError("stale capture source")
            self.count += 1
            self.latest = (
                self.count,
                stamp,
                Image.frombytes("RGB", self.size, raw[8:], "raw", "BGRX"),
            )
            self.ready.set()

    @asynccontextmanager
    async def open(self):
        with open(self.path, "rb") as heartbeat:
            self.fd = heartbeat.fileno()
            self.check()
            proc = await asyncio.create_subprocess_exec(
                ROOT / ".refs/LabDisplay",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=2_000_000,
            )
            try:
                async with asyncio.TaskGroup() as group:
                    pump = group.create_task(self.read(proc.stdout))
                    try:
                        await asyncio.wait_for(self.ready.wait(), 4)
                        yield
                    finally:
                        pump.cancel()
            finally:
                if proc.returncode is None:
                    try:
                        proc.terminate()
                    except ProcessLookupError:
                        pass
                await proc.communicate()
                self.latest = None


class Continuous:
    session_type = MeasuredSession
    fps = 20

    def __init__(self, lab, source):
        self.lab = lab
        self.source = source
        self.trace = lab.feedback
        self.durations = lab.durations
        self.started = time.monotonic()
        self.last_done = None
        self.ready = source.ready
        self.next_frame = 0
        self.barrier = 0
        self.last_submission = 0
        self.busy = False
        self.direct = getattr(lab, "direct", False)
        self.lift = None

    def record_lift(self, event):
        # Only a verified, completed single scroll allows an earlier boundary.
        self.lift = None
        try:
            data = self.source.path.with_name("lab-lift").read_bytes()
            if len(data) != 8:
                return
            lift = self.trace.ms(int.from_bytes(data, "little") / 1e9)
        except OSError:
            return
        if event["submitted"] < lift <= event["ack"]:
            event["lift"] = lift
            if event["kind"] == "scroll":
                self.lift = lift

    def fresh(self, f):
        if not f or self.trace.ms() - f["selected"] > 1500:
            return False
        captured = f.get("captured", f["selected"])
        if captured < self.last_submission:
            return False
        if self.direct and self.lift is not None:
            return f.get("captured", -1) >= self.lift
        return f["selected"] >= self.barrier

    @asynccontextmanager
    async def track(self, session):
        self.session = session
        yield

    async def pull(self):
        # Pace before reading the latest slot. No queued images during a gesture.
        loop = asyncio.get_running_loop()
        now = loop.time()
        if self.next_frame > now:
            await asyncio.sleep(self.next_frame - now)
        self.next_frame = max(self.next_frame, loop.time() - 0.002) + 1 / self.fps
        self.source.check()
        return self.source.latest

    def validate(self):
        self.source.check()
        if (
            self.session.end
            or self.session.blocked
            or self.trace.current["order"] != self.command
            or self.key not in self.session._pending_results
        ):
            raise ValueError("revoked command")

    async def apply(self, refs, fn, *args):
        now = time.monotonic()
        event = self.trace.current
        stamps = [self.trace.frames.get(r) for r in refs]
        if (
            self.session.end
            or self.session.blocked
            or self.busy
            or any(
                not self.session.frames.lookup(r) or not self.fresh(f)
                for r, f in zip(refs, stamps)
            )
        ):
            self.lab.calls["stale_before_input"] += 1
            return False
        self.key = next(k for k, v in self.trace.commands.items() if v is event)
        self.command = event["order"]
        self.validate()
        self.busy = True
        if self.last_done is None:
            self.durations["first_input"] = now - self.started
        else:
            self.durations["between_inputs"] += now - self.last_done
        self.trace.begin(now, now, refs)
        if self.direct and any(f["selected"] < self.barrier for f in stamps):
            event["early"] = True
        try:
            await fn(*args)
        except BaseException:
            event.setdefault(
                "outcome", "uncertain" if "submitted" in event else "rejected"
            )
            raise
        finally:
            self.busy = False
        if self.direct and getattr(self.lab, "lift_experiment", False):
            self.record_lift(event)
        self.last_done = time.monotonic()
        self.last_submission = event.get("submitted", self.trace.ms(now))
        self.barrier = self.trace.ms(self.last_done)
        self.trace.stable(self.last_done, self.session.frames.generation)
        return True
