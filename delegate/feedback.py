"""Opt-in Phone Lab timing. Keep only relative numbers and fixed category names."""

import time
from worker import TypedSession, Operation

KINDS = {
    "computer." + k: k
    for k in (
        "move",
        "click",
        "scroll",
        "drag",
        "release",
        "ink",
        "stop",
        "hangup",
        "wait",
        "sleep",
        "confirm",
    )
}


class Feedback:
    def __init__(self):
        self.origin = time.monotonic()
        self.frames = {}
        self.commands = {}
        self.receipts = {}
        self.images = []
        self.actions = []
        self.edges = []
        self.invalidations = []
        self.sends = []
        self.inflight = None
        self.select = None
        self.current = None
        self.busy = False

    def ms(self, at=None):
        return round(((time.monotonic() if at is None else at) - self.origin) * 1000, 3)

    def image(self, kind, meta, start, http):
        # No image data, IDs, text or tool arguments are persisted.
        stage = (
            "settle"
            if self.busy and kind == "observe"
            else "background"
            if kind == "observe"
            else kind
        )
        values = meta.get("lab_profile_us", {})
        self.images.append(
            dict(
                stage=stage,
                start=self.ms(start),
                http=self.ms(http),
                ready=self.ms(),
                samples=meta.get("lab_samples", 0),
                processing=meta["processing_ms"],
                **{
                    k: round(values[k] / 1000, 3)
                    for k in (
                        "initial",
                        "perform",
                        "guards",
                        "capture",
                        "jpeg",
                        "rpc",
                        "motion",
                        "settle",
                    )
                    if k in values
                },
            )
        )

    def selected(self, generation):
        self.select = dict(
            index=len(self.frames),
            image=len(self.images) - 1,
            selected=self.ms(),
            generation=generation,
        )

    def stamped(self, stamp):
        # Called on the encoder thread. aiortc awaits the encode before sending.
        if self.select is not None:
            self.frames[stamp.capture_ms] = self.select
            self.inflight = self.select

    def attach(self, sender, pc):
        # Instance-local hooks. Observe only RTP header fields for the primary
        # video SSRC. RTCP, other tracks and retransmissions are excluded.
        encode = sender._next_encoded_frame
        send = sender.transport._send_rtp

        async def wrapped_encode(*a, **kw):
            self.inflight = None
            packet = await encode(*a, **kw)
            if packet and self.inflight is not None:
                self.inflight["encoded"] = self.ms()
            return packet

        async def wrapped_send(data):
            frame = self.inflight
            marker = (
                frame is not None
                and "sent" not in frame
                and len(data) >= 12
                and data[1] & 128
                and not 192 <= data[1] <= 223
                and int.from_bytes(data[8:12], "big") == sender._ssrc
                and int.from_bytes(data[4:8], "big")
                == sender._RTCRtpSender__rtp_timestamp
            )
            await send(data)
            if marker:
                frame["sent"] = self.ms()
                for k, t in (
                    ("rtcp", sender._RTCRtpSender__rtt),
                    ("sctp", getattr(pc.sctp, "_srtt", None)),
                ):
                    if t is not None:
                        frame[k] = round(t * 1000, 2)

        sender._next_encoded_frame = wrapped_encode
        sender.transport._send_rtp = wrapped_send

    def received(self, update, received, valid):
        ref = self.frames.get(update.capture_ms, {})
        self.commands[update.command_id] = dict(
            kind=KINDS.get(update.command.get("type"), "other"),
            at=self.ms(received),
            frame=ref.get("index"),
            valid=valid,
            order=len(self.commands),
        )

        if (
            update.command.get("type") == "computer.scroll"
            and type(update.command.get("dy")) is int
        ):
            self.commands[update.command_id]["dy"] = update.command["dy"]

    def reported(self, fields, key):
        event = self.commands.get(fields.get("command_id"))
        if event is not None:
            event["reported"] = self.ms()
            event["stale"] = fields.get("status") == "skipped"
            event["ok"] = fields.get("status") == "succeeded"
            self.receipts[key] = event

    def accepted(self, key):
        event = self.receipts.pop(key, None)
        if event is not None:
            event["receipt"] = self.ms()

    def begin(self, queued, acquired, refs):
        self.busy = True
        self.actions.append(
            dict(
                command=self.current["order"],
                queued=self.ms(queued),
                acquired=self.ms(acquired),
                image=len(self.images),
                references=[self.frames.get(ref, {}).get("index") for ref in refs],
            )
        )

    def stable(self, at, generation):
        self.actions[-1].update(
            stable=self.ms(at), generation=generation, last=len(self.images) - 1
        )
        self.busy = False

    def export(self):
        return dict(
            images=self.images,
            actions=self.actions,
            frames=list(self.frames.values()),
            commands=list(self.commands.values()),
            changes=self.invalidations,
            edge_only=self.edges,
        )


class MeasuredSession(TypedSession):
    """Lab-only timing hooks. Production never imports this module."""
    trace = None

    def frame(self, image, sequence, captured):
        if self.trace:
            self.trace.selected(self.frames.generation)
            if sequence is not None:
                self.trace.select.update(source=sequence, captured=self.trace.ms(captured))
        frame = super().frame(image, sequence, captured)
        if self.trace:
            self.trace.select["submitted"] = self.trace.ms()
        return frame

    def bind(self, stamp, metadata):
        super().bind(stamp, metadata)
        if self.trace:
            self.trace.stamped(stamp)

    def _add_tracks(self, pc, warmed):
        self.trace = self.live.trace
        super()._add_tracks(pc, warmed)
        if self.trace:
            sender, = (s for s in pc.getSenders() if s.track and s.track.kind == "video")
            self.trace.attach(sender, pc)

    def _deliver(self, batch, received):
        if self.trace:
            for update in batch.updates:
                if update.op == Operation.READY and update.command:
                    self.trace.received(update, received, self.frames.lookup(update.capture_ms) is not None)
        super()._deliver(batch, received)

    def _report(self, **fields):
        key = super()._report(**fields)
        if self.trace:
            self.trace.reported(fields, key)
        return key

    def _accept(self, receipt):
        super()._accept(receipt)
        if self.trace:
            self.trace.accepted(receipt.client_event_id)

    async def events(self):
        async for event in super().events():
            if self.trace and event.action is not None:
                self.trace.current = self.trace.commands[event.update.command_id]
                self.trace.current["dispatch"] = self.trace.ms()
            yield event

    async def __aexit__(self, *args):
        result = await super().__aexit__(*args)
        live, session, screen = self.live, self, self.live.lab
        first = next(
            (e.at for e in session.lifecycle if e.kind == "first.frame.video"), None
        )
        if first:
            live.durations["first_video"] = first - live.started
        if session.last_ink and live.last_done:
            live.durations["last_input_to_report"] = session.last_ink - live.last_done
            live.durations["after_report"] = time.monotonic() - session.last_ink
        screen.calls["sdk_stale"] += sum(
            e.kind == "command.stale" for e in session.lifecycle
        )
        return result
