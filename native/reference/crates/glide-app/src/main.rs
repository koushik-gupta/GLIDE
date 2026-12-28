mod app_control;
mod dependencies;
mod updates;
mod package;
mod art;
mod confirm;
mod connect;
mod install;
mod companion;
mod instance;
mod mcp;
mod notch;
mod startup;

use anyhow::Result;
use glide_agent::{
    run_dive_arena, run_sandbox_deterministic_tests, run_sandbox_window_process, run_test_case,
    AgentHarness, TestMode, ToolExecutor,
};
use glide_core::{
    AppConfig, NetworkMonitor, ProviderKind, ReasoningEffort, SteerEvent, SteerSignal, SteeringHub,
    TraceStore,
};
use glide_cursor::{AppCatalog, CursorAnimator};
use glide_providers::{probe_all_providers, ProviderEngine};
use glide_uia::{UiaEngine, UiaEventWatcher};
use glide_voice::{TranscribeEngine, VoiceEngine};
use clap::{Parser, Subcommand};
use parking_lot::RwLock;
use std::path::Path;
use std::sync::atomic::AtomicBool;
use std::sync::Arc;
use std::time::Duration;

#[derive(Parser)]
#[command(
    name = "glide",
    version,
    about = "GLIDE: Ultra-fast pure-Rust computer-use agent"
)]
struct Cli {
    #[command(subcommand)]
    command: Option<Commands>,
}

#[derive(Subcommand)]
enum Commands {
    /// Launch Dynamic Notch + Full Companion Observability App (default)
    Gui {
        /// Start silently in the system tray with Dynamic Notch active (used for login startup)
        #[arg(long)]
        background: bool,
    },
    /// Run a live desktop task and print the full observability trace + timings
    Run {
        goal: String,
        #[arg(long)]
        provider: Option<String>,
        #[arg(long)]
        model: Option<String>,
        #[arg(long)]
        effort: Option<String>,
        #[arg(long)]
        no_cursor: bool,
        /// Simulate a mid-flight 3-word voice steer after N milliseconds
        #[arg(long)]
        steer_after: Option<String>,
        #[arg(long, default_value_t = 1200)]
        steer_delay_ms: u64,
        #[arg(long)]
        trace_out: Option<String>,
    },
    /// Inspect foreground window accessibility DOM + estimated token count
    UiaDump {
        #[arg(long, default_value_t = 60)]
        max_nodes: usize,
    },
    /// Probe all BYOS subscription CLIs and models
    Providers {
        #[arg(long)]
        discover: bool,
    },
    /// Verify local streaming STT (transcribe.cpp + Moonshine Medium / Nemotron GGUF, optional --wav real speech test)
    TestStt {
        #[arg(long)]
        wav: Option<String>,
        #[arg(long)]
        model: Option<String>,
    },
    /// Probe the default microphone + 16 kHz resampler + VAD levels
    TestMic {
        #[arg(long, default_value_t = 1500)]
        ms: u64,
    },
    /// Run built-in Sandbox & Live Computer benchmark suite
    TestSuite {
        #[arg(long, default_value = "sandbox")]
        mode: String,
        #[arg(long)]
        provider: Option<String>,
        #[arg(long)]
        model: Option<String>,
        #[arg(long)]
        effort: Option<String>,
    },
    /// Run deterministic Dive Arena replay benchmark suite and optional local Win32 sandbox fixture check
    Arena {
        #[arg(long, default_value_t = 15)]
        trials: usize,
        /// Also run the real out-of-process Win32 accessible sandbox fixture suite
        #[arg(long)]
        live: bool,
    },
    /// Probe internet reachability & latency to distinguish weak Wi-Fi from slow AI providers
    NetCheck,
    /// Internal: run the out-of-process UIA helper bound to a supervisor job
    UiaHelper,
    /// Internal: run the out-of-process accessible sandbox target window
    SandboxWindow {
        #[arg(long)]
        state_file: String,
    },
    /// Run built-in MCP server (stdio by default, or `--http 127.0.0.1:8787` Streamable HTTP)
    Mcp {
        /// Optional Streamable HTTP bind address (e.g. `127.0.0.1:8787`); omits for stdio
        #[arg(long, num_args = 0..=1, default_missing_value = "127.0.0.1:8787")]
        http: Option<String>,
    },
    /// Register GLIDE MCP server in Claude Code, Codex, Antigravity, Cursor, or OpenCode
    Connect {
        /// Target client: claude, codex, antigravity, cursor, opencode, or all
        #[arg(default_value = "all")]
        client: String,
        /// Print config updates without writing to disk
        #[arg(long)]
        dry_run: bool,
    },
    /// Generate an offline Ed25519 release signing keypair (keep the private key OFF GitHub!)
    ReleaseKeygen {
        /// Destination file for the PKCS#8 Ed25519 private key (outside the repo)
        #[arg(long)]
        out: String,
    },
    /// Sign a built Windows installer offline with your Ed25519 key to produce `GLIDE-Setup.exe.sig`
    SignRelease {
        /// Path to the offline PKCS#8 Ed25519 private key file
        #[arg(long)]
        key: String,
        /// Exact GitHub release tag (e.g. `v3.0.0`)
        #[arg(long)]
        tag: String,
        /// Path to the built installer (`target/release/GLIDE-Setup.exe`)
        #[arg(long)]
        file: String,
        /// Optional output path for the `.sig` file (defaults to `<file>.sig`)
        #[arg(long)]
        out: Option<String>,
    },
    /// Render the Rune UI headlessly to a PNG screenshot for visual inspection
    Snap {
        #[arg(long, default_value = "glide-ui.png")]
        out: String,
        #[arg(long, default_value = "timeline")]
        tab: String,
    },
}

