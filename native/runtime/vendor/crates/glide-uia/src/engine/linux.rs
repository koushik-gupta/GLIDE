use super::*;
use crate::types::verify_live_target;
use glide_core::linux::Worker;
use serde_json::json;

static WINDOWS: Worker = Worker::new(SCRIPT, 3);

pub fn enumerate_visible_windows() -> Vec<WindowInfo> {
    WINDOWS.call(json!(["windows"])).unwrap_or_default()
}
pub fn foreground_window() -> Option<WindowInfo> {
    enumerate_visible_windows()
        .into_iter()
        .find(|w| w.is_foreground)
}
pub fn window_info(id: isize) -> Option<WindowInfo> {
    enumerate_visible_windows()
        .into_iter()
        .find(|w| w.hwnd == id)
}
pub fn window_at(x: i32, y: i32) -> Option<(isize, i32)> {
    enumerate_visible_windows()
        .into_iter()
        .filter(|w| !w.is_minimized && w.rect.contains_point(x, y))
        .max_by_key(|w| w.is_foreground)
        .map(|w| (w.hwnd, (w.hwnd >> 16) as i32))
}
pub fn manage_window(hwnd: isize, action: &str) -> Result<Option<String>> {
    WINDOWS.call(json!(["manage", hwnd, action]))
}

