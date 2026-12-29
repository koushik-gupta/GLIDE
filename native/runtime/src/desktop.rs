// No cursor, shell, keystrokes or generic invoke endpoint. Every mutation is
// bound to the foreground observation the parent approved, and is attempted once.
use super::{receive, send};
use anyhow::{Context, Result, ensure};
use glide_agent::{
    controller::{CandidateIntent, rank_candidates},
    gate::{ActionKey, DispatchCheck, ExecutionGate, GateVerdict, WindowBinding},
    observer::Observation,
    plan_guard::{PlanStepVerdict, verify_step_postcondition},
    verify::verify_delayed_toggle,
};
use glide_core::VerificationState;
use glide_providers::PlannedStep;
use glide_uia::{TargetVerification, UiAction, UiSnapshot, UiaEngine, WindowInfo};
use serde_json::{Value, json};
use std::{
    io,
    time::{Duration, Instant},
};

fn binding(w: &WindowInfo) -> WindowBinding {
    WindowBinding {
        hwnd: w.hwnd,
        title: w.title.clone(),
        process_name: w.process_name.clone(),
    }
}
fn window(w: &WindowInfo) -> Value {
    json!([w.hwnd, w.process_name, w.title])
}
fn exact<'a>(s: &'a UiSnapshot, name: &str) -> Result<&'a glide_uia::UiNode> {
    let mut nodes = s
        .nodes
        .iter()
        .filter(|n| n.is_interactive() && n.name.trim().eq_ignore_ascii_case(name));
    let node = nodes.next().context("missing")?;
    ensure!(
        nodes.next().is_none() && !node.is_protected && node.is_enabled && !node.rect.is_empty(),
        "ambiguous"
    );
    Ok(node)
}
fn checked(s: &UiSnapshot, name: &str, want: bool) -> bool {
    matches!(
        verify_delayed_toggle(s, name, want, 1000, 900).state,
        VerificationState::Verified
    )
}

