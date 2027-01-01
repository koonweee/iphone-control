//! A ticket has two independent random identifiers. Only the caller gets the
//! capability. Only the phone gets the challenge. Neither is a runner key.
use super::*;
use axum::{Json, Router, extract::DefaultBodyLimit, http::StatusCode, routing::post};
use hmac::{Hmac, Mac};
use std::sync::Mutex as SyncMutex;
use std::time::{SystemTime, UNIX_EPOCH};
use tokio::{sync::watch, time::Instant as Clock};

const APPROVE: Duration = Duration::from_secs(120);
const START: Duration = Duration::from_secs(15);
const RUN: Duration = Duration::from_secs(crate::EXECUTION_SECONDS);
// An active deadline or a fixed, non-renewable owner window.
pub(super) struct Budget {
    deadline: watch::Sender<(Clock, bool)>,
}
impl Budget {
    pub fn remaining(&self) -> Duration {
        self.deadline
            .borrow()
            .0
            .saturating_duration_since(Clock::now())
    }
    pub fn pause(&self) -> Duration {
        let now = Clock::now();
        let (end, paused) = self
            .deadline
            .send_replace((now + Duration::from_secs(30), true));
        debug_assert!(!paused);
        end.saturating_duration_since(now)
    }
    pub fn resume(&self, remaining: Duration) {
        self.deadline
            .send_replace((Clock::now() + remaining, false));
    }
    async fn expired(&self) -> bool {
        let mut rx = self.deadline.subscribe();
        loop {
            let (end, help) = *rx.borrow_and_update();
            tokio::select! {biased;
                _=rx.changed()=>continue,
                _=tokio::time::sleep_until(end)=>return help,
            }
        }
    }
}
const POLL: Duration = Duration::from_secs(20);

pub(super) type CallerContext = rmcp::service::RequestContext<rmcp::RoleServer>;
type Owner = [u8; 32];
fn caller(ctx: &CallerContext) -> Option<Owner> {
    let parts = ctx.extensions.get::<axum::http::request::Parts>()?;
    let mut digest = Sha256::new();
    digest.update(parts.headers.get("authorization")?.as_bytes());
    for k in [
        "mcp-session-id",
        "x-openai-conversation-id",
        "x-openai-thread-id",
    ] {
        digest.update([0]);
        if let Some(v) = parts.headers.get(k) {
            digest.update(v.as_bytes())
        }
    }
    for k in ["openai/session", "openai/conversationId", "openai/threadId"] {
        digest.update([0]);
        if let Some(v) = ctx.meta.get(k).and_then(Value::as_str) {
            digest.update(v.as_bytes())
        }
    }
    Some(digest.finalize().into())
}
fn epoch() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}
fn sign(key: &str, message: &str) -> String {
    let mut mac = Hmac::<Sha256>::new_from_slice(key.as_bytes()).unwrap();
    mac.update(message.as_bytes());
    hex::encode(mac.finalize().into_bytes())
}
fn name(agent: Option<&str>) -> String {
    let clean = agent
        .unwrap_or("")
        .chars()
        .filter(|c| c.is_alphanumeric() || " -_.".contains(*c))
        .take(32)
        .collect::<String>();
    let clean = clean.trim();
    if clean.is_empty() {
        "An agent".into()
    } else {
        clean.into()
    }
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Event {
    nonce: String,
    event: String,
    elapsed_ms: u64,
    startup_ms: Option<[u64; 4]>,
    proof: String,
}
#[derive(Clone, Copy, PartialEq, Debug)]
pub(super) enum Phase {
    Awaiting,
    Starting,
    Ready,
    Expired,
    Cancelled,
    Failed,
    Completed,
    Incomplete,
    ConfirmationRequired,
}
impl Phase {
    fn label(self) -> &'static str {
        match self {
            Self::Awaiting => "awaiting_owner",
            Self::Starting => "starting",
            Self::Ready => "ready",
            Self::Expired => "expired",
            Self::Cancelled => "cancelled",
            Self::Failed => "failed",
            Self::Completed => "completed",
            Self::Incomplete => "incomplete",
            Self::ConfirmationRequired => "confirmation_required",
        }
    }
    fn active(self) -> bool {
        matches!(self, Self::Awaiting | Self::Starting | Self::Ready)
    }
}

pub(super) struct Ticket {
    alert: String,
    session: Uuid,
    created: Clock,
    link: Option<crate::outbound::Link>,

