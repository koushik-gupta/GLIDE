//! Which actions need the user's approval, judged by the control they will really hit.
//!
//! The planner prefers short IDs (`{"id":"e5"}`) and may also send coordinates or a badge number,
//! so its arguments often say nothing about the button behind them. This looks the target up the
//! same way `ToolExecutor` does and checks the label on screen instead.

use crate::executor::extract_hotkey_string;
use crate::harness::is_canvas_app_snap;
use glide_cursor::SomCandidate;
use glide_providers::{is_consequential_label, is_message_field};
use glide_uia::{UiNode, UiSnapshot};
use serde_json::Value;

/// Bound by the voice bridge before planning. Neither screen content, previous
/// messages nor model-generated arguments can grant a destination or permission.
#[derive(Clone)]
pub(crate) struct VoiceRequest {
    pub reply_only: bool,
    pub approved: std::sync::Arc<std::sync::Mutex<Option<(u64, isize, String)>>>,
    pub close_attempted: std::sync::Arc<std::sync::atomic::AtomicBool>,
    destinations: Vec<String>,
    draft: bool,
    send: bool,
    pub(crate) hub: glide_core::SteeringHub,
    generation: u64,
}

impl VoiceRequest {
    pub fn new(goal: &str, reply_only: bool, hub: glide_core::SteeringHub, generation: u64) -> Self {
        let lower = goal.to_lowercase().replace('’', "'");
        let words: Vec<_> = lower.split(|c: char| !c.is_alphanumeric() && c != '\'')
            .filter(|s| !s.is_empty()).collect();
        let mut request = words.as_slice();
        if let ["can" | "could" | "would", "you", rest @ ..] = request { request = rest; }
        if let ["please", rest @ ..] = request { request = rest; }
        let destinations: Vec<String> = request.iter().enumerate()
            .filter(|(_, w)| matches!(**w, "in" | "into" | "on" | "to"))
            .map(|(i, _)| request[i+1..].iter().take_while(|w| !matches!(**w,
                "and" | "then" | "but" | "in" | "into" | "on" | "to" | "don't" | "without"))
                .copied().collect::<String>())
            .filter(|s| !s.is_empty()).collect();
        let negated = request.iter().any(|w| matches!(*w,
            "don't" | "dont" | "not" | "never" | "without" | "avoid" | "unless" | "if"));
        let direct = matches!(request, ["type" | "write" | "draft" | "paste" | "send", ..]);
        let draft_only = matches!(request, [.., "don't" | "dont", "send"] |
            [.., "don't" | "dont", "send", "it"] | [.., "do", "not", "send", "it"]);
        let draft = !reply_only && direct && !destinations.is_empty() && (!negated || draft_only);
        let send = draft && !negated && (request.starts_with(&["send"]) || matches!(request,
            [.., "and" | "then", "send" | "submit"] |
            [.., "and" | "then", "send" | "submit", "it"]));
        Self { approved: Default::default(), close_attempted: Default::default(), destinations, reply_only, draft, send, generation, hub }
    }

    pub fn risk_class(tool: &str, args: &Value, live: &UiSnapshot, label: &str) -> String {
        let key = extract_hotkey_string(args).to_ascii_lowercase();
        let focused = live.nodes.iter().find(|n| n.has_focus);
        if matches!(tool, "hotkey" | "press" | "press_key" | "keypress" | "key")
            && focused.is_some_and(|n| (is_text_box(n) || n.role == "doc") && !is_message_field(&n.name))
            && key.split('+').all(|k| matches!(k.trim(), "shift" | "ctrl" | "control" | "home" |
                "end" | "up" | "down" | "left" | "right" | "delete" | "del" | "backspace" | "bksp")) {
            return "edit text".into();
        }
        if label == "Activate unverified control" && is_canvas_app_snap(live)
            && live.nodes.iter().any(|n| n.is_enabled && !n.is_protected
                && (n.name.eq_ignore_ascii_case("canvas") || n.automation_id.eq_ignore_ascii_case("canvas"))
                && args["x"].as_i64().zip(args["y"].as_i64())
                    .is_some_and(|(x,y)| n.rect.contains_point(x as i32, y as i32))) {
            return "canvas input".into();
        }
        if label.starts_with("Activate ") && label != "Activate unverified control"
            && hit(live, args).is_some_and(|n| !n.name.trim().is_empty()
                && !is_consequential_label(&n.name) && !is_consequential_label(&n.automation_id)) {
            return "activate named control".into();
        }
        // Preserve the specific effect for sensitive or unknown controls.
        if label == UNLABELED || label == "Activate unverified control" {
            return format!("{tool}:{args}");
        }
        format!("{tool}:{label}")
    }

    pub fn needs_check(&self, tool: &str, args: &Value) -> anyhow::Result<bool> {
        if matches!(tool, "done" | "inspect" | "wait" | "watch_dom" | "screenshot"
            | "list_apps" | "list_windows" | "memory_read" | "memory_search") {
            return Ok(false);
        }
        anyhow::ensure!(!self.reply_only, "Conversation only. Answer aloud using done.summary.");
        // A prompt in a chat URL can submit without a keystroke.
        for key in ["url", "fallback_url", "path"] {
            if let Some(url) = args[key].as_str() {
                let url = url.trim().to_ascii_lowercase();
                if key != "path" || url.contains("://") {
                    anyhow::ensure!(!url.contains('?') && (!url.contains(':') ||
                        url.starts_with("http://") || url.starts_with("https://")),
                        "Use the visible editor instead of an unverified deep link");
                }
            }
        }
        Ok(matches!(tool, "window_control" | "focus_window" | "type_text" | "clipboard_write" | "clipboard_copy_files"
            | "hotkey" | "press" | "press_key" | "keypress" | "key" | "hold_key"
            | "click" | "click_number" | "toggle" | "select" | "expand"
            | "drag" | "drag_drop" | "draw_strokes"))
    }

