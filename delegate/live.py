"""A single owner for background observations and input in the simulator lab."""

import asyncio
from feedback import MeasuredSession
from collections import Counter
from contextlib import asynccontextmanager
import time

from PIL import ImageChops


def changed(a, b):
    if a.size != b.size:
        return True
    # Ignore small codec differences. Compare to the last accepted reference,
    # not the previous sample, so incremental motion cannot drift indefinitely.
    diff = ImageChops.difference(a, b).convert("L")
    return sum(diff.histogram()[24:]) >= 40


class LiveFrames:
    session_type = MeasuredSession

    def __init__(self, lab):
        self.lab = lab
        self.native = getattr(lab, "native_settle", False)
        self.wake = asyncio.Event()
        self.trace = getattr(lab, "feedback", None)
        self.durations = getattr(lab, "durations", Counter())
        self.started = time.monotonic()
        self.last_done = None
        self.lock = asyncio.Lock()
        self.ready = asyncio.Event()
        self.ready.set()
        self.stop = asyncio.Event()
        self.reference = lab.image

    async def observe(self):
        await self.lab.call("observe", session_id=self.lab.sid)
        if not self.lab.obs or not self.lab.image:
            raise ValueError("missing validated frame")
        return self.lab.image

    async def capture(self):
        while not self.stop.is_set():
            async with self.lock:
                if self.stop.is_set():
                    return
                self.wake.clear()
                begin = time.monotonic()
                current = await self.observe()
                self.durations["background_rpc"] += time.monotonic() - begin
                self.lab.calls["background"] += 1
                if changed(self.reference, current):
                    if self.trace:
                        self.trace.invalidations.append(self.trace.ms())
                        # Diagnostic only. Even edge-localized changes invalidate commands.
                        w, h = current.size
                        box = (w // 25, h // 16, w - w // 25, h - h // 25)
                        self.trace.edges.append(
                            not changed(self.reference.crop(box), current.crop(box))
                        )
                    self.index.invalidate()
                    self.reference = current
                    self.lab.calls["screen_changes"] += 1
            try:
                # Take one fresh sample immediately after an action. Leave the
                # usual 300-500 ms decision window free, then resume polling.
                timeout = (
                    0.36
                    if self.native and self.last_done and begin - self.last_done < 0.10
                    else 0.16
                )
                await asyncio.wait_for(self.wake.wait(), timeout)
            except TimeoutError:
                pass

    @asynccontextmanager
    async def track(self, session):
        self.session = session
        self.index = session.frames
        self.ready.set()
        async with asyncio.TaskGroup() as group:
            group.create_task(self.capture())
            try:
                yield
            finally:
                self.stop.set()
                self.wake.set()

    async def apply(self, refs, fn, *args):
        queued = time.monotonic()
        async with self.lock:
            acquired = time.monotonic()
            self.durations["lock_wait"] += acquired - queued
            if (
                self.session.end
                or self.session.blocked
                or not all(self.index.lookup(stamp) for stamp in refs)
            ):
                self.lab.calls["stale_before_input"] += 1
                return False
            if self.last_done is None:
                self.durations["first_input"] = queued - self.started
            else:
                self.durations["between_inputs"] += queued - self.last_done
            if self.trace:
                self.trace.begin(queued, acquired, refs)
            before = self.lab.image
            self.ready.clear()
            self.index.invalidate()
            await fn(*args)
            stage = "tap" if len(refs) == 2 else "scroll"
            if self.native:
                current = self.lab.image
                if not self.lab.obs or not current or not self.lab.native_samples:
                    self.lab.obs = None
                    raise ValueError("missing native settled frame")
                self.lab.calls["settle_samples"] += self.lab.native_samples
                self.lab.calls[stage + "_samples"] += self.lab.native_samples
                self.wake.set()
            else:
                last = self.lab.image
                moved = changed(before, last)
                started = time.monotonic()
                # The action already included a validated frame. Sample again
                # immediately, including a grace period for delayed transitions.
                while True:
                    current = await self.observe()
                    self.lab.calls["settle_samples"] += 1
                    self.lab.calls[stage + "_samples"] += 1
                    elapsed = time.monotonic() - started
                    moved |= changed(before, current)
                    if not changed(last, current) and (moved or elapsed >= 0.35):
                        break
                    if elapsed >= 1.5:
                        self.lab.obs = None
                        raise ValueError("screen still moving")
                    last = current
                    await asyncio.sleep(0.025)
            self.reference = current
            self.last_done = time.monotonic()
            if not self.native:
                self.durations["settle"] += self.last_done - started
                self.durations[stage + "_settle"] += self.last_done - started
            self.durations["accepted_lock_wait"] += acquired - queued
            if self.trace:
                self.trace.stable(self.last_done, self.index.generation)
            self.ready.set()
            return True
