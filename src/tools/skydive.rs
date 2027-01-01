//! The worker can propose one gesture at a time. The approval task owns the exclusive phone lock through release.
mod approval;
mod worker;
use super::*;
use approval::{CallerContext, Gate};
use serde_json::Value;
use std::process::Stdio;
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader},
    process::Command as Process,
};
use worker::{Pool, Stats};

// Count requests sent for execution, including confirmed device rejections.
// A double tap is one submission. Assistance never resets this counter.
const SUBMISSION_LIMIT: u32 = 100;
fn default_return() -> bool {
    true
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Goal {
    /// Your own public display name if known. Never include task or owner details.
    agent_name: Option<String>,
    /// Your own known avatar or chat bubble color. Pass a common name like pink or blue directly, or #RRGGBB. No hex lookup needed. Omit if unknown.
    agent_color: Option<String>,
    /// Return to ChatGPT after saving final task evidence. Defaults to true. Set false to leave the result visible.
    #[serde(default = "default_return")]
    return_to_chatgpt: bool,
    /// Full objective, destination, limits and requested evidence. At most 8192 UTF-16 units. Never included in the alert.
    #[schemars(length(min = 1, max = 8192))]
    instruction: String,
}
#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Steer {
    request_id: String,
    /// Complete revised objective including unchanged limits, destination and evidence. Replaces the previous instruction.
    #[schemars(length(min = 1, max = 8192))]
    instruction: String,
}
#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct TicketId {
    request_id: String,
}

#[derive(Clone)]
pub struct Skydive {
    gate: Gate,
    exclusive: Arc<Mutex<()>>,
    pool: Pool,
    tool_router: ToolRouter<Self>,
}
impl Skydive {
    pub fn new(
        executable: String,
        alerts: Option<crate::apns::Apns>,
        client: reqwest::Client,
    ) -> Result<Self> {
        let gate = Gate::new(alerts, client)?;
        Ok(Self {
            gate,
            exclusive: Default::default(),
            pool: Pool::new(executable),
            tool_router: Self::tool_router(),
        })
    }
    pub fn callbacks(&self) -> axum::Router {
        self.gate.callbacks()
    }
}
fn fail(reason: &str) -> Reply {
    Reply::error(vec![Block::text(reason.to_string())])
}

#[tool_router]
impl Skydive {
    /// Request one attended objective. Skydive chooses and opens apps from the objective. Return to ChatGPT by default, set return_to_chatgpt=false to leave the result visible. Tell owner to tap the notification or approve in iPhone Control. Immediately call iphone_wait_for_control until terminal. Approval automatically starts Skydive and shares the live display. Never resend.
    #[tool(annotations(
        read_only_hint = false,
        destructive_hint = true,
        idempotent_hint = false,
        open_world_hint = true
    ))]
    async fn iphone_request_control(
        &self,
        ctx: CallerContext,
        Parameters(goal): Parameters<Goal>,
    ) -> Reply {
        if goal.instruction.trim().is_empty() {
            return fail("Provide a nonempty objective.");
        }
        if goal.instruction.encode_utf16().count() > 8192 {
            return fail(
                "Objective exceeds 8192 UTF-16 units. Shorten it before requesting control.",
            );
        }
        self.request(ctx, goal).await
    }

    /// Immediately redirect an existing request when the owner corrects it, even during a wait. No new approval, expanded permissions, undo or replay. Queued means received by relay only. Keep waiting on the same ID.
    #[tool(annotations(
        read_only_hint = false,
        destructive_hint = true,
        idempotent_hint = false,
        open_world_hint = true
    ))]
    async fn iphone_steer_control(
        &self,
        ctx: CallerContext,
        Parameters(p): Parameters<Steer>,
    ) -> Reply {
        self.gate.steer(ctx, p)
    }

    /// Wait through startup, execution and assistance for a terminal result or 20 seconds total. Repeat immediately with the same ID for awaiting_owner, starting or ready (executing). Stop on completed, reported, incomplete, confirmation_required, expired, cancelled or failed. Never resend.
    #[tool(annotations(
        read_only_hint = true,
        destructive_hint = false,
        idempotent_hint = true,
        open_world_hint = false
    ))]
    async fn iphone_wait_for_control(
        &self,
        ctx: CallerContext,
        Parameters(p): Parameters<TicketId>,
    ) -> Reply {
        self.gate.observe(ctx, p.request_id, false).await
    }

    /// Cancel this request or interrupt execution. Check the phone. Never replay uncertain actions.
    #[tool(annotations(
        read_only_hint = false,
        destructive_hint = false,
        idempotent_hint = true,
        open_world_hint = true
    ))]
    async fn iphone_cancel_control(
        &self,
        ctx: CallerContext,
        Parameters(p): Parameters<TicketId>,
    ) -> Reply {
        self.gate.observe(ctx, p.request_id, true).await
    }
}
#[tool_handler(router=self.tool_router)]
impl ServerHandler for Skydive {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build()).with_instructions("Request once, tell owner to tap the notification or approve in iPhone Control, then immediately wait repeatedly on the same ID until terminal. On a correction immediately use iphone_steer_control with the same ID and complete revised objective, then keep waiting. Execution starts automatically. Skydive chooses and opens apps from the objective. Return to ChatGPT by default unless the result must remain visible. Keep waiting during owner assistance. Incomplete reports are not success. Never retry a failed delegation automatically.")
    }
}