async fn perform(
    ui: &UiaEngine,
    gate: &mut ExecutionGate,
    watcher: Option<&glide_uia::UiaEventWatcher>,
    q: &Value,
    input: &mut impl io::BufRead,
) -> Result<Value> {
    let op = q["op"].as_str().context("operation")?;
    let w = ui.foreground_window_info().await?;
    ensure!(
        w.hwnd != 0 && !w.process_name.is_empty() && !glide_uia::is_self_window(&w),
        "window"
    );
    if op == "window" {
        return Ok(json!({"window":window(&w)}));
    }
    ensure!(q["window"] == window(&w), "changed");
    if op == "tabs" {
        ensure!(glide_uia::is_browser_process(&w.process_name), "browser");
        let tabs = ui.list_browser_tabs(w.hwnd).await?;
        ensure!(
            window(&ui.foreground_window_info().await?) == window(&w),
            "changed"
        );
        return Ok(
            json!({"labels":tabs.iter().filter(|t|t.hwnd==w.hwnd || t.hwnd==0).take(32).map(|t|t.title.chars().take(120).collect::<String>()).collect::<Vec<_>>()}),
        );
    }
    let before = ui.snapshot_foreground(300).await?;
    ensure!(
        !before.is_excluded_window && window(&before.window) == window(&w),
        "changed"
    );
    let name = q["name"].as_str().context("label")?;
    if op == "guide" {
        let n = exact(&before, name)?;
        ensure!(
            matches!(
                ui.verify_target(&n.id, &n.role, &n.name, n.rect).await?,
                TargetVerification::Matched { .. }
            ),
            "stale"
        );
        ensure!(
            window(&ui.foreground_window_info().await?) == window(&w),
            "changed"
        );
        let r = n.rect;
        ensure!(r.width() <= 8192 && r.height() <= 8192, "bounds");
        glide_cursor::show_screen_annotations(
            vec![glide_cursor::AnnotationItem::Box {
                x: r.left,
                y: r.top,
                width: r.width(),
                height: r.height(),
                color: Some("#4BE6C2".into()),
                label: None,
                fill_alpha: Some(28),
            }],
            3500,
            false,
        )?;
        return Ok(json!({"guided":true}));
    }
    let labels: Vec<String> = match op {
        "controls" => before
            .nodes
            .iter()
            .filter(|n| {
                n.is_interactive()
                    && !n.is_protected
                    && n.is_enabled
                    && !n.name.trim().is_empty()
                    && n.name.len() <= 120
            })
            .take(32)
            .map(|n| n.name.clone())
            .collect(),
        "find" => rank_candidates(&before, CandidateIntent::Click, name)
            .into_iter()
            .filter(|c| {
                !c.is_none_of_these
                    && before.nodes.iter().any(|n| {
                        n.id == c.id && n.name == c.label && !n.is_protected && n.is_interactive()
                    })
            })
            .take(5)
            .map(|c| c.label)
            .collect(),
        _ => vec![],
    };
    if matches!(op, "controls" | "find") {
        ensure!(
            window(&ui.foreground_window_info().await?) == window(&w),
            "changed"
        );
        return Ok(json!({"labels":labels}));
    }
    ensure!(
        matches!(op, "focus" | "check" | "uncheck" | "switch") && !name.is_empty(),
        "unsupported"
    );
    let mut observation = Observation::subscribe(watcher);
    let switching = op == "switch";
    let n = if switching {
        ensure!(
            glide_uia::is_browser_process(&w.process_name),
            "not browser"
        );
        let mut tabs = before
            .nodes
            .iter()
            .filter(|n| n.role == "tab" && n.name.to_lowercase().contains(&name.to_lowercase()));
        let tab = tabs.next().context("no tab")?;
        ensure!(
            tabs.next().is_none()
                && tab.actions.contains(&UiAction::Select)
                && tab.name.len() <= 180,
            "ambiguous tab"
        );
        exact(&before, tab.name.trim())?
    } else {
        exact(&before, name)?
    };
    let toggle = matches!(op, "check" | "uncheck");
    let want = op == "check";
    if toggle {
        ensure!(
            n.role == "chk" && n.actions.contains(&UiAction::Toggle),
            "checkbox"
        );
        if checked(&before, name, want) {
            return Ok(json!({"verified":true}));
        }
        ensure!(checked(&before, name, !want), "unknown state");
    }
    let step = PlannedStep {
        tool: if switching {
            "select"
        } else if toggle {
            "toggle"
        } else {
            "focus"
        }
        .into(),
        args: json!({"id":n.id,"name":n.name,"expect_window":w.process_name}),
    };
    let started = Instant::now();
    ensure!(
        matches!(
            ui.verify_target(&n.id, &n.role, &n.name, n.rect).await?,
            TargetVerification::Matched { .. }
        ),
        "stale"
    );
    send(json!({"authorize":q["run"], "step":q["step"],"label":n.name}))?;
    let approval = receive(input)?.context("cancelled")?;
    ensure!(
        approval["approved"] == q["run"] && approval["step"] == q["step"],
        "expired"
    );
    let current = ui.foreground_window_info().await?;
    ensure!(
        binding(&w) == binding(&current) && started.elapsed() < Duration::from_millis(1500),
        "changed"
    );
    gate.note_dom_refreshed();
    let request = DispatchCheck {
        key: ActionKey {
            run_id: q["run"].as_str().context("run")?.to_string(),
            plan_revision: 0,
            seq: q["step"].as_u64().context("step")?,
        },
        action_cancel_generation: q["epoch"].as_u64().context("epoch")?,
        current_cancel_generation: approval["epoch"].as_u64().context("generation")?,
        action_dom_generation: gate.dom_generation(),
        provider_ready: true,
        tool: &step.tool,
        args: &step.args,
        bound_window: Some(&binding(&w)),
        current_window: Some(&binding(&current)),
        consequential_authorized: false,
    };
    ensure!(
        gate.check_and_commit(&request) == GateVerdict::Allow,
        "blocked"
    );
    if switching {
        ensure!(ui.select(&n.id).await?.used_pattern, "no UIA selection");
        for _ in 0..3 {
            observation.wait(Duration::from_millis(120)).await;
            let current = ui.foreground_window_info().await?;
            ensure!(
                current.hwnd == w.hwnd && current.process_name == w.process_name,
                "switched window"
            );
            let tabs = ui.list_browser_tabs(w.hwnd).await?;
            if tabs.iter().any(|t| {
                t.is_selected
                    && (t.hwnd == w.hwnd || t.hwnd == 0)
                    && t.title.trim().eq_ignore_ascii_case(n.name.trim())
            }) {
                return Ok(json!({"verified":true}));
            }
        }
        return Ok(json!({"verified":false}));
    }
    if toggle {
        ui.toggle(&n.id).await?;
    } else {
        ui.focus(&n.id).await?;
    }
    for _ in 0..3 {
        observation.wait(Duration::from_millis(100)).await;
        ensure!(
            binding(&ui.foreground_window_info().await?) == binding(&w),
            "changed"
        );
        observation.refresh(ui, 300).await?;
        let after = observation
            .latest(Duration::from_millis(100))
            .context("stale observation")?;
        ensure!(
            !after.is_excluded_window && binding(&after.window) == binding(&w),
            "changed"
        );
        let live = exact(&after, name)?;
        ensure!(live.fingerprint() == n.fingerprint(), "replaced");
        if matches!(
            verify_step_postcondition(&step, Some(&before), &after, false),
            PlanStepVerdict::Halt { .. }
        ) {
            break;
        }
        if if toggle {
            checked(&after, name, want)
        } else {
            live.has_focus
        } {
            return Ok(json!({"verified":true}));
        }
    }
    Ok(json!({"verified":false}))
}

pub async fn run() -> Result<()> {
    let ui = UiaEngine::start()?;
    let mut gate = ExecutionGate::new();
    let watcher = glide_uia::UiaEventWatcher::signals_only().ok();
    let mut input = io::stdin().lock();
    send(json!({"ready":1}))?;
    while let Some(q) = receive(&mut input)? {
        let answer = perform(&ui, &mut gate, watcher.as_ref(), &q, &mut input)
            .await
            .unwrap_or_else(|_| json!({"failed":true}));
        send(answer)?;
    }
    Ok(())
}
