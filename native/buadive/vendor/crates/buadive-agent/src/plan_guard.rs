//! Dive 3 Phase 2 execution guards for cheap, low-reasoning models (`GPT-6 Luna Low`,
//! `Gemini Helium Low`):
//! - Per-step lightweight local assertions (`expect_text`, `expect_focus`, `expect_window`,
//!   `expect_dialog_gone`) that halt multi-step plans immediately on failure or modal surprises.
//! - Quick-click pipelining between consecutive numbered element clicks (skipping full
//!   screenshots & full UIA re-walks once UIA settles).
//! - Window-pinned stream guard pausing queued stream steps across window switches.
//! - Speculative first-press candidate scoring & risk prefetch while the planner streams.

use buadive_providers::{is_consequential_step, PlannedStep};
use buadive_uia::{Rect, UiLayer, UiNode, UiSnapshot};
use std::collections::HashSet;

#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct StepExpectation {
    pub expect_text: Option<String>,
    pub expect_focus: Option<String>,
    pub expect_window: Option<String>,
    pub expect_dialog_gone: bool,
}

impl StepExpectation {
    pub fn from_step(step: &PlannedStep) -> Self {
        let str_field = |k: &str| {
            step.args
                .get(k)
                .and_then(|v| v.as_str())
                .map(str::trim)
                .filter(|s| !s.is_empty())
                .map(str::to_string)
        };
        Self {
            expect_text: str_field("expect_text"),
            expect_focus: str_field("expect_focus"),
            expect_window: str_field("expect_window"),
            expect_dialog_gone: step
                .args
                .get("expect_dialog_gone")
                .and_then(|v| v.as_bool())
                .unwrap_or(false),
        }
    }

