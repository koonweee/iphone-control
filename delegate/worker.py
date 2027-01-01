"""One typed task per WebRTC session."""

import asyncio
import json
import time
import re
import math
from collections.abc import Mapping
from dataclasses import replace
from types import SimpleNamespace

from av import VideoFrame
from aiortc.codecs.h264 import H264Encoder
from skydive.frame_timing import timing_nal
from skydive import ActionSpace, ProtocolError, SkydiveSession, VideoInput, computer_actions, signaler
from skydive.actions import Operation, RemoteError
from skydive.command_stream import CommandStream
from skydive.login import credential as credential


def offer(context=""):
    signal = signaler(
        context=context + "\nUse FINAL: for your report to the caller. Only type into apps as part of the delegated task."
    )
    # openai-skydive 0.1.2 advertises no drawing tools by default.
    signal._session["computer"]["drawing"]["supported"] = ["ink", "annotations.clear"]
    signal._session["computer"]["reasoning_effort"] = "low"
    return signal


class StampedEncoder(H264Encoder):
    """Adapt SDK frame references to the keyword-only aiortc 1.18 encoder."""

    def __init__(self, index, bind):
        self.bind = bind
        super().__init__()
        self.index = index

    def _encode_frame(self, frame, **config):
        generation, metadata = frame.opaque
        pending = True
        for unit in super()._encode_frame(frame, **config):
            if pending and 1 <= (unit[0] & 31) <= 5:
                stamp = self.index.record(frame, generation)
                self.bind(stamp, metadata)
                yield timing_nal(stamp.capture_ms, stamp.elapsed_us)
                pending = False
            yield unit


def number(value, low=-(2**63), high=2**63):
    if type(value) not in (float, int) or not low <= value < high or not math.isfinite(value):
        raise ProtocolError("invalid number")
    return value


def axis(data):
    if not isinstance(data, Mapping):
        raise ProtocolError("expected a nested axis")
    absolute, relative = data.get("absolute"), data.get("relative")
    if absolute is not None:
        if relative is not None:
            raise ProtocolError("ambiguous axis")
        return SimpleNamespace(mode="absolute", value=number(absolute, 0, 2**53))
    return SimpleNamespace(mode="relative", value=number(relative))


def numeric(cmd):
    kind = cmd["type"]
    if kind == "computer.sleep":
        value = number(cmd.get("ms"), 0, 2**53)
    elif kind == "computer.scroll":
        value = SimpleNamespace(dx=number(cmd.get("dx")), dy=number(cmd.get("dy")))
    else:
        value = SimpleNamespace(x=axis(cmd.get("x")), y=axis(cmd.get("y")))
    return SimpleNamespace(kind=kind, value=value)


class PhoneActions(ActionSpace):
    """Only the three numeric proposals need wider types than SDK 0.1.2."""
    def __init__(self):
        super().__init__({f"computer.{k}": numeric for k in ("move", "scroll", "sleep")})
        self.standard = computer_actions()

    def project(self, update):
        return super().project(update) or self.standard.project(update)


async def sleep_command(session, key, milliseconds):
    # Relative to execution, after the preceding result. The outer task deadline
    # still cancels the entire session, including a long sleep.
    try:
        async with asyncio.timeout(milliseconds / 1000):
            await session.wait_cancelled(key)
    except TimeoutError:
        return True
    except ConnectionError:
        if not (session.end or session.blocked or session.help is not None):
            raise
    return False


def explicit_pair(updates):
    # The only batch allowed is two adjacent, explicit left clicks at the
    # same cursor and video timestamp. Never infer a pair across deliveries.
    items = [u for u in updates if u.op == Operation.READY]
    if len(items) == 3 and (items[0].command or {}).get("type") == "computer.move":
        items = items[1:]
    if len(items) != 2 or items[0].capture_ms != items[1].capture_ms:
        return None
    if all(u.command == {"type": "computer.click", "button": "left"} for u in items):
        return items[0].command_id, items[1].command_id
    return None