fn main() -> Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(
            tracing_subscriber::EnvFilter::try_from_default_env()
                .unwrap_or_else(|_| "info,winit=warn,eframe=warn,egui_glow=warn".into()),
        )
        .init();

    // Ensure DPI awareness on Windows so UIA rects, BitBlt screenshots, and cursor overlay align 1:1!
    #[cfg(windows)]
    unsafe {
        let _ = windows::Win32::UI::HiDpi::SetProcessDpiAwarenessContext(
            windows::Win32::UI::HiDpi::DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2,
        );
    }

    let cli = Cli::parse();
    #[cfg(windows)]
    if cli.command.is_none() {
        let path = std::env::current_exe()?;
        if package::is_setup(&path) {
            let result = package::setup(&path, true);
            if let Err(e) = &result { package::report_error(e); }
            return result;
        }
    }
    #[cfg(windows)]
    if matches!(&cli.command, None | Some(Commands::Gui { .. })) {
        // Explorer creates a private console for console-subsystem executables.
        // Keep CLI output and any terminal the user actually launched from.
        use windows::Win32::System::Console::{FreeConsole, GetConsoleProcessList};
        unsafe {
            if GetConsoleProcessList(&mut [0; 2]) == 1 { let _ = FreeConsole(); }
        }
    }
    let rt = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?;

    match cli.command.unwrap_or(Commands::Gui { background: false }) {
        Commands::Gui { background } => run_gui(rt, background),
        Commands::Run {
            goal,
            provider,
            model,
            effort,
            no_cursor,
            steer_after,
            steer_delay_ms,
            trace_out,
        } => run_desktop_task(&rt, run_cli_task(
            goal,
            provider,
            model,
            effort,
            no_cursor,
            steer_after,
            steer_delay_ms,
            trace_out,
        )),
        Commands::UiaDump { max_nodes } => rt.block_on(run_uia_dump(max_nodes)),
        Commands::Providers { discover } => rt.block_on(run_providers_probe(discover)),
        Commands::TestStt { wav, model } => run_test_stt(wav, model),
        Commands::TestMic { ms } => {
            println!("{}", glide_voice::probe_microphone(ms)?);
            Ok(())
        }
        Commands::TestSuite {
            mode,
            provider,
            model,
            effort,
        } => run_desktop_task(&rt, run_test_suite(mode, provider, model, effort)),
        Commands::Arena { trials, live } => {
            let report = run_dive_arena(trials);
            println!("{}", report.to_markdown());
            anyhow::ensure!(report.all_gates_passed, "One or more Dive Arena gates failed");
            if live {
                println!("\n## Dive Arena Live Win32 Sandbox Fixtures\n");
                let uia = UiaEngine::start()?;
                let apps = AppCatalog::new_indexed();
                let exec = ToolExecutor::new(uia, None, apps);
                let harness = AgentHarness::new(
                    ProviderEngine::new(),
                    exec,
                    TraceStore::new(),
                    SteeringHub::new(),
                );
                let cfg = AppConfig::load();
                let results = rt.block_on(run_sandbox_deterministic_tests(&harness, &cfg));
                let mut all_ok = true;
                for r in &results {
                    println!(
                        "- **[{}]** {} ({}ms) — {}",
                        if r.passed { "PASS" } else { "FAIL" },
                        r.name,
                        r.duration_ms,
                        r.details
                    );
                    if !r.passed {
                        all_ok = false;
                    }
                }
                anyhow::ensure!(all_ok, "One or more live Win32 sandbox fixture tests failed");
            }
            Ok(())
        }
        Commands::NetCheck => rt.block_on(async {
            let mon = NetworkMonitor::new();
            let snap = mon.probe(true).await;
            println!("Network status: {:?}", snap.status);
            if let Some(badge) = snap.notch_badge() {
                println!("Notch badge:    {}", badge);
            }
            if let Some(prompt) = snap.user_prompt() {
                println!("User prompt:    {}", prompt);
            }
            Ok(())
        }),
        Commands::UiaHelper => rt.block_on(glide_uia::run_uia_helper_stdio()),
        Commands::SandboxWindow { state_file } => run_sandbox_window_process(Path::new(&state_file)),
        Commands::Mcp { http } => match http {
            Some(addr) => rt.block_on(mcp::run_http_server(&addr)),
            None => rt.block_on(mcp::run_stdio_server()),
        },
        Commands::Connect { client, dry_run } => connect::run_connect(&client, dry_run),
        Commands::ReleaseKeygen { out } => {
            let pub_hex = updates::generate_signing_keypair(Path::new(&out))?;
            println!("Saved offline Ed25519 private key to {out}");
            println!("Keep that private key OFF GitHub. Embed this public key in builds:");
            println!("GLIDE_RELEASE_PUBKEY={pub_hex}");
            Ok(())
        }
        Commands::SignRelease { key, tag, file, out } => {
            let (sig_path, sha) = updates::sign_release_file(
                Path::new(&key),
                &tag,
                Path::new(&file),
                out.as_deref().map(Path::new),
            )?;
            println!("Signed {} (sha256: {}) -> {}", file, sha, sig_path.display());
            Ok(())
        }
        Commands::Snap { out, tab } => {
            if tab == "notch" { return notch::preview(&out); }
            if tab == "annotations" { return glide_cursor::annotate::preview(&out); }
            let t = match tab.to_ascii_lowercase().as_str() {
                "models" => companion::ActiveTab::Models,
                "tests" => companion::ActiveTab::Tests,
                _ => companion::ActiveTab::Timeline,
            };
            companion::render_headless_snap(&out, t, &tab)?;
            println!("Rendered Rune UI snapshot to {}", out);
            Ok(())
        }
    }
}