// Each engine owns its element cache. Watchers use scratch snapshots.
pub(super) struct Backend(Worker);
impl Backend {
    pub fn new() -> Result<Self> {
        Ok(Self(Worker::new(SCRIPT, 4)))
    }
    pub fn snapshot(&self, hwnd: Option<isize>, limit: usize, observe: bool) -> Result<UiSnapshot> {
        let start = std::time::Instant::now();
        let (open_windows, mut nodes): (Vec<WindowInfo>, Vec<UiNode>) =
            self.0.call(json!(["snapshot", hwnd, limit, observe]))?;
        let window = open_windows
            .iter()
            .find(|w| hwnd.map_or(w.is_foreground, |h| w.hwnd == h))
            .cloned()
            .unwrap_or_default();
        if window.hwnd == 0 || is_self_window(&window) {
            nodes.clear();
        }
        let browser_tabs = if is_browser_process(&window.process_name) {
            tabs(&window, &nodes)
        } else {
            vec![]
        };
        Ok(UiSnapshot {
            window,
            open_windows,
            browser_tabs,
            is_sparse: nodes.iter().filter(|n| n.is_interactive()).count() < 3,
            nodes,
            captured_ms: start.elapsed().as_millis() as u64,
            ..Default::default()
        })
    }
    pub fn foreground_window_info(&self) -> Result<WindowInfo> {
        Ok(foreground_window().unwrap_or_default())
    }
    pub fn query_focused(&self) -> Result<Option<UiNode>> {
        let nodes: Vec<UiNode> = self.0.call(json!(["nodes", 0, 1, "focus", null]))?;
        Ok(nodes.into_iter().next())
    }
    pub fn query_controls(
        &self,
        h: isize,
        roles: &[String],
        hint: Option<&str>,
        limit: usize,
    ) -> Result<Vec<UiNode>> {
        self.0
            .call(json!(["nodes", h, limit, "controls", [roles, hint]]))
    }
    pub fn query_region(&self, h: isize, r: Rect, limit: usize) -> Result<Vec<UiNode>> {
        let mut nodes: Vec<UiNode> = self.0.call(json!(["nodes", h, 1000, "region", r]))?;
        nodes.sort_by_key(|n| n.rect.area());
        nodes.truncate(limit);
        Ok(nodes)
    }
    pub fn expand_subtree(&self, id: &str, limit: usize) -> Result<Vec<UiNode>> {
        self.0.call(json!(["nodes", 0, limit, "subtree", id]))
    }
    pub fn read_text_rows(&self, id: &str) -> Result<Vec<String>> {
        self.0.call(json!(["rows", id]))
    }
    fn tab_nodes(&self, h: isize) -> Result<Vec<(BrowserTab, String)>> {
        let w = window_info(h).ok_or_else(|| anyhow!("Window closed"))?;
        let nodes = self.query_controls(h, &["tab".into()], None, 100)?;
        Ok(tabs(&w, &nodes)
            .into_iter()
            .zip(nodes.into_iter().map(|n| n.id))
            .collect())
    }
    pub fn list_browser_tabs(&self, h: isize) -> Result<Vec<BrowserTab>> {
        Ok(self.tab_nodes(h)?.into_iter().map(|p| p.0).collect())
    }
    pub fn activate_browser_tab(&self, h: isize, q: &[String]) -> Result<Option<BrowserTab>> {
        let best = self
            .tab_nodes(h)?
            .into_iter()
            .filter_map(|(tab, id)| {
                let score = score_browser_tab_match(&tab.title, q);
                (score > 0).then_some((score, tab, id))
            })
            .max_by_key(|p| p.0);
        if let Some((_, tab, id)) = best {
            if !tab.is_selected {
                self.select(&id)?;
            }
            return Ok(Some(tab));
        }
        Ok(None)
    }
    fn act(&self, id: &str, action: &str, value: &str) -> Result<UiaActionResult> {
        let node: UiNode = self.0.call(json!(["act", id, action, value]))?;
        Ok(UiaActionResult {
            used_pattern: true,
            center: Some(node.center()),
            message: format!("AT-SPI {action} {id}"),
        })
    }
    pub fn invoke(&self, id: &str) -> Result<UiaActionResult> {
        self.act(id, "invoke", "")
    }
    pub fn toggle(&self, id: &str) -> Result<UiaActionResult> {
        self.act(id, "toggle", "")
    }
    pub fn select(&self, id: &str) -> Result<UiaActionResult> {
        self.act(id, "select", "")
    }
    pub fn focus(&self, id: &str) -> Result<UiaActionResult> {
        self.act(id, "focus", "")
    }
    pub fn expand(&self, id: &str, expand: bool) -> Result<UiaActionResult> {
        self.act(id, if expand { "expand" } else { "collapse" }, "")
    }
    pub fn scroll(&self, id: &str, d: &str) -> Result<UiaActionResult> {
        self.act(id, "scroll", d)
    }
    pub fn set_value(&self, id: &str, v: &str) -> Result<UiaActionResult> {
        self.act(id, "value", v)
    }
    pub fn verify_target(
        &self,
        id: &str,
        role: &str,
        name: &str,
        r: Rect,
    ) -> Result<TargetVerification> {
        let n: UiNode = self.0.call(json!(["live", id]))?;
        Ok(verify_live_target(
            role,
            name,
            r,
            &n.role,
            &n.name,
            n.rect,
            n.is_enabled,
            n.rect.is_empty(),
            n.is_protected,
        ))
    }
}
fn tabs(w: &WindowInfo, nodes: &[UiNode]) -> Vec<BrowserTab> {
    nodes
        .iter()
        .filter(|n| n.role == "tab")
        .map(|n| BrowserTab {
            hwnd: w.hwnd,
            title: n.name.clone(),
            process_name: w.process_name.clone(),
            is_selected: n.state.as_deref() == Some("selected"),
        })
        .collect()
}

pub(crate) const SCRIPT: &str = concat!(
    include_str!("navigation.py"),
    "\n",
    include_str!("atspi.py")
);
pub fn desktop_action(args: &serde_json::Value) -> Result<Option<String>> {
    // Compositor commands don't need to load PyGObject or wait behind a
    // window enumeration if a client is slow to answer AT-SPI requests.
    static DESKTOP: Worker = Worker::new(
        concat!(include_str!("navigation.py"), "\ndispatch = desktop_action"),
        4,
    );
    DESKTOP.call(json!([args]))
}
