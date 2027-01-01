use anyhow::{Context, Result, ensure};
use serde_json::{Value, json};
use std::{io::Cursor, time::Duration};

pub struct Runner {
    pub link: crate::outbound::Link,
    pub key: String,
    pub progress: Option<Value>,
}
impl Runner {
    async fn request(&self, mut req: Value) -> Result<(Value, Vec<u8>)> {
        if let Some(progress) = &self.progress {
            req["progress"] = progress.clone();
        }
        req["key"] = json!(self.key);
        let mut bytes = serde_json::to_vec(&req)?;
        bytes.push(b'\n');
        // A long text event can outlast the ordinary transport timeout.
        // The enclosing execution budget still limits the entire delegation.
        let wait = if req["action"]["type"] == "type" {
            crate::EXECUTION_SECONDS
        } else {
            30
        };
        let mut response =
            tokio::time::timeout(Duration::from_secs(wait), self.link.request(bytes))
                .await
                .context("Runner timeout")??
                .to_vec();
        let end = response
            .iter()
            .position(|b| *b == b'\n')
            .context("Missing runner reply")?;
        let header: Value = serde_json::from_slice(&response[..end])?;
        ensure!(
            header.is_object() && header.get("error").is_none(),
            "Invalid runner reply"
        );
        Ok((header, response.split_off(end + 1)))
    }
    pub async fn return_to_chatgpt(&self) -> Result<()> {
        self.request(json!({"op":"return_to_chatgpt"})).await?;
        Ok(())
    }
    pub fn progress(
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
    pub async fn stop_runner(&mut self) -> Result<()> {
        self.request(json!({"op":"stop"})).await?;
        Ok(())
    }
    pub async fn evidence(&mut self) -> Result<(Vec<u8>, &'static str)> {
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
    pub async fn stream_input(&mut self, action: &Value, stream: &str) -> Result<Value> {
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
                                | "unsupported_target"
                                | "clipboard_target_unavailable"
                                | "clipboard_write_failed"
                                | "clipboard_return_failed"
                        )
                    )),
            "Unconfirmed input"
        );
        Ok(reply)
    }
}