// Validate the worker wire format before forwarding the original coordinates.
#[derive(Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
#[allow(dead_code)]
enum Input {
    Tap {
        x: f64,
        y: f64,
    },
    DoubleTap {
        x: f64,
        y: f64,
    },
    Drag {
        x: f64,
        y: f64,
        to_x: f64,
        to_y: f64,
    },
    Clipboard {
        text: String,
    },
    Type {
        text: String,
    },
    Home {},
    Spotlight {},
}

async fn execute(
    phone: &mut Runner,
    goal: Goal,
    pool: Pool,
    stats: &mut Stats,
    budget: &approval::Budget,
    ticket: &approval::Shared,
) -> Reply {
    let Some(mut objective) = ticket.lock().unwrap().updates() else {
        return stats.failure();
    };
    phone.progress(
        "starting",
        Some("Attended task"),
        goal.agent_name.as_deref(),
        goal.agent_color.as_deref(),
    );
    let link = phone.link.clone();
    let key = phone.key.clone();
    let ready = pool.checkout().await;
    let (mut process, warm) = match ready {
        Ok(w) => w,
        Err(reason) => {
            stats.reason = reason;
            return stats.failure();
        }
    };
    stats.warm = Some(warm);
    stats.log("worker_ready");
    let reader = &mut process.reader;
    let writer = &mut process.writer;
    let task = async {
        let mut handoffs = 0u32;
        let mut previous_help = String::new();
        'segment: loop {
            let (revision, instruction) = objective.borrow_and_update().clone();
            let stream = Uuid::new_v4().to_string();
            stats.at("video", "video_setup_failed");
            let mut pump = tokio::task::JoinSet::new();
            let (ip, port, secret) = {
                let link = link.clone();
                let listener = tokio::net::TcpListener::bind(("127.0.0.1", 0)).await?;
                let port = listener.local_addr()?.port();
                let secret = Uuid::new_v4().to_string();
                pump.spawn(link.video(
                    listener,
                    key.clone(),
                    stream.to_string(),
                    secret.clone(),
                    objective.clone(),
                ));
                ("127.0.0.1".to_owned(), port, secret)
            };
            let config = json!({"execution_seconds":crate::EXECUTION_SECONDS,"instruction":instruction,"revision":revision,"ip":ip,"port":port,"key":secret,"previous_help":previous_help,"handoffs":handoffs,"used":stats.submitted - stats.rejected,"stream":stream});
            writer.write_all(format!("{config}\n").as_bytes()).await?;
            loop {
                let index = stats.submitted;
                stats.at("worker", "premature_exit");
                let line = reader.next_line().await?.context("Worker closed")?;
                stats.at("worker", "invalid_message");
                ensure!(line.len() <= 65536, "Worker message too long");
                let value: Value = serde_json::from_str(&line)?;
                if let Some(rev) = value["steer_accepted"].as_u64() {
                    worker::record(
                        stats.session,
                        "steer_accepted",
                        json!({"revision":rev,"receipt_ms":value["receipt_ms"].as_u64()}),
                    );
                    continue;
                }
                if let Some(events) = value["rtc"].as_array() {
                    for event in events.iter().take(17) {
                        worker::record(
                            stats.session,
                            "skydive_rtc",
                            worker::rtc_event(event, handoffs),
                        );
                    }
                }
                if let Some(rows) = value["timing"].as_array() {
                    for row in rows.iter().take(64) {
                        worker::record(
                            stats.session,
                            "command_timing",
                            worker::timing(row, handoffs),
                        );
                    }
                }
                if value.get("failure").is_some() {
                    stats.worker_error(&value);
                    bail!("worker failed")
                }
                let current = value["stream"].as_str().context("Missing screen binding")?;
                Uuid::parse_str(current)?;
                // Never dispatch a proposal overtaken on the way out of the worker.
                let rev = value["revision"]
                    .as_u64()
                    .context("Missing objective revision")?;
                if rev != objective.borrow().0 {
                    if value.get("action").is_some() {
                        worker::record(stats.session, "steer_skipped", json!({"revision":rev}));
                        writer
                            .write_all(b"{\"outcome\":\"rejected\",\"reason\":\"superseded\"}\n")
                            .await?;
                        continue;
                    }
                    stats.at("worker", "steer_too_late");
                    bail!("Objective changed during completion");
                }
                if let Some(help) = value["help"].as_str() {
                    ensure!(value["status"] == "assistance", "invalid assistance");
                    stats.require_capacity()?;
                    pump.shutdown().await;
                    previous_help = help
                        .split_whitespace()
                        .collect::<Vec<_>>()
                        .join(" ")
                        .chars()
                        .take(96)
                        .collect();
                    if previous_help.is_empty() {
                        previous_help = "User input required.".into();
                    }
                    handoffs += 1;
                    stats.at("assistance", "pause_or_resume_failed");
                    stats.log("assistance_requested");
                    let remaining = budget.pause();
                    link.assist(&key, &previous_help).await?;
                    budget.resume(remaining);
                    stats.log("assistance_continued");
                    stats.at("worker", "premature_exit");
                    ensure!(
                        reader.next_line().await?.as_deref() == Some("idle"),
                        "worker did not reset"
                    );
                    writer.write_all(b"begin\n").await?;
                    ensure!(
                        reader.next_line().await?.as_deref() == Some("ready"),
                        "worker unavailable"
                    );
                    stats.at("video", "resume_failed");
                    continue 'segment;
                }
                if let Some(report) = value["report"].as_str() {
                    stats.at("worker", "steer_too_late");
                    ensure!(
                        ticket.lock().unwrap().finish_objective(rev),
                        "Late correction"
                    );
                    stats.at("worker", "invalid_message");
                    let status = value["status"].as_str().context("Invalid status")?;
                    stats.terminal = match status {
                        "reported" if !report.trim().is_empty() => approval::Phase::Completed,
                        "incomplete" => approval::Phase::Incomplete,
                        "confirmation_required" => approval::Phase::ConfirmationRequired,
                        _ => bail!("Invalid result"),
                    };
                    stats.report = Some(report.chars().take(8192).collect());
                    stats.at("handback", "capture_failed");
                    stats.log("handback_started");
                    pump.shutdown().await;
                    let (bytes, inspection) = phone.evidence().await?;
                    if inspection != "ok" {
                        stats.at("handback", inspection);
                        if inspection == "locked" {
                            stats.report = None;
                        }
                        bail!("Final screen blocked");
                    }
                    stats.evidence = Some(bytes);
                    stats.log("evidence_received");
                    stats.at("return", "activation_unconfirmed");
                    stats.return_status = "unconfirmed";
                    stats.return_status =
                        return_to_chatgpt(phone, goal.return_to_chatgpt, stats.terminal).await;
                    stats.log("return_decided");
                    return Ok(handoffs);
                }
                stats.require_capacity()?;
                stats.at("gesture", "gesture_invalid");
                let input = value["action"].clone();
                if input["type"] == "stroke" {
                    let lift = input["lift_ms"].as_f64().context("Missing lift")?;
                    let points: Vec<[f64; 3]> = serde_json::from_value(input["points"].clone())?;
                    ensure!(
                        lift > 0.0
                            && lift < budget.remaining().as_secs_f64() * 1000.0
                            && points.first().is_some_and(|p| p[2] == 0.0)
                            && points.iter().all(|[x, y, t]| (0.0..=1000.0).contains(x)
                                && (0.0..=1000.0).contains(y)
                                && *t <= lift)
                            && points.windows(2).all(|w| w[0][2] < w[1][2]),
                        "Invalid contact"
                    );
                } else {
                    let _: Input = serde_json::from_value(input.clone())?;
                    if let Some(text) = input["text"].as_str() {
                        ensure!(
                            !text.is_empty()
                                && text.len() <= 4096
                                && !text.chars().any(|c| c.is_control() && c != '\n'),
                            "Invalid text"
                        );
                    }
                }
                tracing::info!(
                    index,
                    kind = value["action"]["type"].as_str().unwrap_or("unknown"),
                    "submitting input"
                );
                stats.at("gesture", "acknowledgement_missing");
                stats.submitted += 1;
                if let Some(text) = input["text"].as_str() {
                    worker::record(
                        stats.session,
                        if input["type"] == "clipboard" {
                            "clipboard_submitted"
                        } else {
                            "typing_submitted"
                        },
                        json!({
                            "submission":stats.submitted, "utf16_units":text.encode_utf16().count(),
                            "remaining_ms":budget.remaining().as_millis(),
                            "ready_to_dispatch_ms":value["ready_to_dispatch_ms"].as_u64()
                        }),
                    );
                }
                stats.log("gesture_submitted");
                if rev > 0 {
                    worker::record(
                        stats.session,
                        "steered_input",
                        json!({"revision":rev,"submission":stats.submitted}),
                    );
                }
                let sample = link.frame_stages();
                let sent = Instant::now();
                let ack = phone.stream_input(&input, current).await?;
                let roundtrip = sent.elapsed();
                stats.acknowledged += 1;
                if ack["outcome"] == "rejected" {
                    stats.rejected += 1;
                    worker::record(
                        stats.session,
                        "input_rejected",
                        json!({"reason":ack["reason"]}),
                    );
                }
                stats.log("gesture_acknowledged");
                let mut timing = worker::input_timing(&ack, stats.submitted, roundtrip, sample);
                if let (Some(capture), Some(start)) =
                    (*link.at_ack.borrow(), ack["input_start"].as_f64())
                {
                    let offset = capture - start;
                    if offset.abs() <= crate::EXECUTION_SECONDS as f64 {
                        timing["latest_capture_minus_input_at_ack_us"] =
                            json!((offset * 1e6).round() as i64);
                    }
                }
                if input["type"] == "type" {
                    let fields = link.diagnostics();
                    for key in ["typing_start_received_ms", "typing_completion_received_ms"] {
                        timing[key] = fields[key].clone();
                    }
                }
                worker::record(stats.session, "input_timing", timing);
                stats.at("worker", "premature_exit");
                tracing::info!(index, "acknowledged input");
                writer.write_all(format!("{ack}\n").as_bytes()).await?;
            }
        }
    };
    let result: Result<u32> = task.await;
    if result.is_ok() {
        stats.at("release", "shutdown_unconfirmed");
    } else {
        stats.transport = link.diagnostics();
        if stats.submitted != stats.acknowledged {
            worker::record(stats.session, "input_unconfirmed", stats.transport.clone());
        }
    }
    stats.released = phone.stop_runner().await.is_ok();
    if !stats.released {
        stats.cleanup_error = Some("shutdown_unconfirmed");
    }
    match result {
        Ok(handoffs) if stats.released => {
            pool.recycle(process).await;
            stats.success(handoffs)
        }
        _ => stats.failure(),
    }
}

