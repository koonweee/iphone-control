//! One optional numeric trace per tool call. No RPC arguments, app names,
//! observation IDs, image fingerprints, runner text or session identifiers.
use serde::Serialize;
use std::{cell::RefCell, time::Instant};

#[derive(Default, Serialize)]
pub struct Timing {
    pub gap_ms: Option<u64>,
    pub total_us: u64,
    pub state_us: u64,
    pub state_calls: u32,
    pub pre_capture_us: u64,
    pub post_capture_us: u64,
    pub action_us: u64,
    pub action_calls: u32,
    pub settle_ms: u64,
    pub settle_reports: u32,
    pub unstable: u32,
    pub unknown_change: u32,
    pub frame_us: u64,
    pub screenshot_us: u64,
    pub screenshot_headers_us: u64,
    pub screenshot_body_us: u64,
    pub decode_us: u64,
    pub encode_us: u64,
    pub bytes: usize,
    pub wait_us: u64,
    pub other_rpc_us: u64,
}

tokio::task_local! {static CURRENT: RefCell<Timing>;}

pub fn us(start: Instant) -> u64 {
    start.elapsed().as_micros() as u64
}

pub fn record(f: impl FnOnce(&mut Timing)) {
    let _ = CURRENT.try_with(|t| f(&mut t.borrow_mut()));
}

pub async fn measure<T>(
    enabled: bool,
    previous: &mut Option<Instant>,
    kind: &'static str,
    work: impl Future<Output = anyhow::Result<T>>,
) -> anyhow::Result<T> {
    if !enabled {
        return work.await;
    }
    let start = Instant::now();
    let timing = Timing {
        gap_ms: previous.map(|t| start.duration_since(t).as_millis() as u64),
        ..Timing::default()
    };
    CURRENT
        .scope(RefCell::new(timing), async {
            let result = work.await;
            *previous = Some(Instant::now());
            record(|t| {
                t.total_us = us(start);
                if let Ok(data) = serde_json::to_string(t) {
                    tracing::info!(kind, ok=result.is_ok(), timing=%data);
                }
            });
            result
        })
        .await
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn trace_scope_resets_after_errors_and_disabled_calls() {
        let mut previous = None;
        measure(false, &mut previous, "observe", async {
            record(|_| panic!("disabled"));
            Ok(())
        })
        .await
        .unwrap();
        assert!(previous.is_none());
        let result: anyhow::Result<()> = measure(true, &mut previous, "act", async {
            record(|t| {
                assert_eq!(t.gap_ms, None);
                t.action_calls += 1;
            });
            anyhow::bail!("fixture failure")
        })
        .await;
        assert!(result.is_err());
        assert!(previous.is_some());
        record(|_| panic!("scope leaked"));
        measure(true, &mut previous, "observe", async {
            CURRENT.with(|t| {
                let t = t.borrow();
                assert!(t.gap_ms.is_some());
                assert_eq!(t.action_calls, 0);
            });
            Ok(())
        })
        .await
        .unwrap();
    }
}