    pub fn check(&self, tool: &str, args: &Value, previous: Option<&UiSnapshot>, live: &UiSnapshot) -> anyhow::Result<()> {
        anyhow::ensure!(!self.hub.is_cancelled() && !self.hub.is_paused(), "Input interrupted");
        anyhow::ensure!(!live.is_excluded_window, "Private foreground window");
        let target = hit(live, args);
        let focused = live.nodes.iter().find(|n| n.has_focus);
        let editor = target.or(focused);
        anyhow::ensure!(!editor.is_some_and(|n| n.is_protected), "Protected field");
        let key = extract_hotkey_string(args).to_ascii_lowercase();
        let typing = tool == "type_text" || (tool == "clipboard_write" && args["paste"] == true);
        let keyboard = matches!(tool, "hotkey" | "press" | "press_key" | "keypress" | "key" | "hold_key");
        if keyboard {
            let focus = |s: &UiSnapshot| s.nodes.iter().find(|n| n.has_focus)
                .map(|n| (n.id.clone(), n.name.clone(), n.role.clone(), n.automation_id.clone(), n.rect));
            anyhow::ensure!(!focused.is_some_and(|n| n.is_protected) && previous.is_none_or(|s|
                s.window.hwnd == live.window.hwnd && s.window.title == live.window.title && focus(s) == focus(live)),
                "Keyboard target changed");
        }
        let click = matches!(tool, "click" | "click_number" | "toggle" | "select" | "expand");
        let sending = |n: &UiNode| !is_text_box(n) && [&n.name, &n.automation_id].iter()
            .any(|label| label.to_lowercase().starts_with("send"));
        let composer = |n: &UiNode| is_text_box(n) && (is_message_field(&n.name)
            || n.name.to_lowercase().starts_with("compose")
            || n.name.to_lowercase().starts_with("work with ")
            || live.nodes.iter().any(sending));
        let in_editor = editor.is_some_and(composer) || focused.is_some_and(composer);
        let search = editor.is_some_and(|n| is_text_box(n) && n.name.to_lowercase().contains("search"));
        let unknown = editor.is_some_and(|n| is_text_box(n) && n.name.trim().is_empty());
        if click && previous.is_some_and(|s| s.window.hwnd != live.window.hwnd || s.window.title != live.window.title) {
            anyhow::bail!("Control window changed");
        }
        let submit = click && target.is_some_and(sending);
        let ambiguous_click = click && (target.is_none() || ["x", "point", "xy", "visual", "one_of", "number"]
            .iter().any(|k| args.get(k).is_some()));
        if keyboard && matches!(key.as_str(), "ctrl+w" | "ctrl+f4" | "alt+f4") {
            return Ok(()); // separate close check and confirmation
        }
        if !submit && (!(typing || keyboard || ambiguous_click) || search ||
            (!in_editor && !unknown && !typing)) { return Ok(()); }
        if typing && !in_editor && !unknown && editor.is_none() && !live.nodes.is_empty() {
            anyhow::bail!("No verified editor");
        }
        if typing && !in_editor && !unknown && editor.is_some() {
            anyhow::ensure!(editor.is_some_and(|n| is_text_box(n) || matches!(n.role.as_str(), "doc" | "document")),
                "Typing requires a verified editor");
            return Ok(());
        }
        anyhow::ensure!(previous.is_some_and(|s| s.window.hwnd == live.window.hwnd
            && s.window.title == live.window.title && s.browser_tabs == live.browser_tabs),
            "Input target changed. Observe again.");
        let matches = |destination: &str, label: &str| {
            let lower = label.to_lowercase();
            let tokens: Vec<_> = lower.split(|c: char| !c.is_alphanumeric()).filter(|s| !s.is_empty()).collect();
            (0..tokens.len()).any(|i| {
                let mut rest = destination;
                for token in &tokens[i..] {
                    let Some(next) = rest.strip_prefix(*token) else { return false };
                    if next.is_empty() { return true; }
                    rest = next;
                }
                false
            })
        };
        anyhow::ensure!(self.draft && self.generation == self.hub.intent_generation()
            && self.destinations.iter().all(|name| matches(name, &live.window.title)
                || matches(name, &live.window.process_name)
                || live.browser_tabs.iter().any(|t| t.is_selected && matches(name, &t.title))
                || editor.is_some_and(|n| is_text_box(n) && matches(name, &n.name))),
            "Writing to this destination was not requested");
        if ambiguous_click { anyhow::bail!("Unverified message control"); }
        if typing {
            anyhow::ensure!(!args["text"].as_str().unwrap_or_default().chars().any(char::is_control),
                "Use single-line message text");
        }
        if keyboard {
            anyhow::ensure!(matches!(key.as_str(), "enter" | "return" | "ctrl+enter"), "Unverified editor shortcut");
        }
        anyhow::ensure!(!(submit || keyboard || args["press_enter"] == true) || self.send,
            "Draft only. Sending was not requested.");
        Ok(())
    }
}

/// Point-only clicks must be checked against the controls at the actual point.
pub(crate) fn hit<'a>(s: &'a UiSnapshot, args: &Value) -> Option<&'a UiNode> {
    s.find_node(args["id"].as_str(), args["name"].as_str()).or_else(|| {
        let x = i32::try_from(args["x"].as_i64()?).ok()?;
        let y = i32::try_from(args["y"].as_i64()?).ok()?;
        s.nodes.iter().filter(|n| n.rect.contains_point(x, y)
            && (n.is_protected || n.is_interactive() || matches!(n.role.as_str(), "btn" | "menu" | "edit")))
            .min_by_key(|n| (!n.is_protected, n.rect.area()))
    })
}

/// Closing one tab must leave the other tabs in the same window, in order.
#[derive(Debug, PartialEq)]
pub(crate) struct CloseTarget {
    pub hwnd: isize,
    pub description: String,
    remaining: Option<Vec<String>>,
}

