use anyhow::{Context, Result, bail, ensure};
use image::{DynamicImage, Rgb, RgbImage};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::time::Duration;

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct State {
    pub app: String,
    pub width: u32,
    pub height: u32,
    pub scale: f64,
}
impl State {
    pub fn point(&self, x: u16, y: u16) -> Result<(u32, u32)> {
        ensure!(x <= 1000 && y <= 1000, "Coordinates must be 0..1000");
        let axis = |v: u16, n: u32| ((v as u32 * n + 500) / 1000).min(n - 1);
        Ok((axis(x, self.width), axis(y, self.height)))
    }
}
#[derive(Deserialize, JsonSchema, Clone, Copy, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Direction {
    Up,
    Down,
    Left,
    Right,
}
#[derive(Deserialize, JsonSchema, Clone, Copy)]
#[serde(rename_all = "lowercase")]
pub enum TapMode {
    Native,
}
#[derive(Deserialize, JsonSchema, Clone, Copy, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Vertical {
    Up,
    Down,
}
#[derive(Deserialize, JsonSchema)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
pub enum Action<Coordinate = u16> {
    Tap {
        x: Coordinate,
        y: Coordinate,
        /// Omit for normal taps. Use native alone for a new verified safe target. Never retry uncertain input.
        mode: Option<TapMode>,
    },
    DoubleTap {
        x: Coordinate,
        y: Coordinate,
    },
    LongPress {
        x: Coordinate,
        y: Coordinate,
    },
    Drag {
        x: Coordinate,
        y: Coordinate,
        to_x: Coordinate,
        to_y: Coordinate,
    },
    /// Finger motion
    Swipe {
        direction: Direction,
    },
    /// Send alone on a visible vertical list. Collect overlapping pages without tapping. Only the final page is interactive.
    Scan {
        direction: Vertical,
        #[schemars(range(min = 1, max = 6))]
        max_scrolls: u8,
    },
    /// Controlled overlapping page. Down reveals later content, up reveals earlier content.
    Scroll {
        direction: Vertical,
    },
    Type {
        text: String,
    },
    Launch {
        /// Exact bundle ID. Send alone.
        app: String,
    },
    /// Force quit the observed foreground app by exact bundle ID. Send alone. Unsaved work may be lost.
    Terminate {
        app: String,
    },
    Home,
    Wait {
        #[schemars(range(max = 10000))]
        ms: u16,
    },
}
#[derive(serde::Deserialize, Serialize)]
pub struct AppEntry {
    pub name: String,
    pub bundle_id: String,
}
pub struct Inventory {
    pub source: &'static str,
    pub apps: Vec<AppEntry>,
}
impl Inventory {
    pub fn page(mut self, page: u32) -> Result<Value> {
        const SIZE: usize = 100;
        let total = self.apps.len();
        let pages = total.div_ceil(SIZE).max(1);
        ensure!(
            (1..=pages).contains(&(page as usize)),
            "Invalid apps_page. Start at 1 and follow next_page"
        );
        self.apps
            .sort_by(|a, b| a.name.cmp(&b.name).then(a.bundle_id.cmp(&b.bundle_id)));
        let entries: Vec<_> = self
            .apps
            .into_iter()
            .skip((page as usize - 1) * SIZE)
            .take(SIZE)
            .collect();
        Ok(
            json!({"source":self.source,"page":page,"total":total,"next_page":((page as usize) < pages).then(||page+1),"apps":entries}),
        )
    }
}
pub fn validate_bundle(id: &str) -> Result<()> {
    ensure!(
        id.contains('.')
            && id.len() <= 255
            && id.split('.').all(|part| !part.is_empty()
                && part
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))),
        "Expected an exact bundle ID. Use iphone_observe with apps_page 1 and choose the requested app yourself."
    );
    Ok(())
}
#[derive(Default, Serialize)]
pub struct Feedback {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub screen_changed: Option<bool>,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub touch_may_be_dropped: bool,
}
pub struct Command(pub &'static str, pub Value);
impl Action {
    pub fn command(&self, s: &State) -> Result<Command> {
        use Action::*;
        Ok(match self {
            Tap { x, y, mode } => {
                let (x, y) = s.point(*x, *y)?;
                let mut args = json!({"x":x,"y":y});
                if matches!(mode, Some(TapMode::Native)) {
                    args["fast"] = json!(false);
                }
                Command("tap", args)
            }
            DoubleTap { x, y } | LongPress { x, y } => {
                let (x, y) = s.point(*x, *y)?;
                Command(
                    if matches!(self, DoubleTap { .. }) {
                        "double_tap"
                    } else {
                        "long_press"
                    },
                    json!({"x":x,"y":y}),
                )
            }
            Drag { x, y, to_x, to_y } => {
                let (x, y) = s.point(*x, *y)?;
                let (a, b) = s.point(*to_x, *to_y)?;
                Command("drag", json!({"from_x":x,"from_y":y,"to_x":a,"to_y":b}))
            }
            Swipe { direction } => Command("swipe", json!({"direction":direction})),
            Scan { .. } => bail!("Send scan alone"),
            Scroll { direction } => Command("page", json!({"direction":direction})),
            Type { text } => {
                ensure!(
                    !text.is_empty() && text.len() <= 1024 && !text.chars().any(char::is_control),
                    "Use 1..1024 UTF-8 bytes without control characters"
                );
                Command("type", json!({"text":text}))
            }
            Launch { app } => {
                let id = app;
                validate_bundle(id)?;
                Command("activate_app", json!({"bundle_id":id}))
            }
            Terminate { app } => {
                validate_bundle(app)?;
                ensure!(
                    app == &s.app,
                    "Use the exact foreground bundle ID from this observation"
                );
                Command("terminate_app", json!({"bundle_id":app}))
            }
            Home => Command("home", json!({})),
            Wait { ms } => {
                ensure!(*ms <= 10_000, "Wait limit 10000 ms");
                Command("wait", json!(ms))
            }
        })
    }
}
#[async_trait::async_trait]
pub trait Device: Send {
    fn link(&mut self, _link: Option<crate::outbound::Link>) {}
    fn session_key(&mut self, _key: String) {}
    fn progress(
        &mut self,
        _phase: &str,
        _label: Option<&str>,
        _agent: Option<&str>,
        _color: Option<&str>,
    ) {
    }
    async fn inventory(&mut self) -> Result<Inventory>;
    async fn state(&mut self) -> Result<State>;
    async fn evidence(&mut self) -> Result<(Vec<u8>, &'static str)> {
        bail!("Evidence unavailable")
    }
    async fn stream_input(&mut self, _action: &Value, _stream: &str) -> Result<Value> {
        bail!("Stream unavailable")
    }
    async fn lab_input(&mut self, _state: &State, _command: &Command) -> Result<Value> {
        anyhow::bail!("Streaming unavailable")
    }
    fn inline_frame(&self) -> bool {
        false
    }
    async fn frame(
        &mut self,
        _expected: Option<&State>,
        _commands: &[Command],
        _full: bool,
        _crop: bool,
        _safety_only: bool,
    ) -> Result<(State, DynamicImage, Option<Value>)> {
        bail!("Inline frame unsupported")
    }
    fn standalone_visible(&self) -> Option<Value> {
        None
    }
    async fn screenshot(
        &mut self,
        _s: &State,
        _full: bool,
        _cropped: bool,
    ) -> Result<DynamicImage> {
        bail!("Standalone screenshot unsupported")
    }
    async fn tree(&mut self) -> Result<String>;
    async fn execute(&mut self, c: Command) -> Result<Feedback>;
    async fn stop_runner(&mut self) -> Result<()> {
        bail!("Runner shutdown unsupported")
    }
    fn name(&self) -> &'static str;
}
pub struct Mock {
    pub app: String,
    pub on: bool,
}
#[async_trait::async_trait]
impl Device for Mock {
    async fn inventory(&mut self) -> Result<Inventory> {
        Ok(Inventory {
            source: "mock",
            apps: (0..205)
                .map(|n| AppEntry {
                    name: format!("Fixture {n:03}"),
                    bundle_id: format!("org.example.fixture{n}"),
                })
                .collect(),
        })
    }
    fn name(&self) -> &'static str {
        "mock"
    }
    async fn state(&mut self) -> Result<State> {
        Ok(State {
            app: self.app.clone(),
            width: 390,
            height: 844,
            scale: 3.,
        })
    }
    fn standalone_visible(&self) -> Option<Value> {
        Some(
            json!({"status":"ok","viewport":[0,0,1000,1000],"items":[{"label":"Toggle","bounds":[559,623,836,751],"role":"button"}]}),
        )
    }
    async fn screenshot(&mut self, s: &State, full: bool, _cropped: bool) -> Result<DynamicImage> {
        let k = if full { 3 } else { 2 };
        Ok(DynamicImage::ImageRgb8(RgbImage::from_fn(
            s.width * k,
            s.height * k,
            |x, y| {
                let (x, y) = (x as i32 / k as i32, y as i32 / k as i32);
                let button = (x - 272).pow(2) + (y - 580).pow(2) < 54 * 54;
                Rgb(if button {
                    if self.on {
                        [30, 200, 119]
                    } else {
                        [255, 145, 35]
                    }
                } else if (35..355).contains(&x) && (90..210).contains(&y) {
                    [42, 52, 75]
                } else {
                    [14, 19, 33]
                })
            },
        )))
    }
    async fn tree(&mut self) -> Result<String> {
        Ok(format!(
            "Button Toggle [218,526,108,108] selected={}",
            self.on
        ))
    }
    async fn execute(&mut self, Command(method, v): Command) -> Result<Feedback> {
        match method {
            "activate_app" => self.app = v["bundle_id"].as_str().context("Missing bundle")?.into(),
            "terminate_app" => {
                ensure!(v["bundle_id"] == self.app, "Wrong mock target");
                self.on = false;
                self.app = "org.example.home".into();
            }
            "home" => self.app = "org.example.home".into(),
            "tap" => {
                let d = |k: &str, n: i64| (v[k].as_i64().unwrap_or_default() - n).pow(2);
                if d("x", 272) + d("y", 580) < 54 * 54 {
                    self.on = !self.on
                } else {
                    return Ok(Feedback {
                        screen_changed: Some(false),
                        touch_may_be_dropped: true,
                    });
                }
            }
            "type" if v["text"] == "mock:disconnect" => {
                self.on = true;
                bail!("Simulated loss")
            }
            _ => {}
        };
        Ok(Feedback::default())
    }
}
pub async fn dispatch<D: Device + ?Sized>(dev: &mut D, c: Command) -> Result<Feedback> {
    if c.0 == "wait" {
        let start = std::time::Instant::now();
        tokio::time::sleep(Duration::from_millis(c.1.as_u64().unwrap_or_default())).await;
        crate::timing::record(|t| t.wait_us += crate::timing::us(start));
        Ok(Feedback::default())
    } else {
        dev.execute(c).await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fractional_points_are_delegate_only() {
        let input = json!({"type":"tap","x":234.125,"y":440.5});
        assert!(serde_json::from_value::<Action>(input.clone()).is_err());
        let Action::Tap { x, y, .. } = serde_json::from_value::<Action<f64>>(input).unwrap() else {
            panic!("expected tap")
        };
        assert_eq!((x, y), (234.125, 440.5));
    }

    #[test]
    fn geometry() {
        for (width, height) in [(390, 844), (844, 390)] {
            let s = State {
                width,
                height,
                app: String::new(),
                scale: 3.,
            };
            assert_eq!(s.point(500, 500).unwrap(), (width / 2, height / 2));
            assert_eq!(s.point(1000, 1000).unwrap(), (width - 1, height - 1));
            assert!(s.point(1001, 0).is_err());
        }
    }
}

#[test]
fn primitive_contract() {
    let state = State {
        app: "org.example.fixture".into(),
        width: 400,
        height: 800,
        scale: 2.0,
    };
    let parse = |value| serde_json::from_value::<Action>(value);
    for old in [
        json!({"type":"scan","direction":"down","max_scrolls":2,"query":[]}),
        json!({"type":"scan","direction":"left","max_scrolls":2}),
        json!({"type":"scroll","direction":"right"}),
        json!({"type":"tap","mode":"retry","x":0,"y":0}),
        json!({"type":"native_tap","x":0,"y":0}),
        json!({"type":"key","key":"return","x":0,"y":0}),
        json!({"type":"restart","app":state.app}),
        json!({"type":"create_and_type","create_label":"New Note","title":"A","body":"B"}),
        json!({"type":"navigate","goal":"Overview","max_steps":2}),
    ] {
        assert!(parse(old).is_err());
    }
    let command = |v| parse(v).unwrap().command(&state).unwrap();
    let tap = command(json!({"type":"tap","mode":"native","x":500,"y":750}));
    assert_eq!(tap.0, "tap");
    assert_eq!(tap.1, json!({"x":200,"y":600,"fast":false}));
    assert_eq!(
        command(json!({"type":"scroll","direction":"down"})).0,
        "page"
    );
    assert_eq!(
        command(json!({"type":"swipe","direction":"down"})).0,
        "swipe"
    );
}

// Review new inputs against docs/principles.md before changing this contract.
// Check the generated public API, independent of private runner commands.
#[test]
fn public_action_contract() {
    use std::collections::{BTreeMap, BTreeSet};
    let schema = serde_json::to_value(schemars::schema_for!(Action)).unwrap();
    let variants = schema["oneOf"].as_array().expect("tagged action variants");
    let mut actual = BTreeMap::new();
    for variant in variants {
        let properties = variant["properties"].as_object().unwrap();
        let tag = properties["type"]["const"].as_str().unwrap();
        let fields = properties
            .keys()
            .map(String::as_str)
            .filter(|key| *key != "type")
            .collect::<BTreeSet<_>>();
        assert!(
            actual.insert(tag, fields).is_none(),
            "duplicate action {tag}"
        );
    }
    let expected = [
        ("tap", "x y mode"),
        ("double_tap", "x y"),
        ("long_press", "x y"),
        ("drag", "x y to_x to_y"),
        ("swipe", "direction"),
        ("scroll", "direction"),
        ("scan", "direction max_scrolls"),
        ("type", "text"),
        ("launch", "app"),
        ("terminate", "app"),
        ("home", ""),
        ("wait", "ms"),
    ]
    .map(|(name, fields)| (name, fields.split_whitespace().collect()));
    assert_eq!(
        actual,
        BTreeMap::from(expected),
        "Review action inputs against docs/principles.md"
    );
}
