//! One WSS per approval. One in-flight command, no replay. Only the latest
//! video packet is retained. The worker connects once over private loopback.
use anyhow::{Context, Result, ensure};
use axum::body::Bytes;
use axum::extract::ws::{Message, WebSocket};
use serde_json::{Value, json};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::TcpListener,
    sync::{mpsc, oneshot, watch},
};

use std::{
    sync::{Arc, Mutex},
    time::Instant,
};

type Trace = Arc<Mutex<Transport>>;
#[derive(Default)]
struct Transport {
    code: Option<u16>,
    end: Option<&'static str>,
    last_video: Option<Instant>,
    typing_started_ms: Option<u64>,
    typing_finished_ms: Option<u64>,
    pending: Option<(&'static str, Instant)>,
}
fn allowed(value: &str, choices: &[&'static str]) -> Option<&'static str> {
    choices.iter().copied().find(|v| *v == value)
}
impl Transport {
    fn close(&mut self, code: Option<u16>, reason: &str) {
        self.code = code;
        self.end = Some(
            allowed(
                reason,
                &[
                    "runner_receive_failed",
                    "runner_command_failed",
                    "gesture_failed",
                    "reply_send_failed",
                    "video_send_failed",
                    "stopped",
                    "revoked",
                    "runner_deadline",
                    "assistance_timeout",
                ],
            )
            .unwrap_or("peer_close"),
        );
    }
    // Diagnostic packets are never replies and cannot complete a pending input.
    fn typing_event(&mut self, packet: &[u8]) {
        if let Some(("type", sent)) = self.pending {
            let ms = sent.elapsed().as_millis() as u64;
            match packet {
                b"TS" => self.typing_started_ms = Some(ms),
                b"TF" => self.typing_finished_ms = Some(ms),
                _ => (),
            }
        }
    }
    fn input(&mut self, kind: &str) {
        self.typing_started_ms = None;
        self.typing_finished_ms = None;
        self.pending = Some((
            allowed(
                kind,
                &[
                    "tap",
                    "double_tap",
                    "type",
                    "clipboard",
                    "home",
                    "spotlight",
                    "drag",
                    "stroke",
                ],
            )
            .unwrap_or("unknown"),
            Instant::now(),
        ));
    }
    fn fields(&self) -> Value {
        let now = Instant::now();
        json!({"ws_close_code":self.code,"ws_end":self.end,
            "last_video_age_ms":self.last_video.map(|v|now.duration_since(v).as_millis()),
            "typing_start_received_ms":self.typing_started_ms,
            "typing_completion_received_ms":self.typing_finished_ms,
            "pending_gesture":self.pending.map(|p|p.0),
            "ack_wait_ms":self.pending.map(|p|now.duration_since(p.1).as_millis()),
            "video_while_pending":self.pending.map(|p|self.last_video.is_some_and(|v|v>=p.1))})
    }
}

fn ws_error(error: &axum::Error, fallback: &'static str) -> &'static str {
    use std::io::ErrorKind::*;
    use tungstenite::{Error, error::ProtocolError};
    let mut cause = std::error::Error::source(error);
    while let Some(e) = cause {
        match e.downcast_ref::<Error>() {
            Some(Error::Protocol(ProtocolError::ResetWithoutClosingHandshake)) => {
                return "reset_without_close";
            }
            Some(Error::Protocol(_)) => return "protocol_error",
            Some(Error::Capacity(_)) => return "capacity_error",
            Some(Error::ConnectionClosed | Error::AlreadyClosed) => return "socket_closed",
            _ => (),
        }
        if let Some(io) = e.downcast_ref::<std::io::Error>() {
            return match io.kind() {
                ConnectionReset => "connection_reset",
                BrokenPipe => "broken_pipe",
                TimedOut => "timed_out",
                UnexpectedEof => "unexpected_eof",
                ConnectionAborted => "connection_aborted",
                _ => fallback,
            };
        }
        cause = e.source();
    }
    fallback
}
type Call = (Bytes, oneshot::Sender<Bytes>);
#[derive(Clone)]
pub struct Link {
    trace: Trace,
    continued: watch::Receiver<uuid::Uuid>,
    send: mpsc::Sender<Call>,
    frames: watch::Receiver<Bytes>,
    pub at_ack: watch::Receiver<Option<f64>>,
}
pub struct Peer {
    trace: Trace,
    continued: watch::Sender<uuid::Uuid>,
    calls: mpsc::Receiver<Call>,
    frames: watch::Sender<Bytes>,
    at_ack: watch::Sender<Option<f64>>,
}
pub fn pair() -> (Link, Peer) {
    let (signal, continued) = watch::channel(uuid::Uuid::nil());
    let (send, calls) = mpsc::channel(1);
    let (tx, frames) = watch::channel(Bytes::new());
    let (ack_tx, at_ack) = watch::channel(None);
    let trace = Trace::default();
    (
        Link {
            send,
            continued,
            frames,
            at_ack,
            trace: trace.clone(),
        },
        Peer {
            calls,
            continued: signal,
            frames: tx,
            at_ack: ack_tx,
            trace,
        },
    )
}
impl Peer {
    pub async fn serve(mut self, mut socket: WebSocket) -> Result<()> {
        let write_error =
            |e: &axum::Error| self.trace.lock().unwrap().end = Some(ws_error(e, "write_error"));
        socket
            .send(Message::Text("connected".into()))
            .await
            .inspect_err(write_error)?;
        let mut pending: Option<oneshot::Sender<Bytes>> = None;
        let mut stopping = false;
        let mut paused = false;
        let profile = crate::lab_alerts() && crate::setting("LAB_MODEL", "") == "pipeline";
        let mut gesture = false;
        loop {
            tokio::select! {
                call = self.calls.recv(), if pending.is_none() => {
                    let (bytes, reply) = call.context("released")?;
                    ensure!(!reply.is_closed(), "cancelled");
                    let req=serde_json::from_slice::<Value>(&bytes)?;
                    stopping = req["op"] == "stop";
                    gesture = req["op"] == "input";
                    if req["op"]=="assist" {paused=true; self.frames.send_replace(Bytes::new());}
                    if req["op"]=="resume" {paused=false;}
                    ensure!(!paused || stopping || req["op"]=="assist","input paused");
                    pending = Some(reply);
                    if gesture { self.trace.lock().unwrap().input(req["action"]["type"].as_str().unwrap_or_default()); }
                    socket.send(Message::Binary(bytes)).await.inspect_err(write_error)?;
                }
                message = socket.recv() => match message.context("disconnected").inspect_err(|_|self.trace.lock().unwrap().end=Some("eof"))?
                    .inspect_err(|e|self.trace.lock().unwrap().end=Some(ws_error(e,"read_error")))? {
                    Message::Binary(b) if b.first() == Some(&b'V') && b.len() < 4_001_024 => {
                        if profile && let Some(t) = std::str::from_utf8(b[1..].split(|v| *v == 10).next().unwrap_or_default()).ok()
                            .and_then(|s|s.split_whitespace().nth(1)?.parse::<f64>().ok()) {
                            eprintln!("pipeline frame {t}");
                            eprintln!("rx {t} {}",std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)?.as_secs_f64());
                        }
                        if !paused {self.trace.lock().unwrap().last_video=Some(Instant::now());self.frames.send_replace(b.slice(1..));}
                    }
                    Message::Binary(b) if b.first()==Some(&b'C') && b.len()==37 && paused=>{
                        self.continued.send_replace(uuid::Uuid::parse_str(std::str::from_utf8(&b[1..])?)?);
                    }
                    Message::Binary(b) if matches!(b.as_ref(), b"TS" | b"TF") => {
                        self.trace.lock().unwrap().typing_event(&b);
                    }
                    Message::Binary(b) if b.first() == Some(&b'R') => {
                        if gesture {
                            if profile { eprintln!("pipeline ack"); }
                            // Snapshot before releasing the waiter, so no later frame can enter this measurement.
                            self.at_ack.send_replace(frame_stages(&self.frames.borrow()).map(|v| v[0]));
                            self.trace.lock().unwrap().pending=None;
                            gesture = false;
                        }
                        pending.take().context("unsolicited reply")?.send(b.slice(1..)).map_err(|_|anyhow::anyhow!("abandoned"))?;
                        if stopping {
                            // The acknowledged Stop ends phone I/O. Wait for the
                            // owner to consume the reply before closing this channel.
                            std::future::pending::<()>().await;
                        }
                    }
                    Message::Ping(_) | Message::Pong(_) => (),
                    Message::Close(frame)=>{
                        self.trace.lock().unwrap().close(frame.as_ref().map(|f|f.code), frame.as_ref().map_or("",|f|f.reason.as_str()));
                        anyhow::bail!("closed")
                    }
                    _ => { self.trace.lock().unwrap().end=Some("malformed_message"); anyhow::bail!("closed or malformed") }
                }
            }
        }
    }
}
impl Link {
    pub fn diagnostics(&self) -> Value {
        self.trace.lock().unwrap().fields()
    }
    pub async fn closed(&self) {
        self.send.closed().await
    }
    // Snapshot the latest frame header before input. Keep no image or app metadata.
    pub fn frame_stages(&self) -> Option<[f64; 4]> {
        let frame = self.frames.borrow();
        frame_stages(&frame)
    }
    pub async fn request(&self, b: Vec<u8>) -> Result<Bytes> {
        let (tx, rx) = oneshot::channel();
        self.send
            .try_send((b.into(), tx))
            .map_err(|_| anyhow::anyhow!("link unavailable"))?;
        Ok(rx.await?)
    }
    pub async fn assist(&self, key: &str, instruction: &str) -> Result<()> {
        let id = uuid::Uuid::new_v4();
        let mut continued = self.continued.clone();
        let request =
            json!({"op":"assist","key":key,"id":id.to_string(),"instruction":instruction});
        ensure!(
            self.request(serde_json::to_vec(&request)?).await? == b"paused"[..],
            "pause not acknowledged"
        );
        continued.wait_for(|v| *v == id).await?;
        let resume = json!({"op":"resume","key":key,"id":id.to_string()});
        ensure!(
            self.request(serde_json::to_vec(&resume)?).await? == b"resumed"[..],
            "resume not acknowledged"
        );
        Ok(())
    }
    pub async fn video(
        mut self,
        listener: TcpListener,
        key: String,
        stream: String,
        secret: String,
        mut objective: watch::Receiver<(u64, String)>,
    ) -> Result<()> {
        let (socket, _) = listener.accept().await?;
        drop(listener);
        socket.set_nodelay(true)?;
        let mut socket = BufReader::new(socket);
        let mut line = String::new();
        (&mut socket).take(4096).read_line(&mut line).await?;
        let mut req: Value = serde_json::from_str(&line)?;
        ensure!(
            req == json!({"op":"skydive_video","key":secret,"stream":stream}),
            "invalid worker"
        );
        req["key"] = json!(key);
        self.frames.borrow_and_update();
        let ack = self.request(serde_json::to_vec(&req)?).await?;
        ensure!(
            ack.starts_with(b"live ") && ack.ends_with(b"\n"),
            "video refused"
        );
        socket.write_all(&ack).await?;
        loop {
            tokio::select! {
                biased;
                changed = objective.changed() => {
                    if changed.is_err() {break;}
                    let update = serde_json::to_vec(&*objective.borrow_and_update())?;
                    socket.write_all(format!("steer {}\n",update.len()).as_bytes()).await?;
                    socket.write_all(&update).await?;
                    continue;
                }
                changed = self.frames.changed() => if changed.is_err(){break;},
            }
            let frame = self.frames.borrow_and_update().clone();
            if !frame.is_empty() {
                socket.write_all(&frame).await?;
            }
        }
        Ok(())
    }
}

fn frame_stages(frame: &[u8]) -> Option<[f64; 4]> {
    let header = std::str::from_utf8(frame.split(|b| *b == b'\n').next()?).ok()?;
    let mut fields = header.split_whitespace().skip(1);
    let mut stamps = [0.0; 4];
    for stamp in &mut stamps {
        *stamp = fields.next()?.parse::<f64>().ok()?;
    }
    Some(stamps)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    #[test]
    fn typing_markers_are_not_acks_and_reset_between_inputs() {
        let mut t = Transport::default();
        t.input("type");
        t.typing_event(b"TS");
        assert!(t.fields()["typing_start_received_ms"].is_number());
        assert!(t.fields()["typing_completion_received_ms"].is_null());
        t.typing_event(b"TF");
        assert!(t.fields()["typing_completion_received_ms"].is_number());
        assert_eq!(t.fields()["pending_gesture"], "type");
        t.input("tap");
        t.typing_event(b"TS");
        assert!(t.fields()["typing_start_received_ms"].is_null());
        assert!(t.fields()["typing_completion_received_ms"].is_null());
    }

    #[test]
    fn disconnected_tap_keeps_only_sanitized_details() {
        let mut trace = Transport::default();
        trace.input("tap");
        trace.close(Some(1011), "gesture_failed");
        let fields = trace.fields();
        assert_eq!(fields["pending_gesture"], "tap");
        assert_eq!(fields["ws_end"], "gesture_failed");
        assert_eq!(fields["ws_close_code"], 1011);
        assert!(fields["last_video_age_ms"].is_null());
        trace.input("private text");
        trace.close(Some(1000), "private reason");
        assert!(!trace.fields().to_string().contains("private"));
        assert_eq!(trace.fields()["ws_end"], "peer_close");
        let err = axum::Error::new(tungstenite::Error::Protocol(
            tungstenite::error::ProtocolError::ResetWithoutClosingHandshake,
        ));
        assert_eq!(ws_error(&err, "read_error"), "reset_without_close");
    }

    #[test]
    fn separates_stalled_ack_from_stalled_video() {
        let now = Instant::now();
        let mut trace = Transport {
            last_video: Some(now - Duration::from_secs(21)),
            pending: Some(("tap", now - Duration::from_secs(20))),
            ..Default::default()
        };
        let stalled = trace.fields();
        assert_eq!(stalled["video_while_pending"], false);
        assert!(stalled["last_video_age_ms"].as_u64().unwrap() >= 21000);
        trace.last_video = Some(now);
        let live = trace.fields();
        assert_eq!(live["video_while_pending"], true);
        assert!(live["ack_wait_ms"].as_u64().unwrap() >= 20000);
        trace.pending = None;
        assert!(trace.fields()["ack_wait_ms"].is_null());
        assert!(trace.fields()["video_while_pending"].is_null());
    }
}