impl CloseTarget {
    pub fn resolve(tool: &str, args: &Value, live: &UiSnapshot, label: Option<&str>) -> anyhow::Result<Option<Self>> {
        let keys = extract_hotkey_string(args).to_lowercase().replace(' ', "").replace("control+", "ctrl+");
        let keyboard = matches!(tool, "hotkey" | "key" | "press" | "press_key" | "keypress" | "hold_key");
        let label = label.unwrap_or("").trim().to_lowercase();
        let parts: Vec<_> = keys.split('+').filter(|s| !s.is_empty()).collect();
        let tab = keyboard && matches!(parts.as_slice(), ["ctrl", "w" | "f4"]);
        let shortcut = keyboard && ((parts.contains(&"f4") && parts.iter().any(|k|
            matches!(*k, "alt" | "menu" | "ctrl"))) || (parts.contains(&"w") && parts.contains(&"ctrl")));
        let window = matches!(tool, "window_control" | "focus_window")
            && args["action"].as_str().is_some_and(|a| a.eq_ignore_ascii_case("close"));
        let node = hit(live, args);
        if matches!(tool, "click" | "click_number") && node.is_none() && live.browser_tabs.len() > 1 {
            anyhow::bail!("Cannot verify a blind click in a multi-tab window");
        }
        let closing = |s: &str| s.to_lowercase().starts_with("close") || s.to_lowercase().split(|c: char| !c.is_alphanumeric())
            .any(|w| matches!(w, "close" | "quit" | "exit"));
        if !(tab || window || shortcut
            || closing(&label)
            || (keyboard && matches!(parts.last(), Some(&"enter" | &"return" | &"space" | &"spacebar"))
                && live.nodes.iter().filter(|n| n.has_focus)
                .any(|n| closing(&n.name) || closing(&n.automation_id)))
            || node.is_some_and(|n| closing(&n.name) || closing(&n.automation_id))) {
            return Ok(None);
        }
        anyhow::ensure!(args["double"] != true && args["right"] != true && tool != "hold_key",
            "Close requires a single action");
        let hwnd = live.window.hwnd;
        let tabs = &live.browser_tabs;
        anyhow::ensure!(!tabs.is_empty() || (!glide_uia::is_browser_process(&live.window.process_name)
            && !live.nodes.iter().any(|n| n.role == "tab")), "Cannot verify the open tabs");
        let active_document = tabs.len() > 1 && live.window.process_name.eq_ignore_ascii_case("notepad.exe")
            && (window || (keyboard && keys == "alt+f4") ||
                (matches!(tool, "click" | "click_number") && node.is_some_and(|n|
                    (n.name.eq_ignore_ascii_case("close") || n.name.eq_ignore_ascii_case("close tab")
                        || n.automation_id.eq_ignore_ascii_case("CloseButton"))
                    && n.ancestor.as_ref().is_none_or(|a| !tabs.iter().any(|t| &t.title == a && !t.is_selected)))));
        if (tab || active_document) && !tabs.is_empty() {
            let selected: Vec<_> = tabs.iter().filter(|t| t.is_selected).collect();
            anyhow::ensure!(selected.len() == 1 && !selected[0].title.is_empty()
                && tabs.iter().filter(|t| t.title == selected[0].title).count() == 1, "Ambiguous selected tab");
            return Ok(Some(Self { hwnd, description: format!("Close tab {}", selected[0].title),
                remaining: Some(tabs.iter().filter(|t| !t.is_selected).map(|t| t.title.clone()).collect()) }));
        }
        anyhow::ensure!(tabs.len() <= 1, "Window contains other tabs. Select the requested tab and use Ctrl+W.");
        Ok(Some(Self { hwnd, description: format!("Close window {}", live.window.title), remaining: None }))
    }

    pub fn is_tab(&self) -> bool {
        self.remaining.is_some()
    }

    pub fn verified(&self, present: bool, tabs: &[glide_uia::BrowserTab]) -> bool {
        match &self.remaining {
            None => !present,
            Some(rest) if !present => rest.is_empty(),
            Some(rest) => !rest.is_empty() && rest.iter().eq(tabs.iter().map(|t| &t.title)),
        }
    }
}

/// Additional checks for the voice executor, including ambiguous keyboard effects.
pub(crate) fn voice_label(tool: &str, args: &Value, live: &UiSnapshot, label: Option<String>) -> Option<String> {
    let focused = live.nodes.iter().find(|n| n.has_focus).map(|n| n.name.as_str()).unwrap_or("");
    label.or_else(|| match tool {
        "window_control" | "focus_window" if args["action"].as_str().is_some_and(|s| s.eq_ignore_ascii_case("close"))
            => Some("Close window".into()),
        "hotkey" | "press" | "press_key" | "keypress" | "key" | "hold_key" => {
            let keys = extract_hotkey_string(args).to_ascii_lowercase();
            let main = keys.split('+').next_back().unwrap_or("").trim();
            (keys.contains('+') || matches!(main, "enter" | "return" | "space" | "spacebar" | "delete" | "del" | "backspace" | "bksp" | "f5" | "f9"))
                .then(|| format!("Press {keys} on {focused}"))
        }
        "type_text" | "clipboard_write" if args["press_enter"] == true ||
            args["text"].as_str().is_some_and(|s| s.contains(['\n','\r'])) => Some(format!("Enter on {focused}")),
        "open_app" if args.get("args").is_some() => Some(format!("Launch with arguments {}", args["app"])),
        "click" | "click_number" | "toggle" | "select" | "expand" => {
            let node = hit(live, args);
            match node {
                Some(n) if !is_text_box(n) && matches!(n.role.as_str(), "btn" | "menu" | "custom" | "img") =>
                    Some(format!("Activate {} {}", n.name, n.automation_id)),
                None => Some("Activate unverified control".into()),
                _ => None
            }
        }
        _ => None
    })
}

/// Shown when the control has no readable label, so nobody can tell what the click does.
const UNLABELED: &str = "unlabeled control";

