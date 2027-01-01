//! A child is checked out for exactly one objective. Dropping the future
//! kills it. Only a clean idle handshake puts it back into the one-slot cache.
use super::*;
use tokio::io::Lines;
use tokio::process::{Child, ChildStdin, ChildStdout};

pub(super) struct Worker {
    child: Child,
    pub reader: Lines<BufReader<ChildStdout>>,
    pub writer: ChildStdin,
}

#[derive(Clone)]
pub(super) struct Pool {
    executable: String,
    idle: Arc<Mutex<Option<Worker>>>,
}
impl Pool {
    pub fn new(executable: String) -> Self {
        Self {
            executable,
            idle: Default::default(),
        }
    }
    fn spawn(&self) -> std::io::Result<Worker> {
        let mut child = Process::new(&self.executable)
            .args(["-E", "-s", "-B"])
            .arg(
                if crate::lab_alerts() && crate::setting("LAB_MODEL", "") == "fixture" {
                    "delegate/orders_fixture.py"
                } else {
                    "delegate/phone.py"
                },
            )
            .env_clear()
            .env("HOME", std::env::var_os("HOME").unwrap_or_default())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()?;
        let reader = BufReader::new(child.stdout.take().unwrap()).lines();
        let writer = child.stdin.take().unwrap();
        Ok(Worker {
            child,
            reader,
            writer,
        })
    }
    pub async fn checkout(&self) -> std::result::Result<(Worker, bool), &'static str> {
        let mut idle = self.idle.lock().await.take();
        if idle
            .as_mut()
            .is_some_and(|w| !matches!(w.child.try_wait(), Ok(None)))
        {
            idle = None;
        }
        let mut worker = match idle {
            Some(w) => (w, true),
            _ => (self.spawn().map_err(|_| "spawn_failed")?, false),
        };
        let start = async {
            worker.0.writer.write_all(b"begin\n").await?;
            worker.0.reader.next_line().await
        };
        readiness(tokio::time::timeout(Duration::from_secs(10), start).await)?;
        Ok(worker)
    }
    pub async fn recycle(&self, mut worker: Worker) {
        let idle = tokio::time::timeout(Duration::from_secs(2), worker.reader.next_line()).await;
        if matches!(idle,Ok(Ok(Some(s))) if s=="idle") {
            *self.idle.lock().await = Some(worker)
        }
    }
}
fn readiness(
    line: std::result::Result<std::io::Result<Option<String>>, tokio::time::error::Elapsed>,
) -> std::result::Result<(), &'static str> {
    match line {
        Err(_) => Err("startup_timeout"),
        Ok(Ok(None) | Err(_)) => Err("premature_exit"),
        Ok(Ok(Some(s))) => match s.as_str() {
            "ready" => Ok(()),
            "reauthenticate" => Err("credential_unavailable"),
            "credential_error" => Err("credential_error"),
            _ => Err("malformed_readiness"),
        },
    }
}

pub(super) struct Stats {
    pub session: Uuid,
    pub transport: Value,
    pub cleanup_error: Option<&'static str>,
    start: Instant,
    pub stage: &'static str,
    pub reason: &'static str,
    pub submitted: u32,
    pub acknowledged: u32,
    pub rejected: u32,
    pub warm: Option<bool>,
    pub released: bool,
    pub report: Option<String>,
    pub evidence: Option<Vec<u8>>,
    pub return_status: &'static str,
    pub terminal: approval::Phase,
}
impl Default for Stats {
    fn default() -> Self {
        Self {
            session: Uuid::new_v4(),
            transport: Value::Null,
            cleanup_error: None,
            start: Instant::now(),
            stage: "worker_startup",
            reason: "premature_exit",
            submitted: 0,
            acknowledged: 0,
            rejected: 0,
            warm: None,
            released: false,
            report: None,
            evidence: None,
            return_status: "skipped",
            terminal: approval::Phase::Incomplete,
        }
    }
}
impl Stats {
    pub fn require_capacity(&mut self) -> Result<()> {
        if self.submitted >= SUBMISSION_LIMIT {
            self.at("execution", "submission_limit_reached");
            bail!("Submission limit reached")
        }
        Ok(())
    }