#[cfg(windows)]
fn run_desktop_task(rt: &tokio::runtime::Runtime, task: impl Future<Output = Result<()>>) -> Result<()> {
    rt.block_on(task)
}

/// The main thread draws the overlays, so it has to run its loop while the task works.
#[cfg(target_os = "macos")]
fn run_desktop_task(
    rt: &tokio::runtime::Runtime,
    task: impl Future<Output = Result<()>> + Send + 'static,
) -> Result<()> {
    use objc2_core_foundation::CFRunLoop;
    anyhow::ensure!(glide_uia::ax::request_access(), "{}", glide_uia::ax::ACCESS_HELP);
    if !glide_cursor::screenshot::request_screen_recording() {
        tracing::warn!("Screen Recording is off, so screenshots will fail. Enable it in System Settings > Privacy & Security.");
    }
    let mtm = objc2::MainThreadMarker::new().expect("called from main");
    objc2_app_kit::NSApplication::sharedApplication(mtm)
        .setActivationPolicy(objc2_app_kit::NSApplicationActivationPolicy::Accessory);
    let task = rt.spawn(task);
    let waiter = rt.spawn(async move {
        let result = task.await;
        glide_cursor::panel::on_main(|_| {
            if let Some(main) = CFRunLoop::main() { main.stop(); }
        });
        result
    });
    CFRunLoop::run();
    rt.block_on(waiter)??
}