    accent: String,
    owner: Owner,
    id: String,
    nonce: String,
    expires: u64,
    until: Clock,
    phase: Phase,
    changes: watch::Sender<Phase>,
    objective: Option<watch::Sender<(u64, String)>>,
    result: Option<Reply>,
    ready: Option<Clock>,
    tap_ms: Option<u64>,
    dispatch_ms: Option<u128>,
    execution_owned: bool,
}
impl Ticket {
    fn new(owner: Owner, instruction: String) -> Self {
        Self {
            alert: String::new(),
            session: Uuid::new_v4(),
            created: Clock::now(),
            link: None,

            accent: String::new(),
            owner,
            id: Uuid::new_v4().to_string(),
            nonce: Uuid::new_v4().to_string(),
            expires: epoch() + 120,
            until: Clock::now() + APPROVE,
            phase: Phase::Awaiting,
            objective: Some(watch::channel((0, instruction)).0),
            changes: watch::channel(Phase::Awaiting).0,
            result: None,
            ready: None,
            tap_ms: None,
            dispatch_ms: None,
            execution_owned: false,
        }
    }
    fn payload(&self, key: &str, url: &str, agent: &str) -> String {
        let proof = sign(
            key,
            &format!("alert-v2/{}/{}/{agent}/{url}", self.nonce, self.expires),
        );
        json!({
            "aps":{"alert":{
                "title":format!("{agent} wants to use your iPhone"),
                "body":format!("Tap to hand over control to {agent}.")
            },"sound":"default","mutable-content":1},
            "accent":self.accent,
            "nonce":self.nonce,"expires":self.expires,"agent":agent,"callback":url,"proof":proof
        })
        .to_string()
    }
    fn change(&mut self, p: Phase) {
        if !p.active() {
            self.link = None; // release the last frame even while a report remains available
        }
        if matches!(p, Phase::Failed | Phase::Expired) && self.result.is_none() {
            let (stage, reason) = match self.phase {
                Phase::Awaiting if p == Phase::Expired => ("approval", "approval_expired"),
                Phase::Awaiting => ("approval", "alert_delivery_failed"),
                Phase::Starting if Clock::now() >= self.until => ("runner", "startup_timeout"),
                Phase::Starting => ("runner", "startup_failed"),
                _ => ("execution", "execution_timeout"),
            };
            let data = json!({"phase":stage,"status":p.label(),"code":format!("{stage}.{reason}"),"reason":reason.replace('_'," "),
                "elapsed_ms":self.created.elapsed().as_millis(),"retryable":false,"session_id":self.session.to_string(),
                "release":if self.phase==Phase::Awaiting{"not_started"}else{"unconfirmed"},
                "gestures_submitted":0,"gestures_acknowledged":0,"uncertain_input":false});
            worker::record(self.session, "failure", data.clone());
            self.result = Some(Reply::success(vec![Block::text(data.to_string())]));
        } else {
            worker::record(
                self.session,
                p.label(),
                json!({"elapsed_ms":self.created.elapsed().as_millis(),"tap_to_runner_ready_ms":self.tap_ms}),
            );
        }
        if !p.active() {
            self.objective = None;
        }
        self.phase = p;
        self.changes.send_replace(p);
    }
    fn expire(&mut self) {
        if self.phase.active()
            && !self.execution_owned
            && (Clock::now() >= self.until
                || self.phase == Phase::Awaiting && epoch() >= self.expires)
        {
            self.change(if self.phase == Phase::Awaiting {
                Phase::Expired
            } else {
                Phase::Failed
            })
        }
    }
    fn event(&mut self, key: &str, e: Event) -> Option<String> {
        use subtle::ConstantTimeEq;
        self.expire();
        let mut msg = format!(
            "event-v2/{}/{}/{}/{}",
            self.nonce, self.expires, e.event, e.elapsed_ms
        );
        if let Some([approved, bootstrap, opening, connected]) = e.startup_ms {
            if e.event != "ready"
                || !(approved <= bootstrap
                    && bootstrap <= opening
                    && opening <= connected
                    && connected <= e.elapsed_ms)
            {
                return None;
            }
            msg.push_str(&format!("/{approved}/{bootstrap}/{opening}/{connected}"));
        }
        if self.nonce != e.nonce
            || !bool::from(sign(key, &msg).as_bytes().ct_eq(e.proof.as_bytes()))
        {
            return None;
        }
        match (self.phase, e.event.as_str()) {
            (Phase::Awaiting, "approve") => {
                self.until = Clock::now() + START;
                self.change(Phase::Starting)
            }
            (Phase::Starting, "ready") => {
                let now = Clock::now();
                if let Some([approved, bootstrap, opening, connected]) = e.startup_ms {
                    worker::record(
                        self.session,
                        "startup_timing",
                        json!({
                            "tap_to_approval_ack_ms": approved,
                            "approval_ack_to_bootstrap_ms": bootstrap - approved,
                            "bootstrap_to_ws_open_ms": opening - bootstrap,
                            "ws_open_to_connected_ms": connected - opening,
                            "connected_to_ready_send_ms": e.elapsed_ms - connected,
                            "approval_to_ready_received_ms": now.duration_since(self.until - START).as_millis()
                        }),
                    );
                }
                self.ready = Some(now);
                self.tap_ms = Some(e.elapsed_ms);
                self.until = now + RUN;
                self.change(Phase::Ready)
            }
            (Phase::Awaiting | Phase::Starting | Phase::Ready, "stop") => {
                self.change(Phase::Cancelled)
            }
            (Phase::Starting, "failed") => self.change(Phase::Failed),
            _ => return None,
        }
        Some(sign(key, &format!("ack-v2/{msg}")))
    }
    pub(super) fn updates(&self) -> Option<watch::Receiver<(u64, String)>> {
        self.objective.as_ref().map(watch::Sender::subscribe)
    }

    // Serialize handback against the last possible correction.
    pub(super) fn finish_objective(&mut self, revision: u64) -> bool {
        self.objective
            .take()
            .is_some_and(|tx| tx.borrow().0 == revision)
    }

