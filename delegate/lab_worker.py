"""Standalone fixtures and legacy lab limits, excluded from the relay image."""
from contextlib import asynccontextmanager

import worker


def offer(context="", *, low=False):
    return worker.offer(context + " Synthetic screen. No keyboard or microphone.", low=low)


class Exercise:
    def __init__(self, screen, live, budget):
        self.screen, self.live, self.remaining = screen, live, budget

    def __getattr__(self, name):
        return getattr(self.live, name)

    @asynccontextmanager
    async def track(self, session):
        self.session = session
        if self.live:
            async with self.live.track(session):
                yield
        else:
            yield

    async def pull(self):
        if self.live:
            await self.live.ready.wait()
            if hasattr(self.live, "pull"):
                return await self.live.pull()
        return None, None, self.screen.image

    async def apply(self, refs, fn, *args):
        contacts = 2 if fn == getattr(self.screen, "double_tap", None) else 1
        if self.remaining < contacts:
            return False
        # The standalone manual mock accepts only integer thousandths.
        if not hasattr(self.screen, "continuous"):
            args = tuple(round(a) if type(a) is float else a for a in args)
        if self.live:
            if not await self.live.apply(refs, fn, *args):
                return False
        else:
            await fn(*args)
            self.session.frames.invalidate()
        self.remaining -= contacts
        return True


async def run(signal, screen, instruction, tap=None, timeout=30, *, verify=None,
              scroll=None, budget=1, done=None, live=None):
    exercise = Exercise(screen, live, budget)

    def finished(lines):
        return ((done and done(lines)) or (scroll and not exercise.remaining)
                or (verify and lines and verify(lines[-1])))

    result = await worker.run(signal, screen, instruction, tap, timeout,
                              scroll=scroll, live=exercise, finished=finished)
    session = exercise.session
    if not session.blocked and not done and session.end == "computer.stop" and session.lines:
        result["status"] = "reported"
    if not session.blocked and verify and result.get("report") and verify(result["report"]):
        result["status"] = "verified"
    return result