class CommandTiming:
    """One segment. Worker and capture times each have their own zero."""

    def __init__(self, capture_origin):
        self.origin = time.monotonic()
        self.capture_origin = capture_origin
        self.rows = {}
        self.order = 0

    def ms(self):
        return round(1000 * (time.monotonic() - self.origin))

    def ready(self, session, update):
        cmd = update.command or {}
        kind = cmd.get("type", "").removeprefix("computer.")
        if kind == "ink" and cmd.get("tool") == "text1" and final(str(cmd.get("text", ""))):
            kind = "final"
        self.order += 1
        row = dict(order=self.order, kind=kind, ready_ms=self.ms(), result="unprocessed")
        ref = session.bindings.get(update.capture_ms)
        if ref:
            seq, capture, selected = ref
            row.update(frame=seq, capture_ms=round(1000 * (capture - self.capture_origin)),
                       selected_ms=round(1000 * (selected - self.origin)))
        if kind in ("stop", "hangup", "final"):
            row.update(queued=len(session._queued), pending=len(session._pending_results))
        self.rows[update.command_id] = row
        if len(self.rows) > 64:
            del self.rows[next(iter(self.rows))]


COMMAND_KEYS = {"cmd", "command", "meta"}
PRESS = {"home": "home", "cmd+space": "spotlight",
         "command+space": "spotlight"}
HOTKEY = {"spotlight": "spotlight", "show_spotlight": "spotlight",
          "cmd_space": "spotlight"}


def clipboard_text(content):
    try:
        lines = json.loads(content.removeprefix("CLIPBOARD:"))
        if isinstance(lines, list) and all(isinstance(line, str) for line in lines):
            text = "\n".join(lines)
            if 0 < len(text.encode()) <= 4096 and all(
                c == "\n" or ord(c) >= 32 and not 127 <= ord(c) <= 159 for c in text
            ):
                return text
    except (ValueError, RecursionError):
        pass
    return None


def nonvisual(update):
    cmd = update.command or {}
    kind = cmd.get("type")
    if kind in ("computer.sleep", "computer.confirm", "computer.text"):
        return True
    if kind == "computer.press":
        return PRESS.get(str(cmd.get("key")).lower()) is not None
    if kind == "computer.hotkey":
        return HOTKEY.get(str(cmd.get("name")).lower()) == "spotlight"
    if kind == "computer.ink" and cmd.get("tool") == "text1":
        text = cmd.get("text")
        if isinstance(text, str):
            text = text.strip()
            return final(text) or text.upper().startswith("HELP:") or text.startswith("CLIPBOARD:")
    return False


class PhoneCommands(CommandStream):
    def _collect(self, update, blocked):
        # SDK 0.1.2 requires a timestamp even for control messages. Zero is
        # forbidden on the wire. Use it only inside collection, never for lookup.
        if update.op == Operation.READY and update.capture_ms is None and nonvisual(update):
            item = super()._collect(replace(update, capture_ms=0), blocked)
            return replace(item, capture_ms=None)
        return super()._collect(update, blocked)


def error_kind(error):
    # Never forward exception messages, remote payloads or SDP.
    if isinstance(error, RemoteError):
        return "remote_error"
    if isinstance(error, ProtocolError):
        return {
            "consumer queue full": "queue_full",
            "event decoder failed": "decoder_error",
            "action validation failed": "sdk_validation_failed",
            "video input failed": "video_error",
        }.get(str(error), "sdk_protocol_error")
    if isinstance(error, ConnectionError):
        return {
            "data channel closed": "data_channel_closed",
            "data channel is not open": "channel_not_open",
            "WebRTC peer disconnected": "peer_disconnected",
            "peer recovery timeout": "recovery_timeout",
            "disconnected during handshake": "handshake_disconnect",
        }.get(str(error), "connection_error")
    if isinstance(error, BufferError):
        return "buffer_error"
    if isinstance(error, TimeoutError):
        return "timeout"
    return "internal_error"