    pub fn elapsed(&self) -> u128 {
        self.start.elapsed().as_millis()
    }
    pub fn at(&mut self, stage: &'static str, reason: &'static str) {
        self.stage = stage;
        self.reason = reason;
    }
    pub fn log(&self, event: &str) {
        record(
            self.session,
            event,
            json!({"elapsed_ms":self.elapsed(),"warm_worker":self.warm,"gestures_submitted":self.submitted,"gestures_acknowledged":self.acknowledged,"gestures_rejected":self.rejected,"submission_limit":SUBMISSION_LIMIT,"return_to_chatgpt":self.return_status}),
        )
    }
    pub fn diagnostics(&self) -> Value {
        let mut data = json!({"status":"failed","session_id":self.session.to_string(),"phase":self.stage,
        "code":format!("{}.{}",self.stage,self.reason),"reason":self.reason.replace('_'," "),
        "retryable":false,"cleanup_error":self.cleanup_error,
        "elapsed_ms":self.start.elapsed().as_millis(),"return_to_chatgpt":self.return_status,
        "gestures_submitted":self.submitted,"gestures_acknowledged":self.acknowledged,"gestures_rejected":self.rejected,"submission_limit":SUBMISSION_LIMIT,
        "uncertain_input":self.submitted!=self.acknowledged,
        "release":if self.released{"confirmed"}else{"unconfirmed"},"warm_worker":self.warm,
        "next":if self.reason.starts_with("credential"){"Reauthenticate Skydive separately. Never replay input."}else if self.submitted!=self.acknowledged {"Input may have taken effect. Check the screen and stop control if active. Do not replay."}else{"Check the phone. Never replay uncertain input."},"evidence":"unavailable"});
        if let Some(fields) = self.transport.as_object() {
            data.as_object_mut().unwrap().extend(fields.clone());
        }
        data
    }
    fn content(&self, mut data: Value) -> Vec<Block> {
        if self.stage == "handback" || self.evidence.is_some() {
            data["untrusted_report"] = json!(self.report);
            if self.report.is_some() && self.evidence.is_none() {
                data["report_status"] = json!("unverified");
            }
        }
        if let Some(bytes) = &self.evidence {
            data["evidence"] = json!("available");
            return vec![
                Block::text(data.to_string()),
                Block::image(STANDARD.encode(bytes), "image/jpeg"),
            ];
        }
        vec![Block::text(data.to_string())]
    }
    pub fn success(&self, handoffs: u32) -> Reply {
        let status = match self.terminal {
            approval::Phase::Completed => "reported",
            approval::Phase::Incomplete => "incomplete",
            approval::Phase::ConfirmationRequired => "confirmation_required",
            _ => unreachable!("validated report"),
        };
        Reply::success(self.content(json!({"released":self.released,"return_to_chatgpt":self.return_status,
            "status":status,"gestures":self.submitted-self.rejected,"gestures_submitted":self.submitted,
            "gestures_acknowledged":self.acknowledged,"gestures_rejected":self.rejected,
            "submission_limit":SUBMISSION_LIMIT,"handoffs":handoffs,"warm_worker":self.warm})))
    }
    pub fn failure(&self) -> Reply {
        Reply::error(self.content(self.diagnostics()))
    }
    pub fn worker_error(&mut self, value: &Value) {
        let pair = match value["failure"].as_str() {
            Some("credential_unavailable") => ("webrtc", "credential_unavailable"),
            Some("video_refused") => ("video", "video_refused"),
            Some("source_expired") => ("video", "source_expired"),
            Some("video_error") => ("video", "video_error"),
            Some("peer_disconnected") => ("webrtc", "peer_disconnected"),
            Some("data_channel_closed") => ("webrtc", "data_channel_closed"),
            Some("negotiation_failed") => ("webrtc", "negotiation_failed"),
            Some("sdk_validation_failed") => ("gesture", "sdk_validation_failed"),
            Some("unconfirmed_input") => ("gesture", "unconfirmed_input"),
            Some("gesture_error") => ("gesture", "gesture_error"),
            Some("timeout") => ("worker", "timeout"),
            other => other
                .and_then(rtc_code)
                .unwrap_or(("worker", "worker_error")),
        };
        self.at(pair.0, pair.1)
    }
}