    fn steer(&mut self, instruction: String) -> Reply {
        self.expire();
        if instruction.trim().is_empty() || instruction.encode_utf16().count() > 8192 {
            return fail("Provide the complete revised objective within 8192 UTF-16 units.");
        }
        let Some(tx) = self.objective.as_ref().filter(|_| self.phase.active()) else {
            return fail("Too late to steer. Check the original result. Do not retry.");
        };
        let revision = tx.borrow().0 + 1;
        tx.send_replace((revision, instruction));
        worker::record(
            self.session,
            "steer_received",
            json!({"revision":revision,"phase":self.phase.label()}),
        );
        Reply::success(vec![Block::text(json!({"status":"queued","revision":revision,"next":"Keep waiting on the same request. Verify the final result."}).to_string())])
    }
    fn status(&self) -> Reply {
        let mut meta = json!({
            "session_id":self.session.to_string(),"request_id":self.id,"status":self.phase.label(),"approval_expires_at":self.expires,
            "tap_to_runner_ready_ms":self.tap_ms,"runner_ready_to_execution_ms":self.dispatch_ms
        });
        if self.phase == Phase::Ready {
            meta["executing"] = json!(true)
        }
        if self.phase == Phase::Awaiting {
            meta["next"] = json!(
                "Tell the owner to tap the notification or open iPhone Control to approve. Immediately call iphone_wait_for_control with this request_id."
            )
        }
        if matches!(self.phase, Phase::Cancelled | Phase::Failed) {
            meta["warning"] = json!("Check the phone. Never replay uncertain input.")
        }
        if let Some(r) = &self.result {
            let mut r = r.clone();
            if let Some(first) = r.content.first_mut()
                && let Some(text) = first.as_text()
            {
                if let Ok(mut report) = serde_json::from_str::<Value>(&text.text) {
                    report["control"] = meta;
                    *first = Block::text(report.to_string());
                } else {
                    meta["detail"] = json!(text.text);
                    *first = Block::text(meta.to_string());
                }
            }
            return r;
        }
        Reply::success(vec![Block::text(meta.to_string())])
    }
}
pub(super) type Shared = Arc<SyncMutex<Ticket>>;
#[derive(Clone, Default)]
pub(super) struct Gate {
    directory: Option<std::path::PathBuf>,
    current: Arc<SyncMutex<Option<Shared>>>,
    key: String,
    url: String,
    client: reqwest::Client,
    sender: Option<Arc<Mutex<crate::apns::Apns>>>,
}
impl Gate {
    pub(super) fn new(alerts: Option<crate::apns::Apns>, client: reqwest::Client) -> Result<Self> {
        ensure!(
            alerts.is_some() || crate::lab_alerts(),
            "Missing APNs configuration"
        );
        let key = crate::secret("KEY_FILE")?;
        ensure!(
            key.len() == 64 && key.bytes().all(|b| b.is_ascii_hexdigit()),
            "Invalid runner key"
        );
        let mut url = reqwest::Url::parse(&std::env::var("MCP_URL")?)?;
        ensure!(
            url.scheme() == "https"
                && url.path() == "/mcp"
                && url.username().is_empty()
                && url.password().is_none()
                && url.query().is_none()
                && url.fragment().is_none(),
            "Expected HTTPS MCP URL"
        );
        url.set_path("/control-event");
        Ok(Self {
            directory: if crate::lab_alerts() {
                None
            } else {
                Some(
                    std::path::PathBuf::from(std::env::var("KEY_FILE")?)
                        .parent()
                        .context("Credential directory")?
                        .to_owned(),
                )
            },
            key,
            url: url.to_string(),
            client,
            sender: alerts.map(|w| Arc::new(Mutex::new(w))),
            ..Self::default()
        })
    }
    pub(super) fn callbacks(&self) -> Router {
        let gate = self.clone();
        let router = Router::new()
            .route(
                "/control-event",
                post(move |Json(input): Json<Callback>| async move {
                    let e = match input {
                        Callback::Setup(s) => {
                            return gate.setup(s).map_err(|_| StatusCode::FORBIDDEN);
                        }
                        Callback::Event(e) => e,
                    };
                    let ticket = gate
                        .current
                        .lock()
                        .unwrap()
                        .clone()
                        .ok_or(StatusCode::FORBIDDEN)?;
                    let approved = e.event == "approve";
                    let mut t = ticket.lock().unwrap();
                    if e.event == "ready" && t.link.is_none() {
                        return Err(StatusCode::FORBIDDEN);
                    }
                    let proof = t.event(&gate.key, e).ok_or(StatusCode::FORBIDDEN)?;
                    let mut response = json!({"proof":proof});
                    // Display hints are private to the phone, never part of APNs.
                    if approved {
                        response["accent"] = json!(t.accent);
                        response["display_proof"] =
                            json!(sign(&gate.key, &format!("display-v2/{proof}/{}", t.accent)));
                    }
                    Ok::<_, StatusCode>(Json(response))
                }),
            )
            .layer(DefaultBodyLimit::max(1024));
        let gate = self.clone();
        router.route(
            "/control-ws",
            axum::routing::get(move |headers, ws| async move { gate.connect(headers, ws) }),
        )
    }