class TypedSession(SkydiveSession):
    """Capture validated ready replies before the SDK clears its queue on stop."""

    def __init__(self, signal, frames, instruction, fps=8):
        super().__init__(
            signal,
            PhoneActions(),
            video=VideoInput(frames, fps=fps),
            instruction=instruction,
        )
        self._commands = PhoneCommands()
        self.rtc_start = time.monotonic()
        self.rtc_events = []
        self.rtc_cause = None
        self.bindings = {}
        self.pairs = {}
        self.lines = []
        self.last_ink = None
        self.end = None
        self.blocked = False
        self.help = None

    def trace_rtc(self, event, error=None):
        peer, channel = self._peer, self._channel
        row = dict(event=event, ms=round((time.monotonic() - self.rtc_start) * 1000),
                   peer=getattr(peer, "connectionState", None),
                   ice=getattr(peer, "iceConnectionState", None),
                   channel=getattr(channel, "readyState", None),
                   buffered=getattr(channel, "bufferedAmount", 0),
                   queued=self._queue.qsize(), pending=len(self._pending_results))
        if error is not None:
            row["exception"] = type(error).__name__
            row["cause"] = error_kind(error)
        self.rtc_events.append(row)
        del self.rtc_events[:-16]

    def _note(self, kind):
        if kind == "channel.open":
            self.trace_rtc("channel_open")
        super()._note(kind)

    def _connection_changed(self, state):
        if not self._closed:
            self.trace_rtc("peer_change")
        super()._connection_changed(state)

    def _begin_shutdown(self):
        if not self._closed:
            # Snapshot before aiortc teardown changes the observed connection state.
            if self.session_closed:
                self.rtc_cause = self.session_closed.reason.value
                self.trace_rtc(self.rtc_cause, self._error)
            elif self._error is not None:
                self.rtc_cause = error_kind(self._error)
                self.trace_rtc("sdk_failure", self._error)
            else:
                self.trace_rtc("local_shutdown")
        super()._begin_shutdown()

    def _add_tracks(self, pc, warmed):
        pc.on("iceconnectionstatechange", lambda: None if self._closed else self.trace_rtc("ice_change"))
        super()._add_tracks(pc, warmed)
        (sender,) = (s for s in pc.getSenders() if s.track and s.track.kind == "video")
        sender._RTCRtpSender__encoder = StampedEncoder(self.frames, self.bind)

    def bind(self, stamp, metadata):
        # Match the SDK's 64-entry FrameIndex. No video retained here.
        self.bindings[stamp.capture_ms] = metadata
        if len(self.bindings) > 64:
            del self.bindings[next(iter(self.bindings))]

    def frame(self, image, sequence, captured):
        selected = time.monotonic()
        generation = self.frames.generation
        frame = VideoFrame.from_image(image)
        frame.opaque = generation, (sequence, captured, selected)
        return frame

    revision = 0
    timing = None

    def _project(self, update):
        # The SDK replaces the original exception with "action validation failed".
        # Retain only a bounded category on the corresponding READY record.
        try:
            if update.op == Operation.READY and nonvisual(update):
                self._queued.pop(update.command_id, None)
                return self._space.project(update)
            return super()._project(update)
        except ProtocolError as exc:
            # Reject a malformed proposal before input. Never swallow failures
            # in transport, command sequencing or SDK safety handling.
            reason = str(exc)
            if reason not in {"invalid computer command", "invalid number",
                              "ink outside picture", "expected a nested axis", "ambiguous axis"}:
                raise
            if self.timing and update.command_id in self.timing.rows:
                self.timing.rows[update.command_id]["result"] = (
                    "ink_outside_picture" if reason == "ink outside picture" else "invalid_command"
                )
            return SimpleNamespace(kind="invalid", value=None)

    def _report(self, **fields):
        try:
            result = super()._report(**fields)
        except Exception as exc:
            self.trace_rtc("result_send_failed", exc)
            if not self.rtc_cause:
                self.rtc_cause = error_kind(exc)
            raise
        if self.timing:
            key = fields.get("command_id")
            row = self.timing.rows.get(key)
            if row and row["result"] == "unprocessed":
                status = fields.get("status")
                if status == "skipped":
                    if key in self._cancelled:
                        status = "queued_interrupt"
                    elif key in self._pending_results:
                        status = "worker_skip"
                    else:
                        status = "sdk_frame_missing"
                row["result"] = status
        return result

    def _interrupt(self):
        if self.timing:
            for key in self._pending_results:
                if key in self.timing.rows:
                    self.timing.rows[key]["result"] = "pending_interrupt"
        return super()._interrupt()

    def _deliver(self, batch, received):
        if self.timing:
            for update in batch.updates:
                if update.op == Operation.READY:
                    self.timing.ready(self, update)
        pair = explicit_pair(batch.updates)
        if pair:
            self.pairs[pair[0]] = pair[1]
        # Stop cancels queued actions in the SDK. Preserve a valid accompanying
        # report for handback, but never treat an earlier queued move as FINAL.
        terminal = any(u.op == Operation.READY and u.command and
                       u.command["type"] in ("computer.stop", "computer.hangup")
                       for u in batch.updates)
        for update in batch.updates:
            if update.op != Operation.READY or not update.command:
                continue
            cmd = update.command
            kind = cmd["type"]
            if kind in ("computer.stop", "computer.hangup"):
                self.end = kind
                break
            if kind == "computer.confirm":
                self.help = ""
                self.blocked = True
                self._begin_shutdown()
                return
            if kind != "computer.ink" or cmd.get("tool") != "text1":
                continue
            text = cmd.get("text")
            if not isinstance(text, str) or not text.strip():
                continue
            text = text.strip()
            if text.startswith("CLIPBOARD:"):
                continue
            help_request = text.upper().startswith("HELP:")
            if not (terminal or help_request):
                continue
            try:
                ink = self._space.project(update)
            except ProtocolError:
                continue
            if not ink:
                continue
            if not nonvisual(update):
                frame = self.frames.lookup(update.capture_ms)
                if not frame or any(x >= frame.width or y >= frame.height for x, y in ink.value):
                    continue
            if help_request:
                self.help = text.partition(":")[2].strip()[:96]
                self._begin_shutdown()
                return
            self.record_line(update, text)
        # CommandStream has already validated and assembled previews. Only
        # completed actions and cancellation events need a consumer slot.
        events = tuple(u for u in batch.updates if u.op not in (Operation.BEGIN, Operation.DELTA))
        super()._deliver(replace(batch, updates=events), received)

    def record_line(self, update, text):
        self.last_ink = time.monotonic()
        self.lines.append(text[:8192])
        del self.lines[:-8]
        if self.timing and final(text):
            row = self.timing.rows.get(update.command_id)
            if row:
                row["result"] = "accepted"


