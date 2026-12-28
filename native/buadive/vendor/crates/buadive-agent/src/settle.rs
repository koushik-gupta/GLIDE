//! Dive 3 Phase 2 adaptive change-driven settle detector.
//! Replaces static post-action sleeps with meaningful UIA delta checks that ignore
//! periodic ticking clocks, playback counters, and blinking cursors.

use buadive_uia::{UiNode, UiSnapshot};

/// Returns true when a UIA text/name value is purely a ticking clock or media timestamp
/// (e.g. `12:34`, `12:34:56`, `1:05 PM`, `04:19 / 12:00`), so settle watchers ignore it.
pub fn is_clock_like_text(s: &str) -> bool {
    let t = s.trim();
    if t.is_empty() || t.len() > 24 {
        return false;
    }
    let stripped = t
        .to_ascii_lowercase()
        .replace("am", "")
        .replace("pm", "")
        .replace('/', " ")
        .replace('-', " ");
    let parts: Vec<&str> = stripped.split_whitespace().collect();
    if parts.is_empty() {
        return false;
    }
    let mut saw_colon = false;
    for part in parts {
        if !part.contains(':') {
            return false;
        }
        saw_colon = true;
        let segs: Vec<&str> = part.split(':').collect();
        if !(2..=3).contains(&segs.len()) {
            return false;
        }
        if segs
            .iter()
            .any(|seg| seg.is_empty() || seg.len() > 2 || !seg.chars().all(|c| c.is_ascii_digit()))
        {
            return false;
        }
    }
    saw_colon
}

fn node_signature(n: &UiNode) -> Option<String> {
    let val = if n.is_protected {
        "[P]"
    } else {
        n.value.as_deref().unwrap_or("")
    };
    if !n.is_interactive() && is_clock_like_text(&n.name) && (val.is_empty() || is_clock_like_text(val)) {
        return None;
    }
    let filtered_val = if is_clock_like_text(val) { "" } else { val };
    Some(format!(
        "{}|{}|{}|{}|{}",
        n.role,
        n.name.trim(),
        filtered_val.trim(),
        n.state.as_deref().unwrap_or(""),
        n.has_focus as u8
    ))
}

/// Returns true when `curr` differs meaningfully from `prev` (window switch, added/removed
/// interactive controls, focus/state/value changes — ignoring pure ticking clock updates).
pub fn has_meaningful_ui_change(prev: &UiSnapshot, curr: &UiSnapshot) -> bool {
    if prev.window.hwnd != curr.window.hwnd || prev.window.title != curr.window.title {
        return true;
    }
    let prev_sigs: Vec<String> = prev.nodes.iter().filter_map(node_signature).collect();
    let curr_sigs: Vec<String> = curr.nodes.iter().filter_map(node_signature).collect();
    prev_sigs != curr_sigs
}

#[cfg(test)]
mod tests {
    use super::*;
    use buadive_uia::{UiAction, WindowInfo};

    #[test]
    fn clock_filter_ignores_timestamps_and_keeps_real_text() {
        for clk in ["12:34", "12:34:56", "1:05 PM", "04:19 / 12:00", "00:01"] {
            assert!(is_clock_like_text(clk), "expected clock: {clk}");
        }
        for real in ["Save", "Meeting at 3:00", "213x62", "Display is 42", "Error 404"] {
            assert!(!is_clock_like_text(real), "unexpected clock: {real}");
        }
    }

    #[test]
    fn meaningful_ui_change_ignores_clock_ticks_but_detects_real_updates() {
        let base = UiSnapshot {
            window: WindowInfo {
                hwnd: 1,
                title: "Player".into(),
                ..Default::default()
            },
            nodes: vec![
                UiNode {
                    id: "e1".into(),
                    role: "text".into(),
                    name: "01:23".into(),
                    ..Default::default()
                },
                UiNode {
                    id: "e2".into(),
                    role: "btn".into(),
                    name: "Pause".into(),
                    actions: vec![UiAction::Invoke],
                    is_enabled: true,
                    ..Default::default()
                },
            ],
            ..Default::default()
        };

        let mut clock_tick = base.clone();
        clock_tick.nodes[0].name = "01:24".into();
        assert!(!has_meaningful_ui_change(&base, &clock_tick));

        let mut real_change = base.clone();
        real_change.nodes[1].name = "Play".into();
        assert!(has_meaningful_ui_change(&base, &real_change));
    }
}