fn run_gui(rt: tokio::runtime::Runtime, start_in_background: bool) -> Result<()> {
    let Some(instance) = instance::claim(&AppConfig::config_path()).map(Arc::new) else {
        return Ok(());
    };
    // Both calls show the system prompt once. The timeline reports a missing permission.
    #[cfg(target_os = "macos")]
    {
        glide_uia::ax::request_access();
        glide_cursor::screenshot::request_screen_recording();
    }
    let cfg = Arc::new(RwLock::new(AppConfig::load()));
    let hub = SteeringHub::new();
    let traces = TraceStore::new();
    let uia = UiaEngine::start()?;
    let apps = AppCatalog::new_indexed();
    let cursor = CursorAnimator::start(hub.clone(), cfg.read().human_override_enabled).ok();
    let providers = ProviderEngine::new();
    providers.set_startup_notify(|| notch::wake());
    let watcher = UiaEventWatcher::start(
        uia.clone(),
        hub.clone(),
        cfg.read().dom_debounce_ms,
        rt.handle().clone(),
    )
    .ok();
    let mut executor = ToolExecutor::new(uia, cursor, apps.clone());
    if let Some(ref w) = watcher {
        executor = executor.with_uia_signal(w.change_signal());
    }
    let voice = VoiceEngine::start(cfg.read().voice.clone(), hub.clone());
    let confirm_cfg = Arc::clone(&cfg);
    let confirm_voice = voice.clone();
    let confirm_hub = hub.clone();
    let mut harness = AgentHarness::new(providers.clone(), executor, traces, hub.clone())
        .with_confirm_handler(move |action, target, detail| {
            // Respect live config toggle even if flipped mid-run via "Bypass all"
            if !confirm_cfg.read().confirm_dialog_enabled {
                return true;
            }
            match confirm::request_human_confirmation_live(
                &confirm::ConfirmRequest {
                    action: action.to_string(),
                    target: target.to_string(),
                    detail: detail.to_string(),
                },
                Some(confirm_voice.clone()),
                Some(confirm_hub.clone()),
            ) {
                confirm::ConfirmOutcome::Approved => true,
                confirm::ConfirmOutcome::BypassAll => {
                    let mut c = confirm_cfg.write();
                    c.confirm_dialog_enabled = false;
                    let _ = c.save();
                    true
                }
                confirm::ConfirmOutcome::Denied => false,
            }
        });
    if let Some(ref w) = watcher {
        harness = harness.with_dom_watch_flag(w.active_flag());
    }
    let installed_names: Vec<String> = apps
        .search(None, 200)
        .into_iter()
        .map(|a| a.name)
        .collect();
    voice.corrector().set_installed_apps(installed_names);
    let speech_corrector = voice.corrector().clone();
    harness = harness.with_context_sync(move |title, labels| {
        speech_corrector.set_visible_labels(title, labels);
    });

    // Pre-warm active ACP provider + standby configured session in background for 0ms first-turn setup!
    let warm_cfg = cfg.read().clone();
    let providers_warm = providers.for_account(warm_cfg.account_id(&warm_cfg.provider));
    rt.spawn(async move {
        if let Err(e) = providers_warm
            .warm_up_session(
                warm_cfg.provider.clone(),
                &warm_cfg.model,
                warm_cfg.reasoning_effort,
                glide_agent::system_prompt(),
            )
            .await
        {
            tracing::warn!("Background warm-up for {:?} skipped: {e:#}", warm_cfg.provider);
        } else {
            tracing::info!(
                "Persistent warm session ready for {:?} ({})",
                warm_cfg.provider,
                warm_cfg.model
            );
        }
    });

    // Quiet background network health probe (every 30s when enabled) so weak/offline internet
    // surfaces proactively in Dynamic Notch and Companion App and clears automatically on recovery.
    let net_harness = harness.clone();
    let net_cfg = Arc::clone(&cfg);
    rt.spawn(async move {
        tokio::time::sleep(Duration::from_secs(2)).await;
        let mut last_badge: Option<String> = None;
        loop {
            let mut interval = 30;
            let snapshot_cfg = net_cfg.read().clone();
            if snapshot_cfg.network_health_monitoring {
                let snap = net_harness.refresh_network_status(&snapshot_cfg, false).await;
                if snap.is_offline() { interval = 5; }
                let badge = snap.notch_badge();
                if badge != last_badge {
                    last_badge = badge;
                    notch::wake();
                }
            }
            tokio::time::sleep(Duration::from_secs(interval)).await;
        }
    });

    // One receiver owns both dispatch and steering. Always stay in ONE single continuous session
    // across mute/unmute, Stop/Cancel, >90s idle gaps, or model switches so context is NEVER lost
    // and Recent never splits one session into multiple chats (unless user clicks "New").
    let mut events = hub.subscribe();
    let runner = harness.clone();
    let settings = Arc::clone(&cfg);
    let new_session_signal = Arc::new(AtomicBool::new(false));
    let new_session_bg = Arc::clone(&new_session_signal);
    rt.spawn(async move {
        let mut active_session: Option<glide_agent::AgentRunOutcome> = None;
        loop {
            let ev = match events.recv().await {
                Ok(ev) if ev.signal == SteerSignal::PrepareSession => {
                    if !runner.status().running {
                        let prep_runner = runner.clone();
                        let prep_cfg = settings.read().clone();
                        tokio::spawn(async move {
                            prep_runner.prepare_for_activation(&prep_cfg).await;
                        });
                    }
                    continue;
                }
                Ok(ev) if ev.signal == SteerSignal::UtteranceEnd || !ev.text_changed => continue,
                Ok(ev) if ev.is_user_intent() => ev,
                Err(tokio::sync::broadcast::error::RecvError::Closed) => break,
                _ => continue,
            };
            if runner.status().running { continue; }
            if new_session_bg.swap(false, std::sync::atomic::Ordering::SeqCst) {
                active_session = None;
            }
            notch::wake();
            let config = settings.read().clone();
            match runner.run_with_events(ev, config, None, active_session.as_ref(), &mut events).await {
                Ok(outcome) => {
                    active_session = Some(outcome);
                    notch::wake();
                }
                Err(e) => {
                    runner.set_status_text(format!("Error: {e:#}"));
                    notch::wake();
                }
            }
        }
    });

    let open_companion = Arc::new(AtomicBool::new(false));
    let quit = Arc::new(AtomicBool::new(false));
    let notch_shared = Arc::new(notch::NotchShared {
        harness: harness.clone(),
        voice: voice.clone(),
        hub: hub.clone(),
        config: Arc::clone(&cfg),
        open_companion: Arc::clone(&open_companion),
        quit: Arc::clone(&quit),
    });
    app_control::spawn(&rt, &hub, voice.clone(), Arc::clone(&cfg), Arc::clone(&open_companion));
    notch::spawn_dynamic_notch(notch_shared)?;

    let deps = Arc::new(companion::AppDeps {
        harness,
        voice: voice.clone(),
        hub,
        config: cfg,
        runtime: rt.handle().clone(),
        open_companion_signal: open_companion,
        quit_signal: quit,
        instance: Arc::clone(&instance),
        new_session_signal,
        start_in_background,
    });

    companion::run_rune_companion(deps);

    notch::release_shortcut();
    instance.release();
    voice.shutdown();
    rt.block_on(providers.shutdown_all());
    let result = updates::finish();
    if let Err(e) = &result { package::report_error(e); }
    result
}