// Durations only. Guard starts in Control.handle after any pending capture.
// The remainder includes both WSS directions, scheduling and capture waits.
pub(super) fn input_timing(
    ack: &Value,
    submission: u32,
    elapsed: std::time::Duration,
    sample: Option<[f64; 4]>,
) -> Value {
    let guard = ack["guard_us"].as_u64();
    let perform = ack["perform_us"].as_u64();
    let total = elapsed.as_micros() as u64;
    let remaining = guard
        .zip(perform)
        .and_then(|(g, p)| total.checked_sub(g)?.checked_sub(p));
    let mut out = json!({"submission":submission,"roundtrip_us":total,"guard_us":guard,"perform_us":perform,"other_us":remaining});
    for field in [
        "runner_build",
        "frames",
        "span_us",
        "validation_wait_us",
        "validation_us",
        "cycle_us",
        "geometry_us",
        "target_hz",
    ] {
        if let Some(n) = ack["capture_metrics"][field]
            .as_u64()
            .filter(|n| *n <= 100_000_000)
        {
            out[field] = json!(n);
        }
    }
    if let (Some([start, captured, encoded, checked]), Some(input)) =
        (sample, ack["input_start"].as_f64())
    {
        for (name, duration) in [
            ("sample_capture_us", captured - start),
            ("sample_resize_us", encoded - captured),
            ("sample_check_us", checked - encoded),
            ("sample_check_to_input_us", input - checked),
        ] {
            if (0.0..90.0).contains(&duration) {
                out[name] = json!((duration * 1_000_000.0).round() as u64);
            }
        }
    }
    out
}

fn rtc_code(code: &str) -> Option<(&'static str, &'static str)> {
    const GROUPS: &[(&str, &[&str])] = &[
        (
            "skydive",
            &[
                "remote_error",
                "server_closed",
                "expired",
                "protocol_error",
                "client_closed",
            ],
        ),
        (
            "webrtc",
            &[
                "channel_not_open",
                "data_channel_closed",
                "peer_disconnected",
                "recovery_timeout",
                "handshake_disconnect",
                "buffer_error",
            ],
        ),
        (
            "sdk",
            &[
                "queue_full",
                "decoder_error",
                "sdk_protocol_error",
                "sdk_validation_failed",
            ],
        ),
        (
            "worker",
            &[
                "connection_error",
                "internal_error",
                "timeout",
                "video_error",
            ],
        ),
    ];
    GROUPS
        .iter()
        .find_map(|(phase, codes)| codes.iter().find(|&&c| c == code).map(|&c| (*phase, c)))
}

pub(super) fn rtc_event(row: &Value, segment: u32) -> Value {
    let mut out = json!({"segment":segment});
    for key in ["ms", "buffered", "queued", "pending"] {
        if let Some(n) = row[key].as_u64() {
            out[key] = json!(n);
        }
    }
    let states = &[
        "new",
        "checking",
        "connecting",
        "connected",
        "completed",
        "disconnected",
        "failed",
        "closed",
        "open",
        "closing",
    ][..];
    for (key, allowed) in [
        (
            "event",
            &[
                "ice_change",
                "peer_change",
                "channel_open",
                "server_closed",
                "client_closed",
                "expired",
                "protocol_error",
                "sdk_failure",
                "local_shutdown",
                "result_send_failed",
                "worker_exception",
            ][..],
        ),
        ("peer", states),
        ("ice", states),
        ("channel", states),
        (
            "exception",
            &[
                "ConnectionError",
                "RemoteError",
                "ProtocolError",
                "ValueError",
                "TypeError",
                "KeyError",
                "RuntimeError",
                "TimeoutError",
                "BufferError",
                "OSError",
                "AssertionError",
                "AttributeError",
                "IndexError",
                "InvalidStateError",
                "CancelledError",
                "IncompleteReadError",
                "SignalingError",
                "ConnectionResetError",
                "BrokenPipeError",
            ][..],
        ),
    ] {
        if let Some(v) = row[key].as_str().filter(|v| allowed.contains(v)) {
            out[key] = json!(v);
        }
    }
    if let Some((_, code)) = row["cause"].as_str().and_then(rtc_code) {
        out["cause"] = json!(code);
    }
    out
}