async def stream(reference, live):
    while True:
        sequence, captured, image = await live.pull()
        yield reference().frame(image, sequence, captured)


def final(line):
    return bool(re.match(r"^FINAL(?:\s*[:：]\s*|\s+)[^\s:：]", line.strip(), re.I))


def reported(lines):
    return bool(lines and final(lines[-1]))


class Contact:
    """Compile model time, never command arrival time, into one XCTest contact."""

    def __init__(self, cursor, update):
        stamp, x, y = cursor
        self.refs = [stamp, update.capture_ms]
        self.keys = [update.command_id]
        self.points = [(x, y, 0.0)]
        self.ms = 0.0

    def append(self, update, cursor=None, wait=0):
        self.keys.append(update.command_id)
        self.ms += wait
        if cursor:
            self.refs.append(update.capture_ms)
            self.points.append((*cursor[1:], self.ms))

    async def submit(self, update, screen, dispatch, remaining):
        refs = (*self.refs, update.capture_ms)
        points = self.points
        if len(points) == 2 and not self.ms and points[0] != points[1]:
            return await dispatch(refs, screen.drag, *points[0][:2], *points[1][:2])
        if not self.ms and all(p == points[0] for p in points):
            return False
        # Group consecutive untimed moves. Spread waypoints evenly within
        # their requested interval. Preserve a trailing sleep as a dwell.
        path = [points[0]]
        extra = 260 if len(points) > 1 and not points[1][2] else 0
        i = 1
        while i < len(points):
            j = i + 1
            while j < len(points) and points[j][2] == points[i][2]:
                j += 1
            start = path[-1][2]
            end = points[i][2] + extra
            for k in range(i, j):
                path.append((*points[k][:2], start + (end-start)*(k-i+1)/(j-i)))
            i = j
        lift = self.ms + extra if self.ms else 380
        if lift >= remaining * 1000:
            return False
        return await dispatch(refs, screen.stroke, path, lift)