    pub fn is_empty(&self) -> bool {
        self.expect_text.is_none()
            && self.expect_focus.is_none()
            && self.expect_window.is_none()
            && !self.expect_dialog_gone
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum PlanStepVerdict {
    Continue,
    Halt { reason: String },
}

fn norm_loose(s: &str) -> String {
    s.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_ascii_lowercase()
}

/// Detects newly appeared browser Downloads flyouts (Edge, Chrome, Brave, Dia) that pop up
/// over the right/top of the page after a file download click and occlude adjacent icons.
pub fn has_browser_downloads_popup(snap: &UiSnapshot) -> bool {
    if !buadive_uia::is_browser_process(&snap.window.process_name) {
        return false;
    }
    snap.nodes.iter().any(|n| {
        let low = n.name.trim().to_ascii_lowercase();
        let is_popup_phrase = matches!(
            low.as_str(),
            "recent download history"
                | "downloads hub"
                | "open file"
                | "show in folder"
                | "see more downloads"
                | "keep"
                | "keep file"
        ) || (low.starts_with("open ") && low.ends_with(".pdf"))
            || low.contains("downloads popup")
            || low.contains("recent downloads");
        let is_downloads_overlay = low == "downloads"
            && matches!(n.layer, Some(UiLayer::Dialog | UiLayer::Sheet | UiLayer::Menu))
            || (low == "downloads" && matches!(n.role.as_str(), "win" | "pane" | "group" | "dialog"));
        is_popup_phrase || is_downloads_overlay
    })
}

/// True when clicking `step` can trigger a file download flyout, open a dropdown/menu,
/// or hit an unlabeled/coordinate browser icon that must be observed before continuing a batch.
pub fn is_download_or_popup_trigger(step: &PlannedStep, snap: Option<&UiSnapshot>) -> bool {
    if step.tool != "click" {
        return false;
    }
    let is_browser = snap.is_some_and(|s| buadive_uia::is_browser_process(&s.window.process_name));
    let id = step.args.get("id").and_then(|v| v.as_str());
    let name = step.args.get("name").and_then(|v| v.as_str());
    let has_xy_only = id.is_none() && name.is_none() && step.args.get("x").is_some();
    if is_browser && has_xy_only {
        return true;
    }
    const TRIGGER_KWS: &[&str] = &[
        "download", "baixar", "export", "pdf", "save", "salvar", "arquivo", "anexo", "dropdown",
        "select", "selecionar", "menu", "year", "ano",
    ];
    if let Some(n) = name {
        let low = n.to_ascii_lowercase();
        if TRIGGER_KWS.iter().any(|kw| low.contains(kw)) {
            return true;
        }
    }
    if let Some(s) = snap {
        if let Some(node) = s.find_node(id, name) {
            if matches!(node.role.as_str(), "combo" | "menu") {
                return true;
            }
            let nlow = node.name.trim().to_ascii_lowercase();
            let hlow = node.help.as_deref().unwrap_or("").to_ascii_lowercase();
            if TRIGGER_KWS
                .iter()
                .any(|kw| nlow.contains(kw) || hlow.contains(kw))
            {
                return true;
            }
            // Unnamed icon buttons/links inside a browser (e.g. small table download icons)
            if is_browser && nlow.is_empty() && matches!(node.role.as_str(), "btn" | "link" | "img")
            {
                return true;
            }
        }
    }
    false
}

/// Evaluates whether a multi-step plan should continue after `step` executed.
/// Halts immediately if a new modal/dialog/Downloads flyout appeared unexpectedly or an assertion failed.
pub fn verify_step_postcondition(
    step: &PlannedStep,
    before: Option<&UiSnapshot>,
    after: &UiSnapshot,
    is_final_step: bool,
) -> PlanStepVerdict {
    let had_dialog = before.is_some_and(|s| {
        s.nodes
            .iter()
            .any(|n| matches!(n.layer, Some(UiLayer::Dialog | UiLayer::Sheet)))
    });
    let has_dialog = after
        .nodes
        .iter()
        .any(|n| matches!(n.layer, Some(UiLayer::Dialog | UiLayer::Sheet)));

    if !had_dialog && has_dialog && !is_final_step {
        return PlanStepVerdict::Halt {
            reason: "unexpected dialog or sheet appeared mid-plan".into(),
        };
    }

    let had_downloads = before.is_some_and(has_browser_downloads_popup);
    let has_downloads = has_browser_downloads_popup(after);
    if !had_downloads && has_downloads && !is_final_step {
        return PlanStepVerdict::Halt {
            reason: "browser Downloads popup appeared over the page — press Escape to dismiss it and re-inspect live positions before clicking remaining icons".into(),
        };
    }

    let had_menu = before.is_some_and(|s| {
        s.nodes
            .iter()
            .any(|n| matches!(n.layer, Some(UiLayer::Menu)))
    });
    let has_menu = after
        .nodes
        .iter()
        .any(|n| matches!(n.layer, Some(UiLayer::Menu)));
    if !had_menu && has_menu && !is_final_step && step.tool == "click" {
        return PlanStepVerdict::Halt {
            reason: "dropdown/menu popup opened mid-plan — inspect its visible options (and scroll up/down inside it if needed) before acting".into(),
        };
    }

    let exp = StepExpectation::from_step(step);
    if exp.is_empty() {
        return PlanStepVerdict::Continue;
    }

    if exp.expect_dialog_gone && has_dialog {
        return PlanStepVerdict::Halt {
            reason: "expected dialog to close, but dialog is still visible".into(),
        };
    }

    if let Some(ref win_q) = exp.expect_window {
        let q = win_q.to_ascii_lowercase();
        let matched = after.window.title.to_ascii_lowercase().contains(&q)
            || after.window.process_name.to_ascii_lowercase().contains(&q);
        if !matched {
            return PlanStepVerdict::Halt {
                reason: format!(
                    "expected window matching '{}', active window is '{}'",
                    win_q, after.window.title
                ),
            };
        }
    }

    if let Some(ref focus_q) = exp.expect_focus {
        let q = focus_q.to_ascii_lowercase();
        let matched = after.nodes.iter().any(|n| {
            n.has_focus
                && (n.name.to_ascii_lowercase().contains(&q)
                    || n.role.eq_ignore_ascii_case(&q)
                    || n.id.eq_ignore_ascii_case(&q))
        });
        if !matched {
            return PlanStepVerdict::Halt {
                reason: format!("expected focused control matching '{}'", focus_q),
            };
        }
    }

    if let Some(ref txt) = exp.expect_text {
        let strict = is_final_step || step.tool != "type_text";
        let matched = if strict {
            let low = txt.to_ascii_lowercase();
            after.nodes.iter().any(|n| {
                n.name.to_ascii_lowercase().contains(&low)
                    || n.value
                        .as_deref()
                        .is_some_and(|v| v.to_ascii_lowercase().contains(&low))
            })
        } else {
            let needle = norm_loose(txt);
            after.nodes.iter().any(|n| {
                norm_loose(&n.name).contains(&needle)
                    || n.value
                        .as_deref()
                        .is_some_and(|v| norm_loose(v).contains(&needle))
            })
        };
        if !matched {
            return PlanStepVerdict::Halt {
                reason: format!("expected text '{}' not present after {}", txt, step.tool),
            };
        }
    }

    PlanStepVerdict::Continue
}

/// Returns true when consecutive numbered clicks in the same window can pipeline cleanly
/// without an intermediate full screenshot or full UIA tree walk (openSkydive quick-click mode).
pub fn can_quick_click_next(
    current: &PlannedStep,
    next: &PlannedStep,
    active_window: Option<&UiSnapshot>,
) -> bool {
    if current.tool != "click" || next.tool != "click" {
        return false;
    }
    let has_target = |s: &PlannedStep| {
        s.args
            .get("id")
            .and_then(|v| v.as_str())
            .is_some_and(|id| !id.trim().is_empty())
            || s.args
                .get("name")
                .and_then(|v| v.as_str())
                .is_some_and(|n| !n.trim().is_empty())
    };
    if !has_target(current) || !has_target(next) {
        return false;
    }
    if !StepExpectation::from_step(current).is_empty() {
        return false;
    }
    if is_consequential_step(&current.tool, &current.args)
        || is_consequential_step(&next.tool, &next.args)
    {
        return false;
    }
    // Never quick-click past a download icon, dropdown, or unnamed browser icon —
    // Edge/Chrome Downloads flyouts or shifting table rows can cover the next click!
    if is_download_or_popup_trigger(current, active_window) {
        return false;
    }
    if let Some(snap) = active_window {
        // Never quick-click inside a modal/sheet transition or when a destructive label is targeted.
        let next_id = next.args.get("id").and_then(|v| v.as_str());
        let next_name = next.args.get("name").and_then(|v| v.as_str());
        if let Some(node) = snap.find_node(next_id, next_name) {
            if node.is_protected {
                return false;
            }
        }
    }
    true
}

/// Semantic target-aware gate for early streaming execution (D4.5 §2).
/// Combines provider-level tool reversibility with live UIA target semantics:
/// - Allows read-only discovery, reversible navigation (`open_url`, `open_app`, `switch_tab`,
///   `focus_window`), reversible `scroll`, and explicitly bound non-protected navigation clicks
///   on safe `tab`/`link`/`menu` controls.
/// - Strictly holds raw `(x, y)` clicks, unknown IDs, toggles, typing, account/auth controls
///   (`sign out`, `log out`, `switch account`), downloads, and all consequential actions.
pub fn is_safe_early_stream_action(step: &PlannedStep, snap: Option<&UiSnapshot>) -> bool {
    if is_consequential_step(&step.tool, &step.args) {
        return false;
    }
    if buadive_providers::is_reversible_early_stream_tool(&step.tool, &step.args) {
        return true;
    }
    if step.tool == "click" {
        if step.args.get("double").and_then(|v| v.as_bool()).unwrap_or(false)
            || step.args.get("right").and_then(|v| v.as_bool()).unwrap_or(false)
        {
            return false;
        }
        let id = step.args.get("id").and_then(|v| v.as_str());
        let name = step.args.get("name").and_then(|v| v.as_str());
        if id.is_none() && name.is_none() {
            // Raw coordinate click is NEVER safe for early speculative streaming!
            return false;
        }
        if is_download_or_popup_trigger(step, snap) {
            return false;
        }
        let Some(s) = snap else {
            return false;
        };
        let Some(node) = s.find_node(id, name) else {
            return false;
        };
        if !node.is_enabled || node.is_protected {
            return false;
        }
        if !matches!(node.role.as_str(), "tab" | "link" | "menu") {
            return false;
        }
        let low = node.name.trim().to_ascii_lowercase();
        const HELD_ACCOUNT_OR_COMMIT: &[&str] = &[
            "sign out",
            "log out",
            "logout",
            "sign in",
            "switch account",
            "delete",
            "remove",
            "send",
            "post",
            "publish",
            "submit",
            "confirm",
            "buy",
            "pay",
            "checkout",
            "disconnect",
        ];
        if HELD_ACCOUNT_OR_COMMIT.iter().any(|kw| low.contains(kw)) {
            return false;
        }
        return true;
    }
    false
}

/// True when `step` can open, close, or switch the foreground window.
pub fn step_can_change_window(step: &PlannedStep) -> bool {
    match step.tool.as_str() {
        "open_app" | "open_url" | "open_path" | "focus_window" | "window_control"
        | "switch_tab" => true,
        "hotkey" | "press" | "key" => {
            let keys = step
                .args
                .get("keys")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_ascii_lowercase();
            matches!(
                keys.as_str(),
                "alt+tab" | "alt+f4" | "win" | "cmd+tab" | "ctrl+w" | "ctrl+t" | "cmd+w" | "cmd+t"
            )
        }
        _ => false,
    }
}

/// Freefall-style window-pinned stream guard: once a window-changing step executes,
/// downstream streamed UI steps must hold until a fresh observation confirms the destination.
#[derive(Debug, Default)]
pub struct WindowPinnedStreamGuard {
    pinned_hwnd: isize,
    awaiting_window_refresh: bool,
}

impl WindowPinnedStreamGuard {
    pub fn new(hwnd: isize) -> Self {
        Self {
            pinned_hwnd: hwnd,
            awaiting_window_refresh: false,
        }
    }

    pub fn note_dispatched(&mut self, step: &PlannedStep) {
        if step_can_change_window(step) {
            self.awaiting_window_refresh = true;
        }
    }

    pub fn on_fresh_observation(&mut self, new_hwnd: isize) {
        self.pinned_hwnd = new_hwnd;
        self.awaiting_window_refresh = false;
    }

    pub fn should_hold_stream_step(&self, step: &PlannedStep) -> bool {
        if !self.awaiting_window_refresh {
            return false;
        }
        !matches!(step.tool.as_str(), "inspect" | "screenshot" | "wait" | "done")
    }

    pub fn pinned_hwnd(&self) -> isize {
        self.pinned_hwnd
    }
}

/// Pre-evaluated speculative candidate for the first press of a task (Freefall `first_press.py`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FirstPressPrefetch {
    pub element_id: String,
    pub name: String,
    pub role: String,
    pub rect: Rect,
    pub is_consequential: bool,
    pub is_protected: bool,
}

const STOP_WORDS: &[&str] = &[
    "a", "an", "the", "to", "of", "in", "on", "for", "and", "or", "my", "this", "that", "it",
    "is", "be", "click", "press", "tap", "hit", "open", "please", "can", "you",
];

fn content_words(text: &str) -> HashSet<String> {
    text.split(|c: char| !c.is_alphanumeric())
        .map(|w| w.to_ascii_lowercase())
        .filter(|w| !w.is_empty() && !STOP_WORDS.contains(&w.as_str()))
        .collect()
}

/// Deterministically guesses the single pressable element whose name best matches `task`
/// so the execution gate can pre-compute its safety risk with 0 ms overhead while the model thinks.
/// Returns `None` if no control matches or if two controls tie for top score.
pub fn guess_first_press(task: &str, snap: &UiSnapshot) -> Option<FirstPressPrefetch> {
    let spoken = content_words(task);
    if spoken.is_empty() {
        return None;
    }
    let mut scored: Vec<(usize, &UiNode)> = snap
        .nodes
        .iter()
        .filter(|n| {
            n.is_enabled
                && !n.name.trim().is_empty()
                && matches!(
                    n.role.as_str(),
                    "btn" | "link" | "tab" | "menu" | "chk" | "rad" | "item"
                )
        })
        .take(32)
        .filter_map(|n| {
            let overlap = spoken.intersection(&content_words(&n.name)).count();
            (overlap > 0).then_some((overlap, n))
        })
        .collect();

    scored.sort_by(|a, b| b.0.cmp(&a.0));
    let (best_score, best) = *scored.first()?;
    if scored.get(1).is_some_and(|(second, _)| *second == best_score) {
        return None;
    }
    let args = serde_json::json!({ "id": best.id, "name": best.name });
    Some(FirstPressPrefetch {
        element_id: best.id.clone(),
        name: best.name.clone(),
        role: best.role.clone(),
        rect: best.rect,
        is_consequential: is_consequential_step("click", &args),
        is_protected: best.is_protected,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use buadive_uia::{UiAction, WindowInfo};
    use serde_json::json;

    fn mk_snap(nodes: Vec<UiNode>, title: &str) -> UiSnapshot {
        UiSnapshot {
            window: WindowInfo {
                hwnd: 42,
                title: title.into(),
                process_name: "app.exe".into(),
                ..Default::default()
            },
            nodes,
            ..Default::default()
        }
    }

    fn btn(id: &str, name: &str, layer: Option<UiLayer>) -> UiNode {
        UiNode {
            id: id.into(),
            role: "btn".into(),
            name: name.into(),
            actions: vec![UiAction::Invoke],
            is_enabled: true,
            layer,
            ..Default::default()
        }
    }

    #[test]
    fn postcondition_halts_on_unexpected_dialog_or_failed_expect_text() {
        let before = mk_snap(vec![btn("e1", "Save", None)], "Editor");
        let with_dialog = mk_snap(
            vec![btn("e1", "Save", None), btn("e2", "Overwrite?", Some(UiLayer::Dialog))],
            "Editor",
        );
        let step = PlannedStep {
            tool: "click".into(),
            args: json!({"id": "e1"}),
        };
        assert!(matches!(
            verify_step_postcondition(&step, Some(&before), &with_dialog, false),
            PlanStepVerdict::Halt { .. }
        ));

        let step_expect = PlannedStep {
            tool: "type_text".into(),
            args: json!({"id": "e1", "text": "Hello", "expect_text": "Saved!"}),
        };
        assert!(matches!(
            verify_step_postcondition(&step_expect, Some(&before), &before, true),
            PlanStepVerdict::Halt { .. }
        ));
        let after_ok = mk_snap(vec![btn("e1", "Saved!", None)], "Editor");
        assert_eq!(
            verify_step_postcondition(&step_expect, Some(&before), &after_ok, true),
            PlanStepVerdict::Continue
        );
    }

    #[test]
    fn quick_click_pipelines_safe_numbered_clicks_and_rejects_consequential_or_checked_steps() {
        let s1 = PlannedStep { tool: "click".into(), args: json!({"id": "e1", "name": "7"}) };
        let s2 = PlannedStep { tool: "click".into(), args: json!({"id": "e2", "name": "Plus"}) };
        let s_send = PlannedStep { tool: "click".into(), args: json!({"id": "e3", "name": "Send"}) };
        let s_checked = PlannedStep {
            tool: "click".into(),
            args: json!({"id": "e1", "expect_text": "7"}),
        };
        assert!(can_quick_click_next(&s1, &s2, None));
        assert!(!can_quick_click_next(&s1, &s_send, None));
        assert!(!can_quick_click_next(&s_checked, &s2, None));
    }

    #[test]
    fn window_pinned_stream_guard_holds_clicks_after_window_switch_until_refresh() {
        let mut guard = WindowPinnedStreamGuard::new(100);
        let open = PlannedStep { tool: "open_app".into(), args: json!({"app": "Calculator"}) };
        let click = PlannedStep { tool: "click".into(), args: json!({"id": "e1"}) };
        assert!(!guard.should_hold_stream_step(&click));
        guard.note_dispatched(&open);
        assert!(guard.should_hold_stream_step(&click));
        guard.on_fresh_observation(200);
        assert_eq!(guard.pinned_hwnd(), 200);
        assert!(!guard.should_hold_stream_step(&click));
    }

    #[test]
    fn guess_first_press_picks_unique_overlap_and_flags_risk() {
        let snap = mk_snap(
            vec![
                btn("e1", "Export Report", None),
                btn("e2", "Delete Draft", None),
                btn("e3", "Cancel", None),
            ],
            "Docs",
        );
        let export = guess_first_press("Click Export Report", &snap).unwrap();
        assert_eq!(export.element_id, "e1");
        assert!(!export.is_consequential);

        let del = guess_first_press("Delete the draft", &snap).unwrap();
        assert_eq!(del.element_id, "e2");
        assert!(del.is_consequential);

        // Tie returns None
        let tie_snap = mk_snap(vec![btn("e1", "Open File", None), btn("e2", "Open Folder", None)], "App");
        assert!(guess_first_press("Open", &tie_snap).is_none());
    }

    #[test]
    fn halts_batch_when_browser_downloads_popup_or_dropdown_appears_and_blocks_download_quick_click() {
        let mut before = mk_snap(vec![btn("e1", "Download PDF", None), btn("e2", "Download PDF", None)], "Tax Portal - Edge");
        before.window.process_name = if cfg!(target_os = "macos") {
            "Microsoft Edge"
        } else {
            "msedge.exe"
        }
        .into();

        // Download icon clicks must NEVER skip post-action observation via quick-click!
        let dl1 = PlannedStep { tool: "click".into(), args: json!({"id": "e1", "name": "Download PDF"}) };
        let dl2 = PlannedStep { tool: "click".into(), args: json!({"id": "e2", "name": "Download PDF"}) };
        assert!(is_download_or_popup_trigger(&dl1, Some(&before)));
        assert!(!can_quick_click_next(&dl1, &dl2, Some(&before)));

        // When Edge's Downloads flyout pops up mid-batch, halt remaining steps immediately!
        let mut after_dl = before.clone();
        after_dl.nodes.push(btn("e99", "Open file", None));
        assert!(has_browser_downloads_popup(&after_dl));
        assert!(matches!(
            verify_step_postcondition(&dl1, Some(&before), &after_dl, false),
            PlanStepVerdict::Halt { ref reason } if reason.contains("Downloads popup")
        ));

        // Opening a dropdown menu mid-batch also halts so the agent sees & scrolls live options
        let mut after_menu = before.clone();
        after_menu.nodes.push(btn("e50", "2022", Some(UiLayer::Menu)));
        assert!(matches!(
            verify_step_postcondition(&dl1, Some(&before), &after_menu, false),
            PlanStepVerdict::Halt { ref reason } if reason.contains("dropdown/menu")
        ));
    }
}