#[allow(clippy::too_many_arguments)]
async fn run_cli_task(
    goal: String,
    provider: Option<String>,
    model: Option<String>,
    effort: Option<String>,
    no_cursor: bool,
    steer_after: Option<String>,
    steer_delay_ms: u64,
    trace_out: Option<String>,
) -> Result<()> {
    let mut cfg = AppConfig::load();
    if let Some(p) = provider.and_then(|s| ProviderKind::from_id(&s)) {
        cfg.provider = p;
    }
    if let Some(m) = model {
        cfg.model = m;
    }
    if let Some(e) = effort.and_then(|s| ReasoningEffort::from_str_loose(&s)) {
        cfg.reasoning_effort = e;
    }
    if no_cursor {
        cfg.animate_cursor = false;
    }

    let hub = SteeringHub::new();
    let traces = TraceStore::new();
    let uia = UiaEngine::start()?;
    let apps = AppCatalog::new_indexed();
    let cursor = if cfg.animate_cursor {
        CursorAnimator::start(hub.clone(), cfg.human_override_enabled).ok()
    } else {
        None
    };
    let providers = ProviderEngine::new();
    let mut executor = ToolExecutor::new(uia.clone(), cursor, apps);
    let watcher = UiaEventWatcher::start(
        uia,
        hub.clone(),
        cfg.dom_debounce_ms,
        tokio::runtime::Handle::current(),
    )
    .ok();
    if let Some(ref w) = watcher {
        executor = executor.with_uia_signal(w.change_signal());
        w.set_task_active(true);
    }
    let harness = AgentHarness::new(providers.clone(), executor, traces.clone(), hub.clone());

    let mut events = hub.subscribe();
    let initial_event = if let Some(extra_steer) = steer_after {
        let hub_s = hub.clone();
        let initial_goal = goal.clone();
        let session = 1u64;
        tokio::spawn(async move {
            tokio::time::sleep(Duration::from_millis(steer_delay_ms)).await;
            let full = if extra_steer
                .trim()
                .to_ascii_lowercase()
                .starts_with(&initial_goal.trim().to_ascii_lowercase())
            {
                extra_steer.trim().to_string()
            } else {
                format!("{} {}", initial_goal.trim(), extra_steer.trim())
            };
            let words = full.split_whitespace().count();
            println!(">>> [SIMULATED 3-WORD MID-FLIGHT STEER @ {}ms]: \"{}\"", steer_delay_ms, full);
            hub_s.send(SteerEvent::voice_final(full, words).in_session(session).in_utterance(1));
        });
        let wc = goal.split_whitespace().count();
        SteerEvent::voice_partial(&goal, &goal, wc).in_session(1).in_utterance(1)
    } else {
        let wc = goal.split_whitespace().count();
        SteerEvent::text_final(&goal, wc)
    };

    println!(
        "=== GLIDE Run ===\nProvider: {} | Model: {} ({})\nGoal: {}\n",
        cfg.provider.display_name(),
        cfg.model,
        cfg.reasoning_effort.label(),
        goal
    );

    let outcome = harness
        .run_with_events(initial_event, cfg, None, None, &mut events)
        .await?;
    drop(watcher);

    if let Some(run) = traces.get_run(&outcome.run_id) {
        let md = run.to_markdown();
        println!("{}", md);
        if let Some(path) = trace_out {
            std::fs::write(&path, &md)?;
            println!("Saved trace to {}", path);
        }
    }

    providers.shutdown_all().await;
    anyhow::ensure!(outcome.success, "{}", outcome.summary);
    Ok(())
}

