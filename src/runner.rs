//! Independent XCTest runner. Either an approved outbound link or the original per-request TCP transport.
use crate::{device::*, timing};
use anyhow::{Context, Result, bail, ensure};
use serde_json::{Value, json};
use std::{
    io::Cursor,
    time::{Duration, Instant},
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpStream,
};

/// Short-lived, opt-in physical integration fixture. Not used by the normal backend.
#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Fixture {
    bundle_id: String,
    tap_bounds: [u32; 4],
}
pub struct Lab {
    fixture: Fixture,
    until: std::time::Instant,
    taps: u8,
}
impl Lab {
    pub fn new(config: &str) -> Result<Self> {
        let fixture: Fixture = serde_json::from_str(config)?;
        validate_bundle(&fixture.bundle_id)?;
        let [l, t, r, b] = fixture.tap_bounds;
        ensure!(l < r && t < b, "Invalid fixture bounds");
        Ok(Self {
            fixture,
            until: std::time::Instant::now() + std::time::Duration::from_secs(600),
            taps: 0,
        })
    }
    fn check(&self, state: &State) -> Result<()> {
        ensure!(
            std::time::Instant::now() < self.until && state.app == self.fixture.bundle_id,
            "Attended test requires fixture visible"
        );
        Ok(())
    }
    fn accept(&mut self, c: &Command) -> Result<()> {
        let [l, t, r, b] = self.fixture.tap_bounds.map(u64::from);
        ensure!(
            self.taps < 2
                && c.0 == "tap"
                && matches!(c.1["x"].as_u64(), Some(x) if (l..=r).contains(&x))
                && matches!(c.1["y"].as_u64(), Some(y) if (t..=b).contains(&y)),
            "Attended test permits only the configured fixture tap"
        );
        self.taps += 1;
        Ok(())
    }
}
pub struct Runner {
    pub outbound: bool,
    pub link: Option<crate::outbound::Link>,
    pub progress: Option<Value>,
    pub apps_file: Option<String>,
    pub lab: Option<Lab>,
    pub addr: std::net::Ipv4Addr,
    pub key: String,
    pub max_edge: u32,
}
pub(crate) fn profiling() -> bool {
    cfg!(feature = "attended-profile")
        && std::env::var("BACKEND").as_deref() == Ok("runner-device")
        && std::env::var("LAB_DIRECT").as_deref() == Ok("1")
        && std::env::var("PROFILE_BUNDLE").is_ok_and(|id| !id.is_empty())
}