// Worker output also contains private task data. Never log a raw worker message.
pub(super) fn timing(row: &Value, segment: u32) -> Value {
    let mut out = json!({"segment":segment});
    for key in [
        "order",
        "frame",
        "capture_ms",
        "selected_ms",
        "ready_ms",
        "submitted_ms",
        "input_start_ms",
        "ack_ms",
        "prior_frame",
        "queued",
        "pending",
    ] {
        if let Some(n) = row[key].as_i64() {
            out[key] = json!(n);
        }
    }
    for (key, labels) in [
        (
            "kind",
            &[
                "move",
                "click",
                "scroll",
                "drag",
                "release",
                "press",
                "text",
                "ink",
                "final",
                "stop",
                "hangup",
                "confirm",
                "sleep",
                "label",
                "hold",
                "hotkey",
                "annotations.clear",
                "other",
            ][..],
        ),
        (
            "result",
            &[
                "succeeded",
                "failed",
                "queued_interrupt",
                "sdk_frame_missing",
                "invalid_command",
                "conflicting_types",
                "ink_outside_picture",
                "projection_error",
                "worker_skip",
                "unsupported_target",
                "clipboard_target_unavailable",
                "clipboard_write_failed",
                "clipboard_return_failed",
                "stream_changed",
                "worker_frame_missing",
                "pending_interrupt",
                "unprocessed",
                "accepted",
                "ignored",
            ][..],
        ),
    ] {
        if let Some(label) = row[key].as_str().filter(|v| labels.contains(v)) {
            out[key] = json!(label);
        }
    }
    out
}