async fn run_uia_dump(max_nodes: usize) -> Result<()> {
    let uia = UiaEngine::start()?;
    let snap = uia.snapshot_foreground(max_nodes).await?;
    let compact = snap.to_compact_prompt(max_nodes);
    let est_tokens = (compact.len() as f32 / 4.0).ceil() as usize;
    println!("{}", compact);
    println!(
        "--- Summary: {} chars (~{} tokens), {} nodes, captured in {}ms ---",
        compact.len(),
        est_tokens,
        snap.nodes.len(),
        snap.captured_ms
    );
    Ok(())
}

async fn run_providers_probe(discover: bool) -> Result<()> {
    println!("Probing BYOS subscription CLIs (live_discover={})...", discover);
    let list = probe_all_providers(discover).await;
    for p in list {
        println!(
            "- {:22} | installed={:<5} | signed_in={:?} | protocol={:<18} | models={:<2} ({}) | {}",
            p.label,
            p.installed,
            p.signed_in,
            p.protocol,
            p.models.len(),
            p.source,
            p.executable_path.as_deref().unwrap_or(&p.login_command)
        );
        if discover && p.installed {
            let preview: Vec<&str> = p.models.iter().take(6).map(|m| m.id.as_str()).collect();
            println!("    sample models: {}", preview.join(", "));
        }
    }
    Ok(())
}