async fn return_to_chatgpt(
    phone: &mut Runner,
    enabled: bool,
    phase: approval::Phase,
) -> &'static str {
    if phase != approval::Phase::Completed {
        return "skipped";
    }
    if !enabled {
        return "opted_out";
    }
    match phone.return_to_chatgpt().await {
        Ok(_) => "requested",
        Err(_) => "unconfirmed",
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[tokio::test]
    async fn return_only_after_success() {
        let goal: Goal = serde_json::from_value(json!({"instruction":"read"})).unwrap();
        for k in ["app", "switch_apps"] {
            assert!(
                serde_json::from_value::<Goal>(json!({"instruction":"read",(k):null})).is_err()
            );
        }
        assert!(goal.return_to_chatgpt);
        let opt: Goal =
            serde_json::from_value(json!({"instruction":"show","return_to_chatgpt":false}))
                .unwrap();
        assert!(!opt.return_to_chatgpt);
        let (link, peer) = crate::outbound::pair();
        drop(peer);
        let mut phone = Runner {
            key: String::new(),
            link,
            progress: None,
        };
        use approval::Phase::*;
        for phase in [Incomplete, ConfirmationRequired, Cancelled, Expired, Failed] {
            assert_eq!(return_to_chatgpt(&mut phone, true, phase).await, "skipped");
        }
        assert_eq!(
            return_to_chatgpt(&mut phone, false, Completed).await,
            "opted_out"
        );
        assert_eq!(
            return_to_chatgpt(&mut phone, true, Completed).await,
            "unconfirmed"
        );
    }
    #[test]
    fn fixed_inputs_only() {
        for name in ["home", "spotlight"] {
            assert!(serde_json::from_value::<Input>(json!({"type":name})).is_ok());
            assert!(serde_json::from_value::<Input>(json!({"type":name,"extra":true})).is_err());
        }
        for name in ["type", "clipboard"] {
            assert!(serde_json::from_value::<Input>(json!({"type":name,"text":"茶\n☕"})).is_ok());
            assert!(serde_json::from_value::<Input>(json!({"type":name})).is_err());
        }
        assert!(serde_json::from_value::<Input>(json!({"type":"unknown"})).is_err());
    }
}