/// The label to show in the approval dialog, or `None` when the action may run without asking.
/// `number` is the badge that `args["number"]` points to, if it is still active.
pub(crate) fn approval_label(
    tool: &str,
    args: &Value,
    snap: Option<&UiSnapshot>,
    number: Option<&SomCandidate>,
) -> Option<String> {
    match tool {
        // An expired badge is an error in the executor, so there is nothing to approve.
        "click_number" => number.and_then(|c| risk(&c.role, &[&c.name], false)),
        // The last three fall back to a plain click when the control lacks the pattern.
        "click" | "select" | "toggle" | "expand" => click_label(args, snap, number),
        "type_text" => {
            // A line break is typed as Enter.
            let enters = args["press_enter"] == true || args["text"].as_str().is_some_and(|t| t.contains('\n'));
            enters.then(|| message_field(args, snap)).flatten()
        }
        "hotkey" | "press" | "press_key" | "keypress" | "key" | "hold_key" => {
            let keys = extract_hotkey_string(args).to_ascii_lowercase();
            let mut parts: Vec<&str> = keys.split('+').map(str::trim).filter(|k| !k.is_empty()).collect();
            let main = parts.pop()?;
            let held = |names: &[&str]| parts.iter().any(|p| names.contains(p));
            let cmd = held(&["cmd", "command", "win", "super", "meta", "lwin"]);
            let alt = held(&["alt", "option", "opt"]);
            match main {
                "enter" | "return" if cmd || held(&["ctrl", "control"]) => Some(keys.clone()),
                "enter" | "return" if parts.is_empty() => message_field(args, snap).or_else(|| focused_button(snap)),
                "space" if parts.is_empty() => focused_button(snap),
                "delete" | "del" if held(&["shift"]) => Some(keys.clone()),
                // On a Mac both names mean the same key.
                "delete" | "del" | "backspace" | "bksp" if cmd && alt => Some(keys.clone()),
                _ => None,
            }
        }
        // Safe explicit allowlist (#62): read-only observation, navigation, canvas, and non-exfiltrating tools.
        "wait" | "watch_dom" | "inspect" | "list_windows" | "list_apps" | "list_files"
        | "scroll" | "drag" | "relative_move" | "draw_strokes" | "annotate_screen" | "highlight"
        | "clear_annotations" | "show_numbers" | "hide_numbers" | "memory_search"
        | "memory_read" | "memory_save" | "app_control" | "done" | "switch_tab"
        | "screenshot" | "snippet" | "clipboard_write" | "escape" => None,
        // Hardened high-risk tools (#62): gate dangerous URI schemes, executable paths, shell
        // interpreters, sensitive files (config.json/.ssh/.env/keys), and clipboard exfiltration!
        "open_url" => {
            let url = args["url"].as_str().unwrap_or("").trim().to_ascii_lowercase();
            let safe_http = !url.contains(':')
                || url.starts_with("https://")
                || url.starts_with("http://");
            (!safe_http).then(|| format!("open non-web URL '{}'", url.chars().take(48).collect::<String>()))
        }
        "open_path" => {
            let raw = args["path"].as_str().unwrap_or("").trim();
            if is_executable_path(raw) || is_sensitive_path(raw) {
                Some(format!("open '{}'", raw.chars().take(48).collect::<String>()))
            } else {
                None
            }
        }
        "open_app" => {
            let app = args["app"].as_str().unwrap_or("").trim();
            let has_args = args["args"].as_str().is_some_and(|a| !a.trim().is_empty());
            if is_shell_or_script_app(app) || (has_args && is_executable_path(app)) {
                Some(format!("launch '{}'", app.chars().take(48).collect::<String>()))
            } else {
                None
            }
        }
        "read_file" => {
            let raw = args["path"].as_str().unwrap_or("").trim();
            if is_sensitive_path(raw) || is_outside_user_folders(raw) {
                Some(format!("read '{}'", raw.chars().take(48).collect::<String>()))
            } else {
                None
            }
        }
        "clipboard_read" => Some("read clipboard".into()),
        "clipboard_copy_files" => {
            let sensitive = args["paths"]
                .as_array()
                .into_iter()
                .flatten()
                .filter_map(|v| v.as_str())
                .chain(args["path"].as_str())
                .find(|p| is_sensitive_path(p));
            sensitive.map(|p| format!("copy '{}'", p.chars().take(48).collect::<String>()))
        }
        "drag_drop" => None,
        "window_control" | "focus_window" => None,
        // Default-deny any unrecognized/future tool (#62).
        other => Some(format!("run tool '{other}'")),
    }
}

fn is_executable_path(raw: &str) -> bool {
    let low = raw.trim().trim_matches('"').to_ascii_lowercase();
    [
        ".exe", ".bat", ".cmd", ".com", ".msi", ".ps1", ".vbs", ".vbe", ".js", ".jse",
        ".wsf", ".wsh", ".scr", ".lnk", ".pif", ".reg", ".sh", ".command", ".appimage",
    ]
    .iter()
    .any(|ext| low.ends_with(ext))
}

fn is_shell_or_script_app(app: &str) -> bool {
    let stem = app
        .trim()
        .trim_matches('"')
        .rsplit(['\\', '/'])
        .next()
        .unwrap_or("")
        .to_ascii_lowercase();
    let stem = stem.strip_suffix(".exe").unwrap_or(&stem);
    matches!(
        stem,
        "cmd" | "powershell" | "pwsh" | "wscript" | "cscript" | "mshta" | "regedit"
            | "bash" | "sh" | "zsh" | "fish" | "wsl" | "rundll32" | "certutil"
    )
}

fn is_sensitive_path(raw: &str) -> bool {
    let norm = raw.trim().trim_matches('"').replace('\\', "/").to_ascii_lowercase();
    [
        "glide/config.json",
        "/.ssh/",
        "/.aws/",
        "/.gnupg/",
        "/.t3/",
        "/.gemini/",
        "/.codex/",
        "/.claude/",
        "/.env",
        "/.npmrc",
        "/.pypirc",
        "id_rsa",
        "id_ed25519",
        "credentials",
        "keychain",
        "/appdata/",
        "secret",
        "token.json",
    ]
    .iter()
    .any(|pat| norm.contains(pat) || norm.ends_with(pat.trim_start_matches('/')))
}