fn run_test_stt(wav_path: Option<String>, model_override: Option<String>) -> Result<()> {
    let mut cfg = AppConfig::load();
    if let Some(m) = model_override {
        cfg.voice.stt_model_path = m;
    }
    println!("Loading transcribe.cpp: {}", cfg.voice.transcribe_dll_path);
    println!("Loading STT model:      {}", cfg.voice.stt_model_path);
    let started = std::time::Instant::now();
    let mut eng = TranscribeEngine::load(
        Path::new(&cfg.voice.transcribe_dll_path),
        Path::new(&cfg.voice.stt_model_path),
        cfg.voice.n_threads,
        cfg.voice.use_vulkan,
    )?;
    println!(
        "Loaded {} (transcribe.cpp {}) in {}ms! ABI verified OK.",
        eng.model_label(),
        eng.version(),
        started.elapsed().as_millis()
    );

    if let Some(path) = wav_path {
        let (samples_16k, orig_rate, channels) = load_pcm16_wav_resampled(&path)?;
        println!(
            "Streaming WAV '{}' ({}Hz {}ch -> {} samples @ 16kHz, {:.2}s) in 32ms (512-sample) chunks...",
            path,
            orig_rate,
            channels,
            samples_16k.len(),
            samples_16k.len() as f32 / 16000.0
        );
        let mut steerer = glide_voice::IncrementalWordSteerer::new(cfg.voice.steer_word_stride);
        let mut vad = glide_voice::VadEngine::load_or_fallback(
            Path::new(&cfg.voice.vad_model_path),
            cfg.voice.vad_silence_ms,
            32,
        );
        println!("VAD engine: {}", vad.label());
        let mut stream_started = false;
        let mut pre_speech: std::collections::VecDeque<Vec<f32>> = std::collections::VecDeque::new();
        let t0 = std::time::Instant::now();
        let mut last = String::new();
        for (idx, chunk) in samples_16k.chunks(512).enumerate() {
            if chunk.len() < 512 {
                break;
            }
            let (voiced, _rms, prob, ended) = vad.process(chunk);
            if !stream_started {
                if voiced {
                    println!("  [@{:>4}ms audio] Silero VAD onset (prob={:.3})", (idx + 1) * 32, prob);
                    eng.begin_stream()?;
                    stream_started = true;
                    let mut lead = Vec::new();
                    while let Some(f) = pre_speech.pop_front() {
                        lead.extend_from_slice(&f);
                    }
                    if !lead.is_empty() {
                        let _ = eng.feed_voiced(&lead, true);
                    }
                } else {
                    if pre_speech.len() >= 12 {
                        pre_speech.pop_front();
                    }
                    pre_speech.push_back(chunk.to_vec());
                    continue;
                }
            }
            let text = eng.feed_voiced(chunk, voiced)?;
            if !text.is_empty() && text != last {
                let audio_ms = (idx + 1) * 32;
                println!("  [@{:>4}ms audio] partial: \"{}\"", audio_ms, text);
                while let glide_voice::SteerDecision::EmitPartial {
                    full,
                    delta,
                    word_count,
                    is_initial,
                } = steerer.on_partial(&text, false)
                {
                    println!(
                        "  >>> [3-WORD STEER {} | {} words]: full=\"{}\" | new=\"{}\"",
                        if is_initial { "START" } else { "UPDATE" },
                        word_count,
                        full,
                        delta
                    );
                }
                last = text;
            }
            if ended {
                println!("  [@{:>4}ms audio] Silero VAD end-of-speech!", (idx + 1) * 32);
                break;
            }
        }
        let final_txt = if stream_started {
            eng.finalize()?
        } else {
            String::new()
        };
        let chosen = if final_txt.trim().is_empty() {
            last
        } else {
            final_txt
        };
        let dec = steerer.on_final(&chosen);
        println!(
            "Finalized in {}ms wall-clock | FINAL: \"{}\" | STEER: {:?}",
            t0.elapsed().as_millis(),
            chosen,
            dec
        );
        return Ok(());
    }

    eng.begin_stream()?;
    let silence = vec![0.0f32; 1600]; // 100ms @ 16kHz
    let t1 = std::time::Instant::now();
    let partial = eng.feed(&silence)?;
    let feed_ms = t1.elapsed().as_millis();
    let final_txt = eng.finalize()?;
    println!(
        "Streaming feed(100ms PCM) succeeded in {}ms | partial={:?} | final={:?}",
        feed_ms, partial, final_txt
    );
    Ok(())
}

