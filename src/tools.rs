pub mod skydive;
use crate::runner::Runner;
use anyhow::{Context, Result, bail, ensure};
use base64::{Engine, engine::general_purpose::STANDARD};
use rmcp::{
    ServerHandler,
    handler::server::{router::tool::ToolRouter, wrapper::Parameters},
    model::{CallToolResult as Reply, ContentBlock as Block, ServerCapabilities, ServerConfig},
    tool, tool_handler, tool_router,
};
use schemars::JsonSchema;
use serde::Deserialize;
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    sync::Arc,
    time::{Duration, Instant},
};
use tokio::sync::Mutex;
use uuid::Uuid;

fn accent(value: Option<&str>) -> Option<&str> {
    let color = value?.trim();
    if color.len() == 7
        && color.starts_with('#')
        && color.as_bytes()[1..].iter().all(u8::is_ascii_hexdigit)
    {
        return Some(color);
    }
    // Resolve display names once. The runner always receives an RGB accent.
    Some(match color.to_ascii_lowercase().as_str() {
        "pink" => "#FF2D91",
        "hot pink" | "hotpink" => "#FF1493",
        "red" => "#FF3B30",
        "orange" => "#FF9500",
        "yellow" => "#FFCC00",
        "green" => "#34C759",
        "mint" => "#00C7BE",
        "teal" => "#008080",
        "cyan" | "aqua" => "#32ADE6",
        "blue" => "#007AFF",
        "navy" => "#000080",
        "indigo" => "#5856D6",
        "purple" | "violet" => "#AF52DE",
        "magenta" | "fuchsia" => "#FF00FF",
        "brown" => "#A2845E",
        "gray" | "grey" => "#8E8E93",
        "black" => "#000000",
        "white" => "#FFFFFF",
        _ => return None,
    })
}
#[test]
fn accent_validation() {
    for bad in [
        None,
        Some(""),
        Some("unknown"),
        Some("#12345x"),
        Some("#12345678"),
        Some("pink;red"),
    ] {
        assert_eq!(accent(bad), None);
    }
    assert_eq!(accent(Some("#AB12fc")), Some("#AB12fc"));
    assert_eq!(accent(Some(" PiNk ")), Some("#FF2D91"));
    assert_eq!(accent(Some("grey")), accent(Some("gray")));
    assert_eq!(accent(Some("red")), Some("#FF3B30"));
}
