const EXECUTION_SECONDS: u64 = 180;

mod apns;
mod auth;

mod outbound;
mod runner;
mod tools;
use anyhow::{Context, Result, ensure};
use axum::{Router, routing::get};
use rmcp::transport::streamable_http_server::{
    StreamableHttpServerConfig, StreamableHttpService, session::local::LocalSessionManager,
};
use std::{env::var, os::unix::fs::PermissionsExt, sync::Arc, time::Duration};

fn secret(name: &str) -> Result<String> {
    let p = var(name).with_context(|| format!("Missing {name}"))?;
    ensure!(
        std::fs::metadata(&p)?.permissions().mode() & 0o077 == 0,
        "Require owner-only credential permissions"
    );
    Ok(std::fs::read_to_string(p)?.trim().into())
}
fn setting(name: &str, default: &str) -> String {
    var(name).unwrap_or_else(|_| default.into())
}
fn number(name: &str, default: u64, max: u64) -> Result<u64> {
    let n = setting(name, &default.to_string()).parse()?;
    ensure!((1..=max).contains(&n), "Invalid {name}");
    Ok(n)
}
async fn shutdown() {
    let mut term =
        tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate()).unwrap();
    tokio::select! {_=tokio::signal::ctrl_c()=>{},_=term.recv()=>{}}
}
#[tokio::main]
async fn main() -> Result<()> {
    let port = number("PORT", 8765, 65535)?;
    let client = reqwest::Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .timeout(Duration::from_secs(8))
        .build()?;
    if std::env::args().nth(1).as_deref() == Some("health") {
        client
            .get(format!("http://127.0.0.1:{port}/health"))
            .send()
            .await?
            .error_for_status()?;
        return Ok(());
    }
    // Third-party protocol logs may include client metadata or requests.
    use tracing_subscriber::prelude::*;
    tracing_subscriber::registry()
        .with(
            tracing_subscriber::fmt::layer()
                .with_target(false)
                .with_ansi(false)
                .with_writer(std::io::stderr)
                .with_filter(
                    tracing_subscriber::filter::Targets::new()
                        .with_target("iphone_control", tracing::Level::INFO),
                ),
        )
        .init();
    let tunnel = setting("OUTBOUND_TUNNEL", "");
    let behind_tunnel = matches!(tunnel.as_str(), "1" | "docker");
    if behind_tunnel {
        // Compose publishes only on host loopback. Native origins must
        // still bind loopback directly.
        let bind = setting("BIND", "127.0.0.1");
        let container = behind_tunnel
            && tunnel == "docker"
            && bind == "0.0.0.0"
            && std::path::Path::new("/.dockerenv").exists();
        ensure!(
            setting("AUTH_MODE", "local") == "auth0" && (bind == "127.0.0.1" || container),
            "Attended tunnel requires OAuth and a private origin"
        );
    }
    let hosts = if setting("AUTH_MODE", "local") == "auth0" && !behind_tunnel {
        vec![
            reqwest::Url::parse(&var("MCP_URL")?)?
                .host_str()
                .context("No host")?
                .to_owned(),
        ]
    } else {
        vec!["127.0.0.1".into(), "localhost".into()]
    };
    let config = StreamableHttpServerConfig::default()
        .with_legacy_session_mode(false)
        .with_json_response(true)
        .with_allowed_hosts(hosts)
        .with_allowed_origins(["https://chatgpt.com:443", "https://chat.openai.com:443"])
        .with_max_request_body_bytes(65536);
    let alerts = if !lab_alerts() {
        Some(apns::Apns::new(
            var("APNS_TEAM_ID")?,
            var("APNS_KEY_ID")?,
            var("APNS_TOPIC")?,
            &var("APNS_ENV")?,
            &secret("APNS_KEY_FILE")?,
            std::path::Path::new(&var("KEY_FILE")?).with_file_name("push.json"),
        )?)
    } else {
        None
    };
    let sky =
        tools::skydive::Skydive::new(setting("SKYDIVE_PYTHON", "python3"), alerts, client.clone())?;
    let callbacks = sky.callbacks();
    let service = StreamableHttpService::new(
        move || Ok(sky.clone()),
        Arc::new(LocalSessionManager::default()),
        config,
    );
    let route = Router::new().route_service("/mcp", service);
    let app = auth::protect(route, client)?.merge(callbacks);
    let listener =
        tokio::net::TcpListener::bind((setting("BIND", "127.0.0.1").as_str(), port as u16)).await?;
    tracing::info!(port, "listening");
    if !behind_tunnel {
        let tls =
            axum_server::tls_rustls::RustlsConfig::from_pem_file(var("TLS_CERT")?, var("TLS_KEY")?)
                .await?;
        let server =
            axum_server::from_tcp_rustls(listener.into_std()?, tls)?.serve(app.into_make_service());
        tokio::select! {r=server=>r?,_=shutdown()=>{}}
        return Ok(());
    }
    let serve = axum::serve(listener, app.route("/health", get(|| async { "ok" })))
        .with_graceful_shutdown(shutdown());
    serve.await?;
    Ok(())
}

fn lab_alerts() -> bool {
    setting("AUTH_MODE", "local") == "local"
        && var("LAB_ALERT_FILE").is_ok()
        && var("MCP_URL").is_ok_and(|x| x.starts_with("https://127.0.0.1:"))
}