/// Minimal RIFF/WAVE PCM16 loader piped through our exact `Resampler16k` (simulating 10ms WASAPI callbacks).
fn load_pcm16_wav_resampled(path: &str) -> Result<(Vec<f32>, u32, usize)> {
    let data = std::fs::read(path)?;
    if data.len() < 44 || &data[0..4] != b"RIFF" || &data[8..12] != b"WAVE" {
        anyhow::bail!("not a valid RIFF/WAVE file: {}", path);
    }
    let mut pos = 12usize;
    let mut sample_rate = 16000u32;
    let mut channels = 1usize;
    let mut bits_per_sample = 16u16;
    let mut pcm_bytes: &[u8] = &[];
    while pos + 8 <= data.len() {
        let id = &data[pos..pos + 4];
        let size = u32::from_le_bytes(data[pos + 4..pos + 8].try_into()?) as usize;
        pos += 8;
        if pos + size > data.len() {
            break;
        }
        if id == b"fmt " && size >= 16 {
            channels = u16::from_le_bytes(data[pos + 2..pos + 4].try_into()?) as usize;
            sample_rate = u32::from_le_bytes(data[pos + 4..pos + 8].try_into()?);
            bits_per_sample = u16::from_le_bytes(data[pos + 14..pos + 16].try_into()?);
        } else if id == b"data" {
            pcm_bytes = &data[pos..pos + size];
            break;
        }
        pos += size + (size % 2);
    }
    if bits_per_sample != 16 || pcm_bytes.is_empty() {
        anyhow::bail!("expected 16-bit PCM WAV (got {} bits)", bits_per_sample);
    }
    let floats: Vec<f32> = pcm_bytes
        .chunks_exact(2)
        .map(|b| i16::from_le_bytes([b[0], b[1]]) as f32 / 32768.0)
        .collect();
    let mut resampler = glide_voice::Resampler16k::new(sample_rate, channels);
    let callback_elems = ((sample_rate as usize / 100) * channels).max(channels);
    let mut out = Vec::new();
    for chunk in floats.chunks(callback_elems) {
        out.extend(resampler.push_interleaved(chunk));
    }
    Ok((out, sample_rate, channels))
}

async fn run_test_suite(
    mode: String,
    provider: Option<String>,
    model: Option<String>,
    effort: Option<String>,
) -> Result<()> {
    let mut cfg = AppConfig::load();
    if let Some(p) = provider.and_then(|s| ProviderKind::from_id(&s)) {
        cfg.provider = p;
    }
    if let Some(m) = model {
        cfg.model = m;
    }
    if let Some(e) = effort.and_then(|s| ReasoningEffort::from_str_loose(&s)) {
        cfg.reasoning_effort = e;
    }
    let hub = SteeringHub::new();
    let traces = TraceStore::new();
    let uia = UiaEngine::start()?;
    let apps = AppCatalog::new_indexed();
    let cursor = CursorAnimator::start(hub.clone(), false).ok();
    let providers = ProviderEngine::new();
    let executor = ToolExecutor::new(uia, cursor, apps);
    let harness = AgentHarness::new(providers.clone(), executor, traces, hub);

    let mut results = Vec::new();
    if matches!(mode.as_str(), "native" | "sandbox" | "all") {
        results.extend(run_sandbox_deterministic_tests(&harness, &cfg).await);
    }
    if mode == "sandbox" || mode == "all" {
        results.push(
            run_test_case(
                &harness,
                &cfg,
                "Sandbox Agent End-to-End",
                "In the GLIDE Sandbox Target window, type 'GLIDE' into the edit box, click Submit Query, toggle Enable Turbo, and click Increment Counter, then call done.",
                TestMode::Sandbox,
            )
            .await,
        );
    }
    if mode == "live" || mode == "all" {
        results.push(
            run_test_case(
                &harness,
                &cfg,
                "Live Calculator 12 + 34",
                "Open Calculator and compute 12 + 34, then report the result.",
                TestMode::Live,
            )
            .await,
        );
    }

    println!("\n=== GLIDE Test Suite Report ({}) ===", cfg.model);
    let mut all_ok = true;
    for r in &results {
        if !r.passed {
            all_ok = false;
        }
        println!(
            "[{}] {} | {:?} | {} steps | {} ms | {}",
            if r.passed { "PASS" } else { "FAIL" },
            r.name,
            r.mode,
            r.steps,
            r.duration_ms,
            r.details
        );
    }
    providers.shutdown_all().await;
    if !all_ok {
        anyhow::bail!("One or more test suite cases failed");
    }
    Ok(())
}