pub(super) fn record(session: Uuid, event: &str, mut fields: Value) {
    fields["timestamp_ms"] = json!(
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis()
    );
    fields["session_id"] = json!(session.to_string());
    fields["event"] = json!(event);
    // All fields are fixed labels, counters and locally generated IDs.
    use std::io::Write;
    let _ = writeln!(std::io::stdout().lock(), "{fields}");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn capture_diagnostics_only_include_known_numbers() {
        let row = input_timing(
            &json!({"capture_metrics":{"frames":12,"cycle_us":"secret","geometry_us":-1,"text":"secret","span_us":100000001}}),
            1,
            std::time::Duration::ZERO,
            None,
        );
        assert_eq!(row["frames"], 12);
        for name in ["cycle_us", "geometry_us", "text", "span_us"] {
            assert!(row.get(name).is_none());
        }
    }

    #[test]
    fn input_durations_do_not_assume_synchronized_clocks() {
        let elapsed = std::time::Duration::from_micros(850000);
        let row = input_timing(
            &json!({"guard_us":70000, "perform_us":400000, "private":"secret"}),
            1,
            elapsed,
            None,
        );
        assert_eq!(
            row,
            json!({"submission":1,"roundtrip_us":850000,"guard_us":70000,"perform_us":400000,"other_us":380000})
        );
        assert!(input_timing(&json!({}), 2, elapsed, None)["other_us"].is_null());
        assert!(
            input_timing(
                &json!({"guard_us":850001,"perform_us":100}),
                3,
                elapsed,
                None
            )["other_us"]
                .is_null()
        );
        let timed = input_timing(
            &json!({"input_start":10.5}),
            1,
            elapsed,
            Some([10.0, 10.02, 10.035, 10.06]),
        );
        assert_eq!(timed["sample_capture_us"], 20000);
        assert_eq!(timed["sample_resize_us"], 15000);
        assert_eq!(timed["sample_check_us"], 25000);
        assert_eq!(timed["sample_check_to_input_us"], 440000);
    }

    #[test]
    fn timing_excludes_content() {
        let typed = json!({"result":"unsupported_target","text":"private"});
        assert_eq!(
            timing(&typed, 0),
            json!({"result":"unsupported_target","segment":0})
        );
        let row = json!({"kind":"final","frame":12,"ready_ms":43,"capture_ms":-1,"result":"private","text":"private","queued":"private"});
        assert_eq!(
            timing(&row, 1),
            json!({"kind":"final","frame":12,"ready_ms":43,"capture_ms":-1,"segment":1})
        );
    }

    #[tokio::test(start_paused = true)]
    async fn classify_readiness() {
        let timeout = tokio::time::timeout(Duration::from_secs(10), std::future::pending()).await;
        assert_eq!(readiness(timeout), Err("startup_timeout"));
        assert_eq!(readiness(Ok(Ok(None))), Err("premature_exit"));
        for (line, reason) in [
            ("secret", "malformed_readiness"),
            ("reauthenticate", "credential_unavailable"),
            ("credential_error", "credential_error"),
        ] {
            assert_eq!(readiness(Ok(Ok(Some(line.into())))), Err(reason));
        }
    }
    #[test]
    fn cap_counts_submissions_including_known_rejections_across_segments() {
        let mut stats = Stats::default();
        for segment in [SUBMISSION_LIMIT / 2, SUBMISSION_LIMIT] {
            while stats.submitted < segment {
                stats.require_capacity().unwrap();
                stats.submitted += 1;
                stats.acknowledged += 1;
                stats.rejected += stats.submitted % 2;
            }
        }
        assert!(stats.require_capacity().is_err());
        let response = stats.failure();
        let data: Value =
            serde_json::from_str(&response.content[0].as_text().unwrap().text).unwrap();
        assert_eq!(data["code"], "execution.submission_limit_reached");
        assert_eq!(data["submission_limit"], SUBMISSION_LIMIT);
        assert_eq!(data["gestures_rejected"], stats.rejected);
        assert_eq!(data["uncertain_input"], false);
    }

    #[test]
    fn failed_handback_keeps_report_private() {
        let stats = Stats {
            stage: "handback",
            reason: "capture_failed",
            report: Some("fixture private".into()),
            released: true,
            ..Default::default()
        };
        assert!(!stats.diagnostics().to_string().contains("fixture private"));
        let r = stats.failure();
        let data: Value = serde_json::from_str(&r.content[0].as_text().unwrap().text).unwrap();
        assert_eq!(data["untrusted_report"], "fixture private");
        assert_eq!(data["report_status"], "unverified");
        assert_eq!(data["code"], "handback.capture_failed");
        assert_eq!(r.content.len(), 1);
        assert_eq!(data["evidence"], "unavailable");
        assert_eq!(data["release"], "confirmed");
    }

    #[test]
    fn rtc_sanitization() {
        let raw = json!({"event":"result_send_failed","ms":21,"peer":"connected","channel":"closed","ice":"private","exception":"private","cause":"channel_not_open","buffered":0,"pending":"private","message":"private"});
        assert_eq!(
            rtc_event(&raw, 2),
            json!({"segment":2,"event":"result_send_failed","ms":21,"peer":"connected","channel":"closed","cause":"channel_not_open","buffered":0})
        );
        assert_eq!(
            rtc_event(&json!({"event":"private","cause":"private"}), 0),
            json!({"segment":0})
        );
    }

    #[test]
    fn specific_and_sanitized() {
        let mut stats = Stats {
            submitted: 2,
            acknowledged: 1,
            cleanup_error: Some("shutdown_unconfirmed"),
            ..Default::default()
        };
        for (code, phase) in [
            ("source_expired", "video"),
            ("negotiation_failed", "webrtc"),
            ("gesture_error", "gesture"),
            ("sdk_validation_failed", "gesture"),
            ("unconfirmed_input", "gesture"),
            ("server_closed", "skydive"),
            ("remote_error", "skydive"),
            ("channel_not_open", "webrtc"),
            ("sdk_protocol_error", "sdk"),
            ("secret", "worker"),
        ] {
            stats.worker_error(&json!({"failure":code,"detail":"secret"}));
            let r = stats.failure();
            let raw = &r.content[0].as_text().unwrap().text;
            assert!(!raw.contains("secret"));
            let data: Value = serde_json::from_str(raw).unwrap();
            assert_eq!(data["phase"], phase);
            assert_eq!(data["retryable"], false);
            assert_eq!(data["uncertain_input"], true);
            assert_eq!(data["cleanup_error"], "shutdown_unconfirmed");
        }
    }

    #[test]
    fn failed_return_and_release_preserve_verified_task_evidence() {
        let mut stats = Stats {
            evidence: Some(vec![1, 2, 3]),
            report: Some("fixture result".into()),
            return_status: "unconfirmed",
            terminal: approval::Phase::Completed,
            released: true,
            ..Default::default()
        };
        for ok in [true, false] {
            stats.released = ok;
            let reply = if ok {
                stats.success(0)
            } else {
                stats.failure()
            };
            let data: Value =
                serde_json::from_str(&reply.content[0].as_text().unwrap().text).unwrap();
            assert!(data.get("foreground").is_none());
            assert_eq!(data["untrusted_report"], "fixture result");
            assert_eq!(data["return_to_chatgpt"], "unconfirmed");
            assert_eq!(data["evidence"], "available");
            assert_eq!(reply.content[1].as_image().unwrap().data, "AQID");
            assert!(!stats.diagnostics().to_string().contains("fixture result"));
            if ok {
                assert_eq!(data["released"], true)
            } else {
                assert_eq!(data["release"], "unconfirmed")
            }
        }
    }
}
