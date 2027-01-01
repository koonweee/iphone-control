use super::*;
fn preview(frame: &Capture) -> Result<(Block, usize)> {
    let thumb = image::load_from_memory(&frame.bytes)?.thumbnail(560, 560);
    let mut buf = Vec::new();
    image::codecs::jpeg::JpegEncoder::new_with_quality(&mut buf, 70)
        .encode_image(&thumb.to_rgb8())?;
    let len = buf.len();
    Ok((Block::image(STANDARD.encode(buf), "image/jpeg"), len))
}

impl Phone {
    pub(super) async fn scan(
        &mut self,
        id: &str,
        s: State,
        direction: Vertical,
        limit: u8,
    ) -> Result<Reply> {
        ensure!(
            (1..=6).contains(&limit),
            "Scan vertically with max_scrolls 1..6"
        );
        let started = Instant::now();
        let mut frame = self
            .read_frame(id, View::default(), Some(s.clone()), &[], &[])
            .await?;
        let mut history = Vec::new();
        let mut page = 0;
        let viewport = frame.meta["visible"]["viewport"].clone();
        let mut unchanged = false;
        let reason = loop {
            let visible = &frame.meta["visible"];
            if visible["status"] != "ok" {
                break "unavailable_or_blocked";
            }
            if unchanged {
                break "no_visible_progress";
            }
            if viewport.is_null() || viewport != visible["viewport"] {
                break "check_viewport";
            }
            if page >= limit {
                break "limit";
            }
            if started.elapsed() >= Duration::from_secs(18) {
                break "time_budget";
            }
            // Count only previews and the current full image in transport metrics.
            let thumb = preview(&frame)?;
            timing::record(|t| t.bytes = t.bytes.saturating_sub(frame.bytes.len()) + thumb.1);
            history.push((thumb.0, visible.clone()));
            let command = Command(
                "scan_page",
                json!({"direction":direction,"viewport":viewport}),
            );
            let next = if self.dev.inline_frame() {
                self.read_frame(id, View::default(), Some(s.clone()), &[command], &[])
                    .await
            } else {
                ensure!(self.dev.name() == "mock", "Scan unavailable");
                self.dev.execute(command).await?;
                self.read_frame(id, View::default(), Some(s.clone()), &[], &[])
                    .await
            }
            .context("Scan interrupted. Observe again. Do not repeat uncertain input")?;
            ensure!(
                next.state == s,
                "Screen changed during scan. Observe again. Do not repeat"
            );
            unchanged = next.digest == frame.digest;
            frame = next;
            page += 1;
        };
        frame.meta["actions_sent"] = json!(u8::from(page > 0));
        frame.meta["scan"] = json!({
            "reason":reason, "scrolls":page, "current_page":page,
            "no_visible_progress":unchanged,
            "images":"First image and visible describe the current page. Historical previews follow in ascending order from zero. Never tap historical coordinates."
        });
        let (mut reply, obs, state, digest) = frame.finish();
        for (i, (image, visible)) in history.into_iter().enumerate() {
            reply.content.push(Block::text(
                json!({"historical_page":i,"interactive":false,"visible":visible}).to_string(),
            ));
            reply.content.push(image);
        }
        let lease = self.owner(id)?;
        lease.seen = Some((obs, state));
        lease.last_frame = Some(digest);
        Ok(reply)
    }
}