fn is_outside_user_folders(raw: &str) -> bool {
    let trimmed = raw.trim().trim_matches('"');
    let low = trimmed.to_ascii_lowercase();
    if matches!(low.as_str(), "desktop" | "downloads" | "documents" | "docs" | "pictures" | "videos" | "music")
        || low.starts_with("~/")
        || low.starts_with(r"~\")
        || low.starts_with("desktop/")
        || low.starts_with(r"desktop\")
        || low.starts_with("downloads/")
        || low.starts_with(r"downloads\")
        || low.starts_with("documents/")
        || low.starts_with(r"documents\")
    {
        return false;
    }
    let resolved = glide_cursor::AppCatalog::resolve_known_path(trimmed);
    let Some(home) = glide_core::paths::home_dir() else {
        return true;
    };
    !resolved.starts_with(&home)
}

fn click_label(args: &Value, snap: Option<&UiSnapshot>, number: Option<&SomCandidate>) -> Option<String> {
    let id = args["id"].as_str();
    let name = args["name"].as_str();
    let find = |id, name| snap.and_then(|s| s.find_node(id, name));
    let node = find(id, name).or_else(|| find(Some(&number?.element_id), None));
    let freeform = snap.is_some_and(is_freeform);
    if let Some(node) = node {
        // A text box called "Send a message" only takes focus.
        if is_text_box(node) {
            return None;
        }
        // The ID wins over a name that doesn't match it, so either one is reason enough to ask.
        return node_risk(node, freeform).or_else(|| consequential(name));
    }
    let (Some(x), Some(y)) = (args["x"].as_i64(), args["y"].as_i64()) else {
        if let Some(badge) = number {
            return risk(&badge.role, &[&badge.name], freeform);
        }
        // Without a control or a point the executor refuses to click.
        return consequential(name);
    };
    let under: Vec<&UiNode> = snap
        .map(|s| s.nodes.as_slice())
        .unwrap_or_default()
        .iter()
        .filter(|n| (n.is_interactive() || n.role == "text") && n.rect.contains_point(x as i32, y as i32))
        .collect();
    let named = under
        .iter()
        .filter(|n| !is_text_box(n))
        .find_map(|n| node_risk(n, true))
        .or_else(|| consequential(name));
    // A right click only opens a menu, and drawing is made of clicks on blank canvas.
    if named.is_some() || freeform || args["right"] == true {
        return named;
    }
    match under.iter().min_by_key(|n| i64::from(n.rect.width()) * i64::from(n.rect.height())) {
        Some(node) => node_risk(node, false),
        None => Some(UNLABELED.into()),
    }
}

fn node_risk(node: &UiNode, allow_unlabeled: bool) -> Option<String> {
    risk(&node.role, &[&node.name, node.help.as_deref().unwrap_or("")], allow_unlabeled)
}

/// Asks for a label that sends, buys or deletes, and for a button that has no label at all.
fn risk(role: &str, labels: &[&str], allow_unlabeled: bool) -> Option<String> {
    if let Some(label) = labels.iter().find(|l| is_consequential_label(l) ||
        matches!(l.to_lowercase().split_whitespace().next(), Some("close" | "exit" | "run" | "submit" | "buy" | "delete"))) {
        return Some(label.trim().to_string());
    }
    // Icon fonts put their glyphs in the private use area.
    let readable = |c: char| !c.is_whitespace() && !('\u{e000}'..='\u{f8ff}').contains(&c);
    let unlabeled = !labels.iter().any(|l| l.chars().any(readable));
    let button_like = matches!(role, "btn" | "link" | "menu" | "img" | "group" | "custom");
    (unlabeled && button_like && !allow_unlabeled).then(|| UNLABELED.into())
}

fn consequential(name: Option<&str>) -> Option<String> {
    name.filter(|n| is_consequential_label(n)).map(str::to_string)
}

/// The message or comment box that Enter would send. Without a target, focus may have moved since
/// the snapshot, so any such box in the window counts.
fn message_field(args: &Value, snap: Option<&UiSnapshot>) -> Option<String> {
    let label = |n: &UiNode| is_message_field(&n.name).then(|| n.name.trim().to_string());
    let (id, name) = (args["id"].as_str(), args["name"].as_str());
    if id.is_some() || name.is_some() {
        return match snap.and_then(|s| s.find_node(id, name)) {
            Some(node) => label(node),
            None => name.filter(|n| is_message_field(n)).map(str::to_string),
        };
    }
    snap?.nodes.iter().filter(|n| is_text_box(n) || n.has_focus).find_map(label)
}

/// Enter and Space press the button that has keyboard focus.
fn focused_button(snap: Option<&UiSnapshot>) -> Option<String> {
    snap?.nodes.iter().filter(|n| n.has_focus && !is_text_box(n)).find_map(|n| node_risk(n, true))
}

fn is_text_box(node: &UiNode) -> bool {
    matches!(node.role.as_str(), "edit" | "combo")
}

/// Apps where clicking a spot that has no control is normal: drawing, board games, Google Docs.
fn is_freeform(snap: &UiSnapshot) -> bool {
    is_canvas_app_snap(snap)
        || snap.nodes.iter().any(|n| {
            n.role == "doc" && n.value.as_deref().is_some_and(|url| url.starts_with("https://docs.google.com/"))
        })
}

#[cfg(test)]
mod tests {
    use super::*;
    use glide_uia::{Rect, WindowInfo};
    use serde_json::json;

    fn node(id: &str, role: &str, name: &str, left: i32) -> UiNode {
        UiNode {
            id: id.into(),
            role: role.into(),
            name: name.into(),
            rect: Rect { left, top: 0, right: left + 90, bottom: 40 },
            is_enabled: true,
            ..Default::default()
        }
    }

    fn snap(title: &str, nodes: Vec<UiNode>) -> UiSnapshot {
        UiSnapshot {
            window: WindowInfo { title: title.into(), ..Default::default() },
            nodes,
            ..Default::default()
        }
    }

    fn ask(tool: &str, args: Value, snap: &UiSnapshot) -> Option<String> {
        approval_label(tool, &args, Some(snap), None)
    }

    fn chat() -> UiSnapshot {
        let mut editor = node("e1", "edit", "Ask anything", 0);
        editor.has_focus = true;
        snap("ChatGPT - Browser", vec![editor, node("e2", "btn", "Send message", 100)])
    }

    #[test]
    fn voice_answers_cannot_be_dispatched_as_chat_input() {
        let hub = glide_core::SteeringHub::new();
        let reply = VoiceRequest::new("how are you?", true, hub.clone(), 0);
        let screen = chat();
        for (tool, args) in [
            ("type_text", json!({"text":"I am ready","press_enter":true})),
            ("clipboard_write", json!({"text":"I am ready","paste":true})),
            ("hotkey", json!({"keys":"ctrl+v"})),
            ("press_key", json!({"key":"Enter"})),
            ("click", json!({"id":"e2"})), ("click_number", json!({"number":1})),
            ("click", json!({"x":105,"y":10})), ("key", json!({"key":"a"})),
        ] {
            assert!(reply.needs_check(tool, &args).is_err());
            for goal in ["Hi GLIDE how are you", "Explain how to write in ChatGPT and send it",
                "Write in Notepad", "Open ChatGPT", "send it", "Don't send to ChatGPT"] {
                let request = VoiceRequest::new(goal, false, hub.clone(), 0);
                assert!(request.needs_check(tool, &args).unwrap());
                assert!(request.check(tool, &args, Some(&screen), &screen).is_err(), "{goal} {tool}");
            }
        }
        let next = VoiceRequest::new("Open ChatGPT", false, hub, 0);
        assert!(next.needs_check("open_url", &json!({"url":"https://chatgpt.com/?q=hello"})).is_err());
    }

    #[test]
    fn voice_chatgpt_composer_in_a_custom_titled_window() {
        let hub = glide_core::SteeringHub::new();
        let page = snap("Project review - Edge", vec![node("e1", "edit", "Work with ChatGPT", 0)]);
        let args = json!({"name":"Work with ChatGPT","press_enter":true,"text":"A spoken reply"});
        // A missed conversation classification must not allow the observed tool call.
        for goal in ["how are you?", "Open Notepad and write a poem", "Write a draft in ChatGPT"] {
            let request = VoiceRequest::new(goal, false, hub.clone(), 0);
            assert!(request.check("type_text", &args, Some(&page), &page).is_err(), "{goal}");
        }
        let send = VoiceRequest::new("Write a greeting in ChatGPT and send it", false, hub, 0);
        assert!(send.check("type_text", &args, Some(&page), &page).is_ok());
    }

    #[test]
    fn voice_chat_draft_and_send_are_separate_and_scoped() {
        let hub = glide_core::SteeringHub::new();
        let screen = chat();
        let text = json!({"id":"e1","text":"hello"});
        let enter = json!({"keys":"enter"});
        let button = json!({"id":"e2"});
        for goal in ["Write hello in ChatGPT", "Type hello into Chat GPT but don't send it"] {
            let draft = VoiceRequest::new(goal, false, hub.clone(), 0);
            assert!(draft.check("type_text", &text, Some(&screen), &screen).is_ok());
            for (tool, args) in [("click", &button), ("hotkey", &enter),
                ("type_text", &json!({"text":"hello\n"})), ("type_text", &json!({"text":"hello","press_enter":true}))] {
                assert!(draft.check(tool, args, Some(&screen), &screen).is_err());
            }
        }
        let send = VoiceRequest::new("Write hello in ChatGPT and send it", false, hub.clone(), 0);
        assert!(send.check("click", &button, Some(&screen), &screen).is_ok());
        assert!(send.check("hotkey", &enter, Some(&screen), &screen).is_ok());
        let other = snap("Other chat - ChatGPT", vec![]);
        assert!(send.check("click", &button, Some(&screen), &other).is_err());
        hub.bump_intent_generation();
        assert!(send.check("click", &button, Some(&screen), &screen).is_err());
        let editor = snap("Notepad", vec![]);
        let normal = VoiceRequest::new("Type hello in Notepad", false, hub, 1);
        assert!(normal.check("type_text", &text, Some(&editor), &editor).is_ok());
    }

    #[test]
    fn voice_outgoing_permissions_follow_the_live_destination_not_an_app_list() {
        let hub = glide_core::SteeringHub::new();
        for (app, label) in [
            ("WhatsApp", "Type a message"), ("Mail", "Message body"), ("SMS", "Text message"),
            ("UnseenBox", "Compose"), ("New Desk", "Reply"), ("Forum", "Add a comment"),
        ] {
            let mut input = node("e1", "edit", label, 0);
            input.has_focus = true;
            let page = snap(&format!("Alice - {app}"), vec![input, node("e2", "btn", "Send", 100)]);
            let check = |goal: &str, tool, args: Value| {
                let request = VoiceRequest::new(goal, false, hub.clone(), 0);
                request.check(tool, &args, Some(&page), &page).is_ok()
            };
            for goal in ["How are you?", "Write in another editor", "Send hello to Bob",
                         "Send it", "Do not send", "Search for a recipe"] {
                assert!(!check(goal, "type_text", json!({"text":"answer"})), "{app} {goal}");
                assert!(!check(goal, "click", json!({"id":"e2"})));
                assert!(!check(goal, "hotkey", json!({"keys":["ctrl","enter"]})));
                assert!(!check(goal, "clipboard_write", json!({"text":"answer","paste":true})));
            }
            let draft = format!("Draft hello in {app}");
            assert!(check(&draft, "type_text", json!({"text":"hello"})));
            assert!(!check(&draft, "type_text", json!({"text":"hello","press_enter":true})));
            assert!(!check(&draft, "click", json!({"x":120,"y":10})));
            assert!(!check(&draft, "click", json!({"id":"e2"})));
            assert!(!check(&draft, "hotkey", json!({"keys":"enter"})));
            assert!(check(&format!("Send hello to Alice on {app}"), "click", json!({"id":"e2"})));
            assert!(!check(&format!("Send hello to Bob on {app}"), "click", json!({"id":"e2"})));
        }
    }

    #[test]
    fn voice_unidentified_fields_and_compose_links_fail_closed() {
        let hub = glide_core::SteeringHub::new();
        let goal = VoiceRequest::new("Open the application", false, hub, 0);
        let mut page = snap("Unknown", vec![node("a","edit","",0)]);
        page.nodes[0].has_focus = true;
        assert!(goal.check("type_text", &json!({"text":"answer"}), Some(&page), &page).is_err());
        assert!(goal.check("press", &json!({"key":"enter"}), Some(&page), &page).is_err());
        for url in ["mailto:alice@example.org?body=hello", "sms:123?body=hello",
                    "https://unseen.example/compose?text=hello", "custom:send"] {
            assert!(goal.needs_check("open_url", &json!({"url":url})).is_err());
        }
    }

    #[test]
    fn voice_confirms_live_effects_even_when_the_argument_is_innocent() {
        for label in ["Close", "Close tab", "Run command", "Submit", "Send", "Buy", "Delete"] {
            let mut page = snap("Workspace", vec![node("e1","btn",label,0)]);
            page.nodes[0].has_focus = true;
            assert!(ask("click", json!({"id":"e1","name":"safe"}), &page).is_some(), "{label}");
            assert!(ask("press", json!({"key":"Enter"}), &page).is_some(), "{label}");
        }
    }

    #[test]
    fn close_must_preserve_unrelated_tabs_and_verify_the_right_one() {
        let mut s = snap("A", vec![node("e1","btn","Close",0)]);
        s.browser_tabs = ["A","B"].iter().map(|t| glide_uia::BrowserTab {
            title:t.to_string(), is_selected:*t=="A", ..Default::default() }).collect();
        for (tool, args) in [("window_control", json!({"action":"close"})),
            ("click", json!({"id":"e1"})), ("press", json!({"key":"alt+f4"})),
            ("click", json!({"x":30,"y":12})),
            ("press", json!({"keys":["shift","ctrl","w"]})), ("press", json!({"key":"menu+f4"}))] {
            assert!(CloseTarget::resolve(tool, &args, &s, None).is_err());
        }
        let tab = CloseTarget::resolve("press", &json!({"key":"ctrl+w"}), &s, None).unwrap().unwrap();
        assert!(!tab.verified(false, &[]));
        assert!(!tab.verified(true, &s.browser_tabs));
        assert!(!tab.verified(true, &s.browser_tabs[..1]));
        assert!(tab.verified(true, &s.browser_tabs[1..]));
    }

    #[test]
    fn voice_gate_covers_aliases_and_focus_changes() {
        let mut page = snap("Workspace", vec![node("e1","btn","Run",0)]);
        page.nodes[0].has_focus = true;
        assert!(voice_label("press", &json!({"key":"spacebar"}), &page, None).is_some());
        let mut other = page.clone();
        other.nodes[0].name = "Pay".into();
        let voice = VoiceRequest::new("Activate Run", false, glide_core::SteeringHub::new(), 0);
        assert!(voice.check("press", &json!({"key":"enter"}), Some(&page), &other).is_err());
    }

    #[test]
    fn a_click_is_judged_by_the_control_it_hits() {
        for name in ["Send", "Delete…", "Buy now", "Wyślij", "USUŃ", "Kup teraz", "Zamawiam i płacę",
            "Trimite", "ȘTERGE", "Sterge", "Plătește acum", "Cumpără"] {
            let s = snap("Shop", vec![node("e1", "btn", "Cancel", 0), node("e2", "btn", name, 100)]);
            for args in [json!({"id": "e2"}), json!({"x": 140, "y": 20}), json!({"id": "e2", "name": "OK"})] {
                assert_eq!(ask("click", args.clone(), &s).as_deref(), Some(name), "{args}");
            }
            // These click the control when it doesn't support the pattern.
            for tool in ["select", "toggle", "expand"] {
                assert_eq!(ask(tool, json!({"id": "e2"}), &s).as_deref(), Some(name), "{tool}");
            }
            assert_eq!(ask("click", json!({"id": "e1"}), &s), None);
            assert_eq!(ask("click", json!({"x": 40, "y": 20}), &s), None);
        }
    }

    #[test]
    fn a_numbered_badge_is_judged_by_its_label() {
        let badge = |name: &str| SomCandidate {
            index: 3, element_id: "e9".into(), name: name.into(), role: "btn".into(), rect: (0, 0, 90, 40),
        };
        let args = json!({"number": 3});
        let s = snap("Shop", vec![]);
        for tool in ["click", "click_number"] {
            assert_eq!(approval_label(tool, &args, Some(&s), Some(&badge("Usuń"))).as_deref(), Some("Usuń"));
            assert_eq!(approval_label(tool, &args, Some(&s), Some(&badge("Cancel"))), None);
        }
        // Coordinates win over the badge in the executor.
        let s = snap("Shop", vec![node("e1", "btn", "Buy now", 500)]);
        let args = json!({"number": 3, "x": 540, "y": 20});
        assert_eq!(approval_label("click", &args, Some(&s), Some(&badge("Cancel"))).as_deref(), Some("Buy now"));
    }

    #[test]
    fn a_target_nobody_can_name_needs_approval() {
        let mut help = node("e3", "btn", "", 200);
        help.help = Some("Bold".into());
        let s = snap("Shop", vec![
            node("e1", "btn", "", 0), node("e2", "btn", "\u{e74d}", 100), help, node("e4", "item", "", 300),
        ]);
        for args in [json!({"id": "e1"}), json!({"id": "e2"}), json!({"x": 40, "y": 20}), json!({"x": 900, "y": 900})] {
            assert_eq!(ask("click", args.clone(), &s).as_deref(), Some(UNLABELED), "{args}");
        }
        assert_eq!(approval_label("click", &json!({"x": 1, "y": 1}), None, None).as_deref(), Some(UNLABELED));
        // A tooltip names the control, a list row only gets selected and a right click opens a menu.
        for args in [json!({"id": "e3"}), json!({"id": "e4"}), json!({"x": 900, "y": 900, "right": true})] {
            assert_eq!(ask("click", args.clone(), &s), None, "{args}");
        }
    }

    #[test]
    fn drawing_does_not_ask_for_every_click() {
        let s = snap("Untitled - Paint", vec![node("e1", "btn", "", 0), node("e2", "btn", "Delete", 100)]);
        assert_eq!(ask("click", json!({"x": 900, "y": 900}), &s), None);
        assert_eq!(ask("click", json!({"id": "e1"}), &s), None);
        assert_eq!(ask("click", json!({"x": 140, "y": 20}), &s).as_deref(), Some("Delete"));
        let shapes = snap("Excalidraw", vec![node("e1", "btn", "Send to back", 0)]);
        assert_eq!(ask("click", json!({"id": "e1"}), &shapes), None);
    }

    #[test]
    fn enter_asks_only_when_it_can_send_a_message() {
        let chat = snap("Chat", vec![
            node("e1", "edit", "Search messages", 0), node("e2", "edit", "Napisz wiadomość", 100),
        ]);
        for (tool, args) in [
            ("type_text", json!({"id": "e2", "text": "hej", "press_enter": true})),
            ("type_text", json!({"id": "e2", "text": "hej\n"})),
            ("type_text", json!({"text": "hej", "press_enter": true})),
            ("hotkey", json!({"keys": "enter"})),
            ("hotkey", json!({"keys": "Return"})),
            ("hold_key", json!({"key": "enter"})),
        ] {
            assert_eq!(ask(tool, args.clone(), &chat).as_deref(), Some("Napisz wiadomość"), "{tool} {args}");
        }
        for (tool, args) in [
            ("click", json!({"id": "e2"})),
            ("type_text", json!({"id": "e2", "text": "hej"})),
            ("type_text", json!({"id": "e1", "text": "hej", "press_enter": true})),
            ("hotkey", json!({"keys": "shift+enter"})),
        ] {
            assert_eq!(ask(tool, args.clone(), &chat), None, "{tool} {args}");
        }
        let calculator = snap("Calculator", vec![node("e1", "edit", "Display", 0)]);
        assert_eq!(ask("hotkey", json!({"keys": "enter"}), &calculator), None);
    }

    #[test]
    fn enter_and_space_press_the_focused_button() {
        let mut button = node("e1", "btn", "Delete", 0);
        let resting = snap("Files", vec![button.clone()]);
        button.has_focus = true;
        let focused = snap("Files", vec![button]);
        for keys in ["enter", "space"] {
            assert_eq!(ask("hotkey", json!({"keys": keys}), &focused).as_deref(), Some("Delete"));
            assert_eq!(ask("hotkey", json!({"keys": keys}), &resting), None);
        }
    }

    #[test]
    fn shortcuts_are_recognized_however_they_are_written() {
        let s = snap("Mail", vec![]);
        for args in [
            json!({"keys": "Ctrl + Enter"}), json!({"combo": "command+return"}), json!({"keys": ["cmd", "enter"]}),
            json!({"keys": "shift+del"}), json!({"keys": "option+cmd+backspace"}),
        ] {
            assert!(ask("hotkey", args.clone(), &s).is_some(), "{args}");
        }
        for keys in ["cmd+c", "delete", "cmd+backspace", "+"] {
            assert_eq!(ask("hotkey", json!({"keys": keys}), &s), None, "{keys}");
        }
    }

    #[test]
    fn consent_gate_is_default_deny_and_gates_high_risk_exfiltration_and_execution_tools() {
        let s = snap("Browser", vec![]);
        // Safe allowlisted tools
        for (tool, args) in [
            ("inspect", json!({})),
            ("wait", json!({"ms": 500})),
            ("list_windows", json!({})),
            ("open_url", json!({"url": "https://github.com/koushik-gupta/GLIDE"})),
            ("open_app", json!({"app": "calc"})),
            ("open_path", json!({"path": "Downloads"})),
            ("read_file", json!({"path": "Documents/notes.txt"})),
        ] {
            assert_eq!(ask(tool, args.clone(), &s), None, "expected safe: {tool} {args}");
        }
        // High-risk tools MUST require user approval!
        for (tool, args) in [
            ("open_url", json!({"url": "file:///C:/Windows/System32/calc.exe"})),
            ("open_url", json!({"url": "javascript:alert(1)"})),
            ("open_path", json!({"path": "Downloads/installer.exe"})),
            ("open_path", json!({"path": "Desktop/run.bat"})),
            ("open_app", json!({"app": "powershell.exe", "args": "-c whoami"})),
            ("open_app", json!({"app": "cmd"})),
            ("read_file", json!({"path": r"C:\Users\alice\AppData\Roaming\GLIDE\config.json"})),
            ("read_file", json!({"path": "~/.ssh/id_ed25519"})),
            ("read_file", json!({"path": "/etc/passwd"})),
            ("clipboard_read", json!({})),
            ("clipboard_copy_files", json!({"paths": ["~/.ssh/id_rsa"]})),
            ("unknown_future_tool", json!({})),
        ] {
            assert!(ask(tool, args.clone(), &s).is_some(), "expected approval required: {tool} {args}");
        }
    }
}