async def run(signal, screen, instruction, tap, timeout, *, scroll, live):
    session = getattr(live, "session_type", TypedSession)(
        signal,
        stream(lambda: session, live),
        instruction,
        fps=getattr(live, "fps", 8),
    )

    session.live = live
    live.session = session  # Include failures during WebRTC negotiation, before track().
    dispatch = live.apply

    def acknowledge(key, ok=False, stale=False):
        if key in session._pending_results:
            session.send_result(
                key,
                "skipped" if stale else "succeeded" if ok else "failed",
                code=session.skip_reason if stale else None if ok else "invalid_command",
            )

    def finish_contact(contact, ok=False, stale=False):
        for key in contact.keys:
            acknowledge(key, ok, stale)

    cursor = None
    dragging = None
    deferred = None
    modifier = None
    count = 0
    timeout_scope = asyncio.timeout(timeout)
    async with timeout_scope:
        async with session, live.track(session):
            revision = session.revision
            async for event in session.events():
                if revision != session.revision:
                    cursor = dragging = deferred = modifier = None
                    revision = session.revision
                if event.action is None:
                    if event.update.op == Operation.READY:
                        if modifier is not None:
                            acknowledge(modifier, stale=True)
                            modifier = None
                        # A rejected move must not leave an old target armed.
                        if dragging:
                            finish_contact(dragging)
                        cursor = dragging = None
                    continue
                kind, value = event.action.kind, event.action.value
                update = event.update
                session.command_id = update.command_id
                session.skip_reason = "stale_context"
                visual = not nonvisual(update)
                frame = session.frames.lookup(update.capture_ms) if visual else None
                stale = visual and frame is None
                ok = False
                pair_id = None
                if deferred:
                    first, second = deferred
                    deferred = None
                    if first in session._pending_results:
                        if update.command_id == second:
                            pair_id = first
                        else:
                            acknowledge(first, stale=True)
                if (
                    kind not in ("computer.move", "computer.release", "computer.sleep")
                    or stale
                ):
                    if dragging:
                        finish_contact(dragging, stale=stale)
                        cursor = None
                    dragging = None
                shortcut = None
                if modifier is not None:
                    # A Command chord is one atomic iOS input. Never hold a real key
                    # across commands or acknowledge the modifier ahead of the chord.
                    if modifier in session._pending_results:
                        if kind == "computer.press" and str(value).lower() == "space":
                            shortcut = "spotlight"
                            pair_id = modifier
                        else:
                            acknowledge(modifier)
                    modifier = None
                elif kind == "computer.press":
                    shortcut = PRESS.get(str(value).lower())
                elif kind == "computer.hotkey":
                    shortcut = HOTKEY.get(str(value).lower())
                if stale or kind == "invalid":
                    cursor = dragging = None
                elif kind == "computer.sleep":
                    if dragging:
                        dragging.append(update, wait=value)
                        continue
                    ok = await sleep_command(session, update.command_id, value)
                elif kind == "computer.ink":
                    text = update.command.get("text")
                    content = text.strip() if isinstance(text, str) else ""
                    ok = update.command.get("tool") == "text1" and bool(content)
                    if ok and content.startswith("CLIPBOARD:"):
                        cursor = None
                        payload = clipboard_text(content)
                        ok = False
                        if payload is not None:
                            ok = await dispatch((), screen.prepare_clipboard, payload)
                            stale = not ok
                            count += int(ok)
                    elif ok:
                        session.record_line(update, content)
                elif kind == "computer.hold" and str(value).lower() in COMMAND_KEYS:
                    cursor = None
                    modifier = update.command_id
                    continue
                elif shortcut:
                    cursor = None
                    refs = (update.capture_ms,) if visual else ()
                    ok = await dispatch(refs, screen.press, shortcut)
                    stale = not ok
                    count += int(ok)
                elif (
                    kind == "computer.text"
                    and isinstance(value, str)
                    and 0 < len(value.encode()) <= 4096
                    and all(c == "\n" or ord(c) >= 32 and not 127 <= ord(c) <= 159 for c in value)
                ):
                    cursor = None
                    ok = await dispatch((), screen.type_text, value)
                    stale = not ok
                    count += int(ok)
                elif tap and frame and kind == "computer.move":
                    previous, cursor = cursor, None
                    coords = []
                    for i, (axis, length) in enumerate(((value.x, frame.width), (value.y, frame.height)), 1):
                        v = axis.value
                        if axis.mode == "relative":
                            meta = session.bindings.get(previous[0]) if previous else None
                            if not live.fresh(meta):
                                break
                            v += previous[i] * length / 1000
                        if not 0 <= v < length:
                            break
                        coords.append(1000 * v / length)
                    if len(coords) != 2 and dragging:
                        finish_contact(dragging)
                        dragging = None
                    if len(coords) == 2:
                        cursor = (update.capture_ms, *coords)
                        if dragging:
                            dragging.append(update, cursor)
                            continue
                        ok = True
                elif (
                    kind == "computer.drag"
                    and value == "left"
                    and cursor
                    and not dragging
                ):
                    dragging = Contact(cursor, update)
                    continue
                elif kind == "computer.release":
                    if dragging:
                        if (value in (None, "left") and cursor
                                and all(k in session._pending_results for k in dragging.keys)):
                            ok = await dragging.submit(
                                update, screen, dispatch, timeout_scope.when() - asyncio.get_running_loop().time()
                            )
                            stale = not ok
                            count += int(ok)
                        finish_contact(dragging, ok, stale)
                        cursor = None
                    elif value in (None, "left") or str(value).lower() in COMMAND_KEYS:
                        ok = True  # No contact is physically held between gestures.
                    dragging = None
                elif (
                    tap
                    and frame
                    and kind == "computer.click"
                    and value == "left"
                    and cursor
                ):
                    if update.command_id in session.pairs:
                        deferred = (
                            update.command_id,
                            session.pairs.pop(update.command_id),
                        )
                        continue
                    stamp, x, y = cursor
                    contacts = 2 if pair_id else 1
                    ok = await dispatch(
                        (stamp, update.capture_ms),
                        screen.double_tap if pair_id else tap,
                        x,
                        y,
                    )
                    stale = not ok
                    count += contacts * int(ok)
                elif scroll and kind == "computer.scroll" and (value.dx or value.dy):
                    if cursor:
                        stamp, x, y = cursor
                        ok = await dispatch((stamp, update.capture_ms), scroll, value.dy, value.dx, x, y)
                    else:
                        ok = await dispatch((update.capture_ms,), scroll, value.dy, value.dx)
                    cursor = None
                    stale = not ok
                    count += int(ok)
                else:
                    cursor = None
                if session.end or session.blocked or session.help is not None:
                    break
                if update.command_id not in session._pending_results:
                    # SDK interruption already retired this command.
                    if dragging:
                        finish_contact(dragging, stale=True)
                    dragging = cursor = None
                    continue
                if pair_id:
                    acknowledge(pair_id, ok, stale)
                acknowledge(update.command_id, ok, stale)
                if reported(session.lines):
                    break
    if session.help is not None:
        return {"status": "assistance", "help": session.help}
    status = "confirmation_required" if session.blocked else "incomplete"
    if not session.blocked and reported(session.lines):
        status = "reported"
    report = session.lines[-1] if status == "reported" else "\n".join(session.lines)[-8192:]
    return dict(status=status, report=report, actions=count)