    fn connect(
        &self,
        headers: axum::http::HeaderMap,
        ws: axum::extract::WebSocketUpgrade,
    ) -> std::result::Result<axum::response::Response, StatusCode> {
        use subtle::ConstantTimeEq;
        let deny = StatusCode::FORBIDDEN;
        let ticket = self.current.lock().unwrap().clone().ok_or(deny)?;
        let (link, peer) = crate::outbound::pair();
        let mut changes = {
            let mut t = ticket.lock().unwrap();
            t.expire();
            let expected = format!(
                "Bearer {}",
                sign(&self.key, &format!("runner-v2/{}", t.nonce))
            );
            let supplied = headers.get("authorization").ok_or(deny)?.as_bytes();
            if t.phase != Phase::Starting
                || t.link.is_some()
                || !bool::from(expected.as_bytes().ct_eq(supplied))
            {
                return Err(deny);
            }
            worker::record(
                t.session,
                "runner_ws_authenticated",
                json!({
                    "approval_to_ws_auth_ms": Clock::now().duration_since(t.until - START).as_millis()
                }),
            );
            t.link = Some(link);
            t.changes.subscribe()
        };
        Ok(ws
            .max_message_size(32 * 1024 * 1024)
            .on_upgrade(move |socket| async move {
                tokio::select! {
                    biased;
                    _ = changes.wait_for(|p| !p.active()) => (),
                    result = peer.serve(socket) => {
                        let mut t = ticket.lock().unwrap();
                        if result.is_err() && t.phase == Phase::Starting {
                            t.change(Phase::Failed)
                        }
                    }
                }
            }))
    }
    fn authorized(&self, owner: Owner, id: &str) -> Option<Shared> {
        let current = self.current.lock().unwrap().clone()?;
        let t = current.lock().unwrap();
        if t.owner != owner || t.id != id {
            return None;
        }
        drop(t);
        Some(current)
    }
    pub(super) fn steer(&self, ctx: CallerContext, p: Steer) -> Reply {
        let Some(ticket) = caller(&ctx).and_then(|owner| self.authorized(owner, &p.request_id))
        else {
            return fail("Unknown request or caller. Stop. Do not retry.");
        };
        ticket.lock().unwrap().steer(p.instruction)
    }
    pub(super) async fn observe(&self, ctx: CallerContext, id: String, cancel: bool) -> Reply {
        let Some(ticket) = caller(&ctx).and_then(|owner| self.authorized(owner, &id)) else {
            return fail("Unknown request or caller. Stop. Do not retry.");
        };
        observe(ticket, cancel).await
    }
}
async fn observe(ticket: Shared, cancel: bool) -> Reply {
    let deadline = Clock::now() + POLL;
    loop {
        let (mut changes, until) = {
            let mut t = ticket.lock().unwrap();
            t.expire();
            if cancel && t.phase.active() {
                t.change(Phase::Cancelled);
            }
            if !t.phase.active() || Clock::now() >= deadline {
                return t.status();
            }
            // Execution owns its budget including pauses. Before dispatch also
            // wake at phase expiry, without moving this call's deadline.
            let until = if t.execution_owned {
                deadline
            } else {
                deadline.min(t.until)
            };
            (t.changes.subscribe(), until)
        };
        let _ = tokio::time::timeout_at(until, changes.changed()).await;
    }
}

// One execution owner per ticket. Long polls never own this future.
async fn dispatch(ticket: &Shared) -> Option<Clock> {
    loop {
        let (mut changed, until) = {
            let mut t = ticket.lock().unwrap();
            t.expire();
            match t.phase {
                Phase::Ready => {
                    if t.dispatch_ms.is_some() {
                        return None;
                    }
                    let ms = t.ready?.elapsed().as_millis();
                    t.dispatch_ms = Some(ms);
                    tracing::info!(
                        tap_to_runner_ready_ms = t.tap_ms,
                        runner_ready_to_execution_ms = ms,
                        "approved execution"
                    );
                    return Some(t.until);
                }
                Phase::Awaiting | Phase::Starting => (t.changes.subscribe(), t.until),
                _ => return None,
            }
        };
        let _ = tokio::time::timeout_at(until, changed.changed()).await;
    }
}