impl Runner {
    async fn request(&self, mut req: Value) -> Result<(Value, Vec<u8>)> {
        if let Some(progress) = &self.progress {
            req["progress"] = progress.clone();
        }
        if std::env::var_os("SKYDIVE_PYTHON").is_some() {
            req["delegated"] = json!(true);
        }
        req["key"] = json!(self.key);
        let mut bytes = serde_json::to_vec(&req)?;
        bytes.push(b'\n');
        let mut response = Vec::new();
        let exchange = async {
            if self.outbound {
                response = self
                    .link
                    .as_ref()
                    .context("Approval required")?
                    .request(bytes)
                    .await?
                    .to_vec();
                return Ok::<_, anyhow::Error>(response.len());
            }
            let mut socket =
                TcpStream::connect((self.addr, if profiling() { 18792 } else { 18791 })).await?;
            socket.write_all(&bytes).await?;
            socket.shutdown().await?;
            socket
                .take(32 * 1024 * 1024)
                .read_to_end(&mut response)
                .await
                .map_err(Into::into)
        };
        tokio::time::timeout(Duration::from_secs(30), exchange)
            .await
            .context("Runner timeout")?
            .context("Runner unavailable. Open iPhone Control and tap Start Control")?;
        let end = response
            .iter()
            .position(|b| *b == b'\n')
            .context("Runner disconnected or key rejected")?;
        let header: Value =
            serde_json::from_slice(&response[..end]).context("Invalid runner reply")?;
        match header["error"].as_str() {
            Some("changed") => bail!("Foreground or geometry changed. Observe again"),
            Some(_) => bail!("Runner operation failed"),
            None => Ok((header, response.split_off(end + 1))),
        }
    }
    fn parse(value: Value) -> Result<State> {
        let state: State = serde_json::from_value(value).context("Missing screen geometry")?;
        ensure!(
            (1..=4096).contains(&state.width)
                && (1..=4096).contains(&state.height)
                && (1.0..=4.0).contains(&state.scale),
            "Invalid screen geometry"
        );
        Ok(state)
    }
}
#[async_trait::async_trait]
impl Device for Runner {
    fn link(&mut self, link: Option<crate::outbound::Link>) {
        self.link = link;
    }
    fn session_key(&mut self, key: String) {
        self.key = key;
    }
    fn progress(
        &mut self,
        phase: &str,
        label: Option<&str>,
        agent: Option<&str>,
        color: Option<&str>,
    ) {
        self.progress = Some(
            json!({"phase":phase,"label":label,"agent":agent,"accent":color,"batch":uuid::Uuid::new_v4().to_string()}),
        );
    }
    fn name(&self) -> &'static str {
        "runner"
    }
    async fn inventory(&mut self) -> Result<Inventory> {
        ensure!(
            self.lab.is_none(),
            "App listing disabled for counter fixture"
        );
        if self.outbound {
            let (mut v, _) = self.request(json!({"op":"apps"})).await?;
            let apps: Vec<crate::device::AppEntry> = serde_json::from_value(v["apps"].take())?;
            let apps: Vec<_> = apps
                .into_iter()
                .filter(|a| {
                    crate::device::validate_bundle(&a.bundle_id).is_ok()
                        && !a.name.trim().is_empty()
                        && !a.name.chars().any(char::is_control)
                })
                .collect();
            tracing::info!(count = apps.len(), "On-device app count");
            return Ok(Inventory {
                source: "device",
                apps,
            });
        }
        if let Some(path) = &self.apps_file {
            use std::os::unix::fs::PermissionsExt;
            let file = std::fs::File::open(path).context("App snapshot unavailable")?;
            let meta = file.metadata()?;
            ensure!(
                meta.is_file() && meta.permissions().mode() & 0o077 == 0 && meta.len() < 4_194_304,
                "Require a private app snapshot"
            );
            return Ok(Inventory {
                source: "installed_snapshot",
                apps: serde_json::from_reader(file).context("Invalid app snapshot")?,
            });
        }
        // Pre-approval discovery must never claim a reachable manual listener.
        ensure!(
            std::env::var_os("SKYDIVE_PYTHON").is_none(),
            "App snapshot unavailable"
        );
        let (mut v, _) = self.request(json!({"op":"apps"})).await?;
        Ok(Inventory {
            source: if self.addr.is_loopback() {
                "simulator_snapshot"
            } else {
                "usb_snapshot"
            },
            apps: serde_json::from_value(v["apps"].take())?,
        })
    }
    async fn state(&mut self) -> Result<State> {
        let start = Instant::now();
        let (state, _) = self.request(json!({"op":"state"})).await?;
        timing::record(|t| {
            t.state_calls += 1;
            t.state_us += timing::us(start);
        });
        let s = Self::parse(state)?;
        if let Some(lab) = &self.lab {
            lab.check(&s)?;
        }
        Ok(s)
    }
    async fn tree(&mut self) -> Result<String> {
        ensure!(self.lab.is_none(), "Fixture only");
        let (v, _) = self.request(json!({"op":"tree"})).await?;
        Ok(v["tree"]
            .as_str()
            .context("Accessibility unavailable")?
            .to_owned())
    }
    async fn execute(&mut self, c: Command) -> Result<Feedback> {
        ensure!(self.lab.is_none(), "Fixture only");
        self.request(json!({"op":"execute","commands":[{"op":c.0,"args":c.1}]}))
            .await?;
        Ok(Feedback::default())
    }
    async fn stop_runner(&mut self) -> Result<()> {
        self.request(json!({"op":"stop"})).await?;
        Ok(())
    }
    async fn evidence(&mut self) -> Result<(Vec<u8>, &'static str)> {
        let (header, bytes) = self.request(json!({"op":"evidence"})).await?;
        let status = match header["status"].as_str() {
            Some("ok") => "ok",
            Some("locked") => "locked",
            _ => "capture_failed",
        };
        if status != "ok" {
            return Ok((vec![], status));
        }
        let (w, h) = image::ImageReader::with_format(Cursor::new(&bytes), image::ImageFormat::Jpeg)
            .into_dimensions()?;
        ensure!(w.min(h) > 0 && w.max(h) == 950, "Invalid evidence geometry");
        Ok((bytes, status))
    }
    async fn stream_input(&mut self, action: &Value, stream: &str) -> Result<Value> {
        ensure!(self.outbound, "Stream required");
        let (reply, _) = self
            .request(json!({"op":"input","stream":stream,"action":action}))
            .await?;
        ensure!(
            reply["outcome"] == "executed"
                || (reply["outcome"] == "rejected"
                    && matches!(
                        reply["reason"].as_str(),
                        Some(
                            "stream_changed"
                                | "secure_field"
                                | "unknown_foreground"
                                | "ax_unavailable"
                                | "unsupported_target"
                        )
                    )),
            "Unconfirmed input"
        );
        Ok(reply)
    }
    async fn lab_input(&mut self, state: &State, command: &Command) -> Result<Value> {
        let direct = std::env::var("LAB_DIRECT").as_deref() == Ok("1");
        ensure!(
            (self.addr.is_loopback()
                || (profiling()
                    && std::env::var("PROFILE_BUNDLE").as_deref() == Ok(state.app.as_str())))
                && self.lab.is_none()
                && (matches!(command.0, "tap" | "drag") || direct && command.0 == "double_tap"),
            "Isolated lab gesture required"
        );
        let (reply,_) = self.request(json!({"op":"lab_input","direct":direct,"async_drag":direct && std::env::var("LAB_LIFT_EXPERIMENT").as_deref()==Ok("1"),"expected":state,"commands":[{"op":command.0,"args":command.1}]})).await?;
        ensure!(
            matches!(reply["outcome"].as_str(), Some("executed" | "rejected")),
            "Uncertain lab input"
        );
        Ok(reply)
    }
    fn inline_frame(&self) -> bool {
        true
    }
    async fn frame(
        &mut self,
        expected: Option<&State>,
        commands: &[Command],
        full: bool,
        crop: bool,
        safety_only: bool,
    ) -> Result<(State, image::DynamicImage, Option<Value>)> {
        ensure!(
            !safety_only
                || ((self.addr.is_loopback() || profiling()) && !crop && self.lab.is_none()),
            "Safety-only frames require the full lab screen"
        );
        let verified;
        let expected = if self.lab.is_some() {
            verified = self.state().await?;
            ensure!(expected.is_none_or(|e| e == &verified), "Fixture changed");
            for cmd in commands {
                if let Some(lab) = &mut self.lab {
                    lab.accept(cmd)?;
                }
            }
            Some(&verified)
        } else {
            expected
        };
        let edge = if full {
            0
        } else if crop {
            4096
        } else {
            self.max_edge
        };
        let actions = commands
            .iter()
            .map(|c| json!({"op":c.0,"args":c.1}))
            .collect::<Vec<_>>();
        let profile = (self.addr.is_loopback() || profiling())
            && !crop
            && self.lab.is_none()
            && std::env::var("LAB_FRAME_TIMING").as_deref() == Ok("1");
        let settle = self.addr.is_loopback()
            && !crop
            && self.lab.is_none()
            && safety_only
            && commands.len() == 1
            && matches!(commands[0].0, "tap" | "drag")
            && std::env::var("LAB_NATIVE_SETTLE").as_deref() == Ok("1");
        let start = Instant::now();
        let (mut v, data) = self
            .request(json!({"op":"frame","expected":expected,"commands":actions,"edge":edge,"visible":!crop && self.lab.is_none(),"safety_only":safety_only,"profile":profile,"lab_settle":settle}))
            .await?;
        timing::record(|t| {
            t.frame_us += timing::us(start);
            t.action_calls += commands.len() as u32;
        });
        let rpc_us = timing::us(start);
        let mut visible = v.get_mut("visible").map(Value::take);
        if settle {
            let samples = v["lab_samples"]
                .as_u64()
                .filter(|n| *n > 0)
                .context("Missing native settlement")?;
            visible.as_mut().context("Missing safety checks")?["lab_samples"] = json!(samples);
        }
        if profile && let Some(labels) = &mut visible {
            let mut values = json!({"rpc":rpc_us});
            for key in [
                "initial", "perform", "guards", "capture", "jpeg", "motion", "settle",
            ] {
                values[key] = json!(
                    v["profile_us"][key]
                        .as_u64()
                        .context("Missing lab timing")?
                );
            }
            labels["lab_profile_us"] = values;
        }
        let state = Self::parse(v)?;
        if let Some(lab) = &self.lab {
            lab.check(&state)?;
        }
        ensure!(!state.app.is_empty(), "Unknown foreground. Observe again");
        if commands.is_empty()
            && let Some(before) = expected
        {
            ensure!(before == &state, "Foreground changed before capture");
        }
        let start = Instant::now();
        let mut reader = image::ImageReader::new(Cursor::new(data)).with_guessed_format()?;
        let mut limits = image::Limits::default();
        limits.max_image_width = Some(4096);
        limits.max_image_height = Some(4096);
        reader.limits(limits);
        let image = reader.decode().context("Invalid runner screenshot")?;
        timing::record(|t| t.decode_us += timing::us(start));
        Ok((state, image, visible))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn screen_geometry_requires_real_dimensions_and_scale() {
        let valid = json!({"app":"org.example.sample","width":440,"height":956,"scale":3});
        let state = Runner::parse(valid.clone()).unwrap();
        assert_eq!(state.point(1000, 1000).unwrap(), (439, 955));
        for (field, value) in [("width", 0), ("height", 9000), ("scale", 0)] {
            let mut invalid = valid.clone();
            invalid[field] = json!(value);
            assert!(Runner::parse(invalid).is_err());
        }
    }
}