impl Skydive {
    pub(super) async fn request(&self, ctx: CallerContext, mut goal: Goal) -> Reply {
        let Some(owner) = caller(&ctx) else {
            return fail("Authenticated caller required");
        };
        let Ok(lock) = self.exclusive.clone().try_lock_owned() else {
            return fail("Phone busy. No new request.");
        };
        // The owned mutex stays with the ticket through approval and release.
        let sender = self.gate.sender.clone();
        if self
            .gate
            .directory
            .as_ref()
            .is_some_and(|d| !d.join("paired").is_file())
            || self.gate.url.is_empty()
        {
            return fail("Pair iPhone Control first. No control.");
        };
        let agent = name(goal.agent_name.as_deref());
        goal.agent_name = Some(agent.clone());
        goal.agent_color = accent(goal.agent_color.as_deref()).map(str::to_owned);
        let mut t = Ticket::new(owner, std::mem::take(&mut goal.instruction));
        t.accent = goal.agent_color.clone().unwrap_or_default();
        let gate = self.gate.clone();
        let key = sign(&gate.key, &format!("runner-v2/{}", t.nonce));
        let payload = t.payload(&gate.key, &gate.url, &agent);
        t.alert = payload.clone();
        let expiry = t.expires;
        worker::record(t.session, "requested", json!({}));
        let reply = t.status();
        let ticket = Arc::new(SyncMutex::new(t));
        *gate.current.lock().unwrap() = Some(ticket.clone());
        let pool = self.pool.clone();
        // Do not tie the lifecycle to an HTTP connection, including the initial send.
        let pending = ticket.clone();
        tokio::spawn(async move {
            if pending.lock().unwrap().phase != Phase::Awaiting {
                return;
            }
            if let Some(sender) = sender {
                let sent = sender
                    .lock()
                    .await
                    .send(&gate.client, payload, expiry)
                    .await;
                if !sent {
                    tracing::warn!("Push unavailable, awaiting in-app approval");
                }
            } else if crate::lab_alerts()
                && tokio::fs::write(std::env::var("LAB_ALERT_FILE").unwrap(), payload)
                    .await
                    .is_err()
            {
                let mut t = pending.lock().unwrap();
                if t.phase == Phase::Awaiting {
                    t.change(Phase::Failed)
                }
            }
        });
        tokio::spawn(async move {
            if let Some(until) = dispatch(&ticket).await {
                // The execution owner enforces the same deadline with select!
                // and preserves precise counters during bounded release.
                let link = {
                    let mut t = ticket.lock().unwrap();
                    t.execution_owned = true;
                    t.link.clone()
                };
                let Some(link) = link else {
                    ticket.lock().unwrap().change(Phase::Failed);
                    return;
                };
                let mut phone = Runner {
                    link: link.clone(),
                    key,
                    progress: None,
                };
                let mut changes = ticket.lock().unwrap().changes.subscribe();
                let mut stats = Stats::default();
                stats.session = ticket.lock().unwrap().session;
                stats.log("execution_started");
                let budget = Budget {
                    deadline: watch::channel((until, false)).0,
                };
                let result = tokio::select! {biased;
                    _=changes.wait_for(|p|*p!=Phase::Ready)=>None,
                    help=budget.expired()=>{
                        if help {
                            stats.at("assistance","user_input_timeout");
                            stats.log("assistance_timeout");
                        }else{stats.reason="execution_timeout";}
                        Some(stats.failure())
                    },
                    _=link.closed()=>{
                        if stats.transport.is_null(){stats.at("transport","disconnected");}
                        Some(stats.failure())
                    },
                    r=execute(&mut phone,goal,pool,&mut stats,&budget,&ticket)=>Some(r)
                };
                // Freeze the original failure before Stop can add delay or change the socket state.
                if stats.transport.is_null()
                    && result.as_ref().is_some_and(|r| r.is_error == Some(true))
                {
                    stats.transport = link.diagnostics();
                }
                if result.is_none() && stats.stage == "assistance" {
                    stats.log("assistance_cancelled");
                }
                if result.as_ref().is_some_and(|r| r.is_error == Some(true))
                    && !stats.released
                    && stats.stage != "transport"
                    && stats.cleanup_error.is_none()
                {
                    stats.released = matches!(
                        tokio::time::timeout(Duration::from_secs(2), phone.stop_runner()).await,
                        Ok(Ok(()))
                    );
                }
                {
                    let mut t = ticket.lock().unwrap();
                    if t.phase == Phase::Ready {
                        let ok = result.as_ref().is_some_and(|r| r.is_error != Some(true));
                        t.result = if ok {
                            stats.log("released");
                            result
                        } else {
                            if !stats.released {
                                stats.cleanup_error = Some("shutdown_unconfirmed");
                            }
                            let failure = stats.failure();
                            worker::record(stats.session, "failure", stats.diagnostics());
                            Some(failure)
                        };
                        t.change(if ok { stats.terminal } else { Phase::Failed });
                    }
                }
            }
            drop(lock);
            let previous = Arc::downgrade(&ticket);
            drop(ticket);
            tokio::time::sleep(Duration::from_secs(90)).await;
            let mut current = gate.current.lock().unwrap();
            if current
                .as_ref()
                .is_some_and(|c| previous.ptr_eq(&Arc::downgrade(c)))
            {
                *current = None
            }
        });
        reply
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::time::advance;
    const KEY: &str = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef";
    #[tokio::test(start_paused = true)]
    async fn repeated_handoffs_preserve_remaining_execution_time() {
        let budget = Budget {
            deadline: watch::channel((Clock::now() + RUN, false)).0,
        };
        let timer = budget.expired();
        tokio::pin!(timer);
        for elapsed in [20, 40] {
            advance(Duration::from_secs(elapsed)).await;
            let remaining = budget.pause();
            assert!(
                tokio::time::timeout(Duration::from_secs(29), &mut timer)
                    .await
                    .is_err()
            );
            budget.resume(remaining);
        }
        let resumed = Clock::now();
        assert!(!timer.await);
        assert_eq!(resumed.elapsed(), Duration::from_secs(120));
    }
    #[tokio::test(start_paused = true)]
    async fn handoff_has_no_extension() {
        let budget = Budget {
            deadline: watch::channel((Clock::now() + RUN, false)).0,
        };
        let start = Clock::now();
        budget.pause();
        assert!(budget.expired().await);
        assert_eq!(start.elapsed(), Duration::from_secs(30));
    }
    fn ticket() -> Shared {
        Arc::new(SyncMutex::new(Ticket::new([1; 32], "initial".into())))
    }
    fn event(t: &Ticket, kind: &str) -> Event {
        let msg = format!("event-v2/{}/{}/{kind}/314", t.nonce, t.expires);
        Event {
            nonce: t.nonce.clone(),
            event: kind.into(),
            elapsed_ms: 314,
            startup_ms: None,
            proof: sign(KEY, &msg),
        }
    }
    #[tokio::test(start_paused = true)]
    async fn signed_startup_near_deadline_is_independent_of_first_command() {
        let t = ticket();
        assert!(send(&t, "approve"));
        tokio::time::advance(Duration::from_millis(14222)).await;
        {
            let mut t = t.lock().unwrap();
            let mut e = event(&t, "ready");
            e.startup_ms = Some([1, 2, 3, 4]);
            assert!(t.event(KEY, e).is_none());
            for (marks, valid) in [
                ([500, 501, 14200, 14000], false),
                ([500, 501, 14000, 14714], true),
            ] {
                let mut e = event(&t, "ready");
                e.elapsed_ms = 14715;
                e.startup_ms = Some(marks);
                let [a, b, c, d] = marks;
                let msg = format!(
                    "event-v2/{}/{}/ready/14715/{a}/{b}/{c}/{d}",
                    t.nonce, t.expires
                );
                e.proof = sign(KEY, &msg);
                assert_eq!(
                    t.event(KEY, e),
                    valid.then(|| sign(KEY, &format!("ack-v2/{msg}")))
                );
            }
        }
        tokio::time::advance(Duration::from_secs(2)).await;
        let mut t = t.lock().unwrap();
        t.expire();
        assert_eq!(t.phase, Phase::Ready);
    }
    fn send(t: &Shared, kind: &str) -> bool {
        let mut t = t.lock().unwrap();
        let e = event(&t, kind);
        t.event(KEY, e).is_some()
    }
    fn status(r: Reply) -> String {
        let data: Value = serde_json::from_str(&r.content[0].as_text().unwrap().text).unwrap();
        data["status"].as_str().unwrap().to_owned()
    }
    #[tokio::test(start_paused = true)]
    async fn delayed_tap_preserves_poll_deadline_and_dispatches_once() {
        let t = ticket();
        let worker = tokio::spawn({
            let t = t.clone();
            async move { dispatch(&t).await }
        });
        for _ in 0..5 {
            assert_eq!(status(observe(t.clone(), false).await), "awaiting_owner");
        }
        let wait = tokio::spawn(observe(t.clone(), false));
        tokio::task::yield_now().await;
        advance(Duration::from_secs(18)).await;
        assert!(!worker.is_finished());
        let now = Clock::now();
        assert!(send(&t, "approve"));
        assert_eq!(status(wait.await.unwrap()), "starting");
        assert_eq!(now.elapsed(), Duration::from_secs(2));
        assert!(!send(&t, "approve"));
        advance(Duration::from_secs(12)).await;
        let now = Clock::now();
        assert!(send(&t, "ready"));
        assert_eq!(worker.await.unwrap(), Some(now + RUN));
        assert_eq!(now.elapsed(), Duration::ZERO);
        assert!(!send(&t, "ready"));
        assert_eq!(dispatch(&t).await, None);
        assert_eq!(t.lock().unwrap().dispatch_ms, Some(0));
        assert!(send(&t, "stop"));
        assert_eq!(status(observe(t, false).await), "cancelled");
    }
    #[tokio::test(start_paused = true)]
    async fn between_waits_no_poll_needed_or_replay() {
        let t = ticket();
        assert_eq!(status(observe(t.clone(), false).await), "awaiting_owner");
        let now = Clock::now();
        let worker = tokio::spawn({
            let t = t.clone();
            async move { dispatch(&t).await }
        });
        assert!(send(&t, "approve") && send(&t, "ready"));
        assert_eq!(worker.await.unwrap(), Some(now + RUN));
        assert_eq!(now.elapsed(), Duration::ZERO);
        assert_eq!(dispatch(&t).await, None);
        advance(RUN).await;
        assert_eq!(status(observe(t, false).await), "failed");
    }
    #[tokio::test(start_paused = true)]
    async fn expiry_cancel_and_start_timeout_never_dispatch() {
        for terminal in ["expired", "cancelled", "failed"] {
            let t = ticket();
            let now = Clock::now();
            match terminal {
                "cancelled" => {
                    observe(t.clone(), true).await;
                }
                "failed" => assert!(send(&t, "approve")),
                _ => {}
            }
            assert_eq!(dispatch(&t).await, None);
            assert_eq!(
                now.elapsed(),
                match terminal {
                    "expired" => APPROVE,
                    "failed" => START,
                    _ => Duration::ZERO,
                }
            );
            assert!(!send(&t, "approve") && !send(&t, "ready"));
            assert_eq!(status(observe(t, false).await), terminal);
        }
    }
    #[tokio::test(start_paused = true)]
    async fn steering_preserves_approval_and_poll_deadlines_and_closes_before_handback() {
        let shared = ticket();
        let mut updates = shared.lock().unwrap().updates().unwrap();
        let wait = tokio::spawn(observe(shared.clone(), false));
        let start = Clock::now();
        tokio::task::yield_now().await;
        tokio::time::advance(Duration::from_secs(3)).await;
        {
            let mut t = shared.lock().unwrap();
            let deadline = t.until;
            assert_eq!(status(t.steer("replacement".into())), "queued");
            assert_eq!(deadline, t.until);
            assert_eq!(t.phase, Phase::Awaiting);
            assert!(t.steer(" ".into()).is_error.unwrap());
            assert!(t.steer("🎯".repeat(4097)).is_error.unwrap());
        }
        assert_eq!(updates.borrow_and_update().1, "replacement");
        assert_eq!(status(wait.await.unwrap()), "awaiting_owner");
        assert_eq!(start.elapsed(), POLL);
        assert!(send(&shared, "approve") && send(&shared, "ready"));
        let mut t = shared.lock().unwrap();
        let until = t.until;
        assert_eq!(status(t.steer("third".into())), "queued");
        assert_eq!(status(t.steer("fourth".into())), "queued");
        assert_eq!(until, t.until);
        assert_eq!(*updates.borrow_and_update(), (3, "fourth".into()));
        assert!(!t.finish_objective(2));
        assert!(t.steer("late".into()).is_error.unwrap());
    }
    #[tokio::test(start_paused = true)]
    async fn cancellation_or_expiration_disallows_steering() {
        let t = ticket();
        observe(t.clone(), true).await;
        assert!(t.lock().unwrap().steer("late".into()).is_error.unwrap());
        let t = ticket();
        tokio::time::advance(APPROVE).await;
        assert!(t.lock().unwrap().steer("late".into()).is_error.unwrap());
    }

    #[test]
    fn only_matching_tap_and_caller_can_participate() {
        let gate = Gate::default();
        let t = ticket();
        *gate.current.lock().unwrap() = Some(t.clone());
        let id = t.lock().unwrap().id.clone();
        assert!(gate.authorized([2; 32], &id).is_none());
        assert!(gate.authorized([1; 32], "not-this-request").is_none());
        assert!(gate.authorized([1; 32], &id).is_some());
        assert!(!send(&t, "ready"));
        let mut forged = event(&t.lock().unwrap(), "approve");
        forged.proof.clear();
        assert!(t.lock().unwrap().event(KEY, forged).is_none());
        let old = event(&t.lock().unwrap(), "approve");
        assert!(ticket().lock().unwrap().event(KEY, old).is_none());
        assert!(Gate::default().authorized([1; 32], &id).is_none());
        let mut t = t.lock().unwrap();
        t.accent = "#007AFF".into();
        let body = t.payload(
            KEY,
            "https://example.invalid/control-event",
            &name(Some("Co\ndex\u{202e}")),
        );
        assert!(!body.contains(&id));
        let v: Value = serde_json::from_str(&body).unwrap();
        assert_eq!(v["aps"]["alert"]["title"], "Codex wants to use your iPhone");
        assert_eq!(v["aps"]["mutable-content"], 1);
        assert_eq!(v["accent"], "#007AFF");
        assert_eq!(v.as_object().unwrap().len(), 7);
        assert_eq!(v["aps"].as_object().unwrap().len(), 3);
    }

    #[tokio::test]
    async fn competing_dispatch_and_waiters_share_a_single_execution() {
        let t = ticket();
        let first = tokio::spawn({
            let t = t.clone();
            async move { dispatch(&t).await }
        });
        let second = tokio::spawn({
            let t = t.clone();
            async move { dispatch(&t).await }
        });
        assert!(send(&t, "approve"));
        let wait = tokio::spawn(observe(t.clone(), false));
        tokio::task::yield_now().await;
        let before = Instant::now();
        assert!(send(&t, "ready"));
        let (one, two) = tokio::time::timeout(Duration::from_secs(1), async {
            tokio::join!(first, second)
        })
        .await
        .unwrap();
        assert_ne!(one.unwrap().is_some(), two.unwrap().is_some());
        let dispatch_us = before.elapsed().as_micros();
        println!(
            "Synthetic signed ready event through competing dispatch completion: {dispatch_us} us"
        );
        assert!(!wait.is_finished());
        assert_eq!(status(observe(t.clone(), true).await), "cancelled");
        assert_eq!(status(wait.await.unwrap()), "cancelled");
        assert_eq!(dispatch(&t).await, None);
    }

    #[tokio::test(start_paused = true)]
    async fn one_wait_spans_approval_startup_and_completion() {
        for phase in [Phase::Completed, Phase::Failed] {
            let t = ticket();
            let start = Clock::now();
            let wait = tokio::spawn(observe(t.clone(), false));
            tokio::task::yield_now().await;
            for event in ["approve", "ready"] {
                advance(Duration::from_secs(4)).await;
                assert!(send(&t, event));
                tokio::task::yield_now().await;
                assert!(!wait.is_finished());
            }
            advance(Duration::from_secs(3)).await;
            t.lock().unwrap().change(phase);
            assert_eq!(status(wait.await.unwrap()), phase.label());
            assert_eq!(start.elapsed(), Duration::from_secs(11));
        }
    }
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Callback {
    Event(Event),
    Setup(Setup),
}
#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Setup {
    Pair {
        invite: String,
    },
    Sync {
        time: u64,
        token: String,
        proof: String,
    },
}

fn redeem(root: &std::path::Path, invite: &str) -> Result<()> {
    use subtle::ConstantTimeEq;
    let path = root.join("invite.json");
    let record: Value = serde_json::from_slice(&std::fs::read(&path)?)?;
    let digest = hex::encode(Sha256::digest(invite.as_bytes()));
    ensure!(
        invite.len() == 64
            && epoch() < record["expires"].as_u64().unwrap_or_default()
            && bool::from(
                digest
                    .as_bytes()
                    .ct_eq(record["digest"].as_str().unwrap_or_default().as_bytes())
            ),
        "Invalid invitation"
    );
    // Exclusive creation is the single-use boundary even for simultaneous scans.
    std::fs::File::create_new(root.join("paired"))?;
    let _ = std::fs::remove_file(path);
    Ok(())
}
fn save_token(root: &std::path::Path, time: u64, token: &str) -> Result<()> {
    use std::io::Write;
    use std::os::unix::fs::OpenOptionsExt;
    ensure!(crate::apns::valid_token(token), "Invalid device token");
    let dest = root.join("push.json");
    if let Ok(bytes) = std::fs::read(&dest) {
        let old: Value = serde_json::from_slice(&bytes)?;
        if old["token"] == token && old["time"].as_u64().unwrap_or(0) >= time {
            return Ok(());
        }
        ensure!(
            old["time"].as_u64().unwrap_or(0) < time,
            "Outdated registration"
        );
    }
    let temp = root.join(Uuid::new_v4().to_string());
    let mut file = std::fs::OpenOptions::new()
        .create_new(true)
        .write(true)
        .mode(0o600)
        .open(&temp)?;
    file.write_all(json!({"time":time,"token":token}).to_string().as_bytes())?;
    std::fs::rename(temp, dest)?;
    Ok(())
}
impl Gate {
    fn setup(&self, setup: Setup) -> Result<Json<Value>> {
        use subtle::ConstantTimeEq;
        let root = self.directory.as_ref().context("Pairing disabled")?;
        match setup {
            Setup::Pair { invite } => {
                redeem(root, &invite)?;
                Ok(Json(json!({"key":self.key,"push":self.sender.is_some()})))
            }
            Setup::Sync { time, token, proof } => {
                let msg = format!("sync-v1/{time}/{token}");
                ensure!(
                    root.join("paired").is_file()
                        && epoch().abs_diff(time) < 120
                        && bool::from(sign(&self.key, &msg).as_bytes().ct_eq(proof.as_bytes())),
                    "Invalid registration"
                );
                let current = self.current.lock().unwrap();
                if !token.is_empty() {
                    save_token(root, time, &token)?;
                }
                let mut result = json!({"push":self.sender.is_some()});
                if let Some(ticket) = current.as_ref() {
                    let mut t = ticket.lock().unwrap();
                    t.expire();
                    if t.phase == Phase::Awaiting {
                        result["pending"] = serde_json::from_str(&t.alert)?;
                    }
                }
                Ok(Json(result))
            }
        }
    }
}

#[cfg(test)]
#[test]
fn enrollment_is_single_use_and_token_updates_are_authenticated() {
    let dir = std::env::temp_dir().join(Uuid::new_v4().to_string());
    std::fs::create_dir(&dir).unwrap();
    let gate = Gate {
        directory: Some(dir.clone()),
        key: "ab".repeat(32),
        ..Gate::default()
    };
    let secret = "ef".repeat(32);
    let issue = |expires: u64| {
        std::fs::write(
            dir.join("invite.json"),
            json!({"digest":hex::encode(Sha256::digest(secret.as_bytes())),"expires":expires})
                .to_string(),
        )
        .unwrap()
    };
    issue(epoch());
    assert!(redeem(&dir, &secret).is_err());
    issue(epoch() + 60);
    assert!(redeem(&dir, &"00".repeat(32)).is_err());
    assert!(
        gate.setup(Setup::Pair {
            invite: secret.clone()
        })
        .is_ok()
    );
    issue(epoch() + 60);
    assert!(redeem(&dir, &secret).is_err());
    let sync = |time: u64, token: String, key: &str| {
        gate.setup(Setup::Sync {
            time,
            proof: sign(key, &format!("sync-v1/{time}/{token}")),
            token,
        })
    };
    let now = epoch();
    assert!(sync(now, secret.clone(), "bad").is_err());
    assert!(sync(now - 130, secret.clone(), &gate.key).is_err());
    assert!(sync(now - 1, secret.clone(), &gate.key).is_ok());
    assert!(sync(now, "aa".repeat(32), &gate.key).is_ok());
    assert!(sync(now - 1, secret, &gate.key).is_err());
    std::fs::remove_dir_all(dir).unwrap();
}
