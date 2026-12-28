mod accounts;
use glide_agent::{
    run_sandbox_deterministic_tests, run_test_case, AgentHarness, LiveStatus, TestCaseResult,
    TestMode,
};
use glide_core::{
    AppConfig, NotchMode, ProviderKind, ReasoningEffort, RunTrace, SpeechModel,
    SteerEvent, SteeringHub, TraceEventKind,
};
use glide_providers::{
    discovery::fallback_models, probe_all_providers, test_byok_connection, ModelInfo, ProviderStatus,
};
use glide_voice::{
    list_input_devices, IncrementalWordSteerer, SteerDecision, VoiceEngine, VoiceUiState,
};
use parking_lot::RwLock;
use rune::{
    col, el, icon, row, text, App, AppHandle, AppSpec, CloseResponse, Color, ColorScheme, Cx, El, Icon, Key,
    KeyEvent, ScrollSpec, TextEdit, TextStyle, Titlebar, Tx,
};
use rune_kit::{
    Button, ButtonSkin, ButtonVariant, ControlSize, Kit, SegmentedControl, Switch,
    TextInput,
};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

// Crisp 16x16 minimal Lucide-style vector icons
static ICON_TIMELINE: Icon = Icon {
    name: "glide-timeline",
    view: 16.0,
    body: r#"<path d="M3 4.5H13M3 8H10.5M3 11.5H12" stroke="currentColor" stroke-width="1.35" stroke-linecap="round"/>"#,
};
static ICON_MODELS: Icon = Icon {
    name: "glide-models",
    view: 16.0,
    body: r#"<rect x="2.5" y="2.5" width="4.5" height="4.5" rx="1.2" stroke="currentColor" stroke-width="1.25" fill="none"/><rect x="9" y="2.5" width="4.5" height="4.5" rx="1.2" stroke="currentColor" stroke-width="1.25" fill="none"/><rect x="2.5" y="9" width="4.5" height="4.5" rx="1.2" stroke="currentColor" stroke-width="1.25" fill="none"/><rect x="9" y="9" width="4.5" height="4.5" rx="1.2" stroke="currentColor" stroke-width="1.25" fill="none"/>"#,
};
#[allow(dead_code)]
static ICON_TESTS: Icon = Icon {
    name: "glide-tests",
    view: 16.0,
    body: r#"<path d="M5.5 3H10.5M6.5 3V6.5L3.4 11.6C2.9 12.4 3.5 13.4 4.4 13.4H11.6C12.5 13.4 13.1 12.4 12.6 11.6L9.5 6.5V3" stroke="currentColor" stroke-width="1.25" stroke-linecap="round" stroke-linejoin="round" fill="none"/>"#,
};
static ICON_MIC: Icon = Icon {
    name: "glide-mic",
    view: 16.0,
    body: r#"<rect x="6" y="2.2" width="4" height="6.8" rx="2" stroke="currentColor" stroke-width="1.3" fill="none"/><path d="M3.8 7.6A4.2 4.2 0 0 0 12.2 7.6M8 11.8V14M5.8 14H10.2" stroke="currentColor" stroke-width="1.3" stroke-linecap="round" fill="none"/>"#,
};
static ICON_COPY: Icon = Icon {
    name: "glide-copy",
    view: 16.0,
    body: r#"<rect x="5.5" y="5.5" width="7.5" height="7.5" rx="1.5" stroke="currentColor" stroke-width="1.25" fill="none"/><path d="M3.5 10.5H3A1.2 1.2 0 0 1 1.8 9.3V3A1.2 1.2 0 0 1 3 1.8H9.3A1.2 1.2 0 0 1 10.5 3V3.5" stroke="currentColor" stroke-width="1.25" stroke-linecap="round" fill="none"/>"#,
};
static ICON_STOP: Icon = Icon {
    name: "glide-stop",
    view: 16.0,
    body: r#"<rect x="4" y="4" width="8" height="8" rx="1.6" fill="currentColor"/>"#,
};
static ICON_WIN_MIN: Icon = Icon {
    name: "glide-win-min",
    view: 16.0,
    body: r#"<path d="M3.5 8.5H12.5" stroke="currentColor" stroke-width="1.25" stroke-linecap="round"/>"#,
};
static ICON_WIN_MAX: Icon = Icon {
    name: "glide-win-max",
    view: 16.0,
    body: r#"<rect x="4" y="4" width="8" height="8" rx="1.2" stroke="currentColor" stroke-width="1.2" fill="none"/>"#,
};
static ICON_WIN_CLOSE: Icon = Icon {
    name: "glide-win-close",
    view: 16.0,
    body: r#"<path d="M4.2 4.2L11.8 11.8M11.8 4.2L4.2 11.8" stroke="currentColor" stroke-width="1.3" stroke-linecap="round"/>"#,
};

// Extra-dark pure black canvas with a slightly lighter charcoal sidebar.
fn bg_void() -> Color { Color::srgb(0x000000) }
fn bg_sidebar() -> Color { Color::srgb(0x0C0C0E) }
fn bg_surface() -> Color { Color::srgb(0x09090B) }
fn bg_elevated() -> Color { Color::srgb(0x141417) }
fn bg_hover() -> Color { Color::srgb(0x1E1E22) }
fn bg_code() -> Color { Color::srgb(0x050507) }
fn border_subtle() -> Color { Color::srgb(0x1B1B1F) }
fn border_strong() -> Color { Color::srgb(0x2C2C32) }
fn text_primary() -> Color { Color::srgb(0xFAFAFA) }
fn text_muted() -> Color { Color::srgb(0xA4A4AC) }
fn text_dim() -> Color { Color::srgb(0x73737C) }

fn logo(size: f32) -> El {
    static IMAGE: std::sync::OnceLock<rune::Pixels> = std::sync::OnceLock::new();
    let pixels = IMAGE.get_or_init(|| rune::Pixels::from_rgba(256, 256,
        include_bytes!(concat!(env!("OUT_DIR"), "/logo.rgba")).to_vec()));
    el().size(size,size).pixels(pixels)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ActiveTab {
    Timeline,
    Models,
    Tests,
}

pub struct AppDeps {
    pub harness: AgentHarness,
    pub voice: VoiceEngine,
    pub hub: SteeringHub,
    pub config: Arc<RwLock<AppConfig>>,
    pub runtime: tokio::runtime::Handle,
    pub open_companion_signal: Arc<AtomicBool>,
    pub quit_signal: Arc<AtomicBool>,
    pub instance: Arc<crate::instance::Instance>,
    pub new_session_signal: Arc<AtomicBool>,
    pub start_in_background: bool,
}

pub struct CompanionState {
    deps: Option<Arc<AppDeps>>,
    app_handle: Option<AppHandle<CompanionState>>,

    tab: ActiveTab,
    goal_edit: TextEdit,
    custom_test_edit: TextEdit,
    model_edit: TextEdit,
    hotkey_edit: TextEdit,
    openai_key_edit: TextEdit,
    openai_url_edit: TextEdit,
    anthropic_key_edit: TextEdit,
    anthropic_url_edit: TextEdit,
    gemini_key_edit: TextEdit,
    gemini_url_edit: TextEdit,

    recording_hotkey: bool,
    hotkey_error: Option<String>,
    byok_testing: bool,
    byok_test_status: Option<(bool, String)>,
    network_checking: bool,
    network_summary: Option<String>,
    cli_startup: Option<String>,
    active_lens_label: Option<String>,
    /// Speech model picked in Settings. It becomes active once its file is installed.
    speech_model: SpeechModel,
    speech_installed: bool,

    live_word_steer: bool,
    text_steerer: IncrementalWordSteerer,
    text_session: u64,
    selected_run_id: Option<String>,
    details: bool,
    settings_page: usize,
    update_status: String,
    checking: bool,
    connecting: Option<ProviderKind>,
    signout_confirm: Option<ProviderKind>,
    logging_out: bool,
    account_name: TextEdit,
    adding_account: Option<ProviderKind>,
    remove_confirm: bool,
    discovery_version: u64,
    connection_note: Option<String>,
    installing: Option<u8>,
    setup_error: Option<String>,
    setup_page: Option<usize>,
    intro_seconds: f32,
    toast: Option<String>,

    // Cached snapshots updated from background events / sync tick
    cfg_snapshot: AppConfig,
    live_status: LiveStatus,
    voice_ui: VoiceUiState,
    input_devices: Vec<String>,
    runs: Vec<RunTrace>,
    providers: Vec<ProviderStatus>,
    discovering_providers: bool,
    test_results: Vec<TestCaseResult>,
    test_running: bool,
}

impl CompanionState {
    fn from_deps(deps: Arc<AppDeps>, handle: Option<AppHandle<CompanionState>>) -> Self {
        let cfg = deps.config.read().clone();
        let stride = cfg.voice.steer_word_stride;
        Self {
            tab: ActiveTab::Timeline,
            goal_edit: TextEdit::new(""),
            custom_test_edit: TextEdit::new("Open Calculator and compute 57 * 8"),
            model_edit: TextEdit::new(&cfg.model),
            hotkey_edit: TextEdit::new(&cfg.hotkeys.toggle_notch),
            openai_key_edit: TextEdit::new(&cfg.api().openai_api_key),
            openai_url_edit: TextEdit::new(&cfg.api().openai_base_url),
            anthropic_key_edit: TextEdit::new(&cfg.api().anthropic_api_key),
            anthropic_url_edit: TextEdit::new(&cfg.api().anthropic_base_url),
            gemini_key_edit: TextEdit::new(&cfg.api().gemini_api_key),
            gemini_url_edit: TextEdit::new(&cfg.api().gemini_base_url),
            recording_hotkey: false,
            hotkey_error: None,
            byok_testing: false,
            byok_test_status: None,
            network_checking: false,
            network_summary: None,
            cli_startup: deps.harness.providers.startup_status_for(&cfg.provider),
            active_lens_label: None,
            speech_model: SpeechModel::from_path(&cfg.voice.stt_model_path),
            speech_installed: SpeechModel::from_path(&cfg.voice.stt_model_path).installed_path().is_some(),
            live_word_steer: true,
            text_session: glide_voice::next_session(),
            text_steerer: IncrementalWordSteerer::new(stride),
            details: false,
            settings_page: 0,
            update_status: "Automatic updates enabled".into(),
            checking: false,
            connecting: None,
            signout_confirm: None,
            logging_out: false,
            account_name: TextEdit::new(""),
            adding_account: None,
            remove_confirm: false,
            discovery_version: 0,
            connection_note: None,
            installing: None,
            setup_error: None,
            setup_page: (!welcome_marker().is_file()).then_some(0),
            intro_seconds: 0.,
            selected_run_id: None,
            toast: None,
            live_status: deps.harness.status(),
            voice_ui: deps.voice.ui_state(),
            input_devices: list_input_devices(),
            runs: deps.harness.traces.runs(),
            providers: Vec::new(),
            discovering_providers: true,
            test_results: Vec::new(),
            test_running: false,
            cfg_snapshot: cfg,
            deps: Some(deps),
            app_handle: handle,
        }
    }

    /// Demo / preview state used for headless `--snap` visual verification.
    pub fn preview_demo() -> Self {
        let cfg = AppConfig::default();
        let mut demo_run = RunTrace::new(
            "open youtube and go to mrbeast",
            "antigravity",
            "gemini-helium",
            "low",
        );
        demo_run.events.push(
            glide_core::TraceEvent::new(
                0,
                TraceEventKind::DomSnapshot,
                "Initial UIA DOM (42 nodes)",
                "WIN: \"Calculator\" (ApplicationFrameHost.exe)\ne8 text \"Display is 456\" @(1706,533)\ne19 btn \"Clear\" @(1784,727) [inv]",
            )
            .with_duration(64),
        );
        demo_run.events.push(glide_core::TraceEvent::new(
            1,
            TraceEventKind::WordSteer,
            "Live 3-Word Steer (6 words)",
            "Full: \"open youtube and go to mrbeast\" | New: \"go to mrbeast\"",
        ));
        demo_run.events.push(
            glide_core::TraceEvent::new(
                1,
                TraceEventKind::ModelThought,
                "Plan Thought",
                "Open MrBeast channel videos directly via fast-path URL.",
            )
            .with_duration(1820),
        );
        demo_run.events.push(
            glide_core::TraceEvent::new(1, TraceEventKind::ToolCall, "Tool: open_url", "")
                .with_tool(
                    "open_url",
                    serde_json::json!({ "url": "https://www.youtube.com/@MrBeast/videos" }),
                ),
        );
        demo_run.events.push(
            glide_core::TraceEvent::new(
                1,
                TraceEventKind::ToolResult,
                "Opening youtube.com/@MrBeast (485ms)",
                "Opened URL https://www.youtube.com/@MrBeast/videos",
            )
            .with_duration(485),
        );
        demo_run.events.push(
            glide_core::TraceEvent::new(
                2,
                TraceEventKind::DomChangeSteer,
                "Live UIA DOM Change",
                "~ window changed: \"Main: MrBeast - YouTube\" (Dia.exe)\n+ e25 text \"MrBeast, verified\"\n+ e26 text \"@MrBeast\"",
            )
            .with_duration(88),
        );
        demo_run.events.push(
            glide_core::TraceEvent::new(
                2,
                TraceEventKind::RunCompleted,
                "Done",
                "Opened YouTube and navigated to MrBeast's channel videos.",
            )
            .with_duration(6420),
        );
        demo_run.total_ms = Some(6420);
        demo_run.success = Some(true);
        let rid = demo_run.run_id.clone();

        Self {
            deps: None,
            app_handle: None,
            tab: ActiveTab::Timeline,
            goal_edit: TextEdit::new(""),
            custom_test_edit: TextEdit::new("Open Calculator and compute 57 * 8"),
            model_edit: TextEdit::new(&cfg.model),
            hotkey_edit: TextEdit::new(&cfg.hotkeys.toggle_notch),
            openai_key_edit: TextEdit::new(""),
            openai_url_edit: TextEdit::new(""),
            anthropic_key_edit: TextEdit::new(""),
            anthropic_url_edit: TextEdit::new(""),
            gemini_key_edit: TextEdit::new(""),
            gemini_url_edit: TextEdit::new(""),
            recording_hotkey: false,
            hotkey_error: None,
            byok_testing: false,
            byok_test_status: None,
            network_checking: false,
            network_summary: Some("Online · 24 ms".into()),
            cli_startup: None,
            active_lens_label: None,
            speech_model: SpeechModel::Moonshine,
            speech_installed: true,
            live_word_steer: true,
            text_session: glide_voice::next_session(),
            text_steerer: IncrementalWordSteerer::new(3),
            details: false,
            settings_page: 0,
            update_status: "Automatic updates enabled".into(),
            checking: false,
            connecting: None,
            signout_confirm: None,
            logging_out: false,
            account_name: TextEdit::new(""),
            adding_account: None,
            remove_confirm: false,
            discovery_version: 0,
            connection_note: None,
            installing: None,
            setup_error: None,
            setup_page: None,
            intro_seconds: 3.,
            selected_run_id: Some(rid.clone()),
            toast: None,
            live_status: LiveStatus {
                running: false,
                step: 2,
                goal: "open youtube and go to mrbeast".into(),
                status_text: "Ready · Moonshine Medium Streaming · Alt+Shift+Space".into(),
                last_run_id: None,
                thinking_text: "Open MrBeast channel videos directly via fast-path URL.".into(),
                tool_text: "Opening youtube.com/@MrBeast (485ms)".into(),
                tool_history: vec!["Opening youtube.com/@MrBeast (485ms)".into()],
                output_text: "Opened YouTube and navigated to MrBeast's channel videos.".into(),
                output_updated_at: None,
                ..LiveStatus::default()
            },
            voice_ui: VoiceUiState {
                ready: true,
                listening: true,
                mic_name: "Microphone (Brio 105)".into(),
                backend_label: "Cohere Transcribe 2 Nano (0.6.0)".into(),
                last_heard: "open youtube and go to mrbeast".into(),
                rms_level: 0.012,
                ..Default::default()
            },
            input_devices: vec![
                "Microphone (Brio 105)".into(),
                "Microphone Array (Intel Smart Sound Technology)".into(),
            ],
            runs: vec![demo_run],
            providers: vec![
                ProviderStatus {
                    kind: ProviderKind::Antigravity,
                    id: "antigravity".into(),
                    label: "Antigravity (agy acp)".into(),
                    short_label: "Antigravity".into(),
                    command: "agy".into(),
                    installed: true,
                    signed_in: Some(true),
                    account_email: None,
                    executable_path: Some(r"C:\Users\alish\AppData\Local\agy\bin\agy.EXE".into()),
                    protocol: "acp-stdio (warm)".into(),
                    login_command: "agy acp --login".into(),
                    supports_effort: true,
                    effort_levels: vec!["low".into(), "medium".into(), "high".into(), "xhigh".into()],
                    supports_vision: true,
                    models: vec![
                        ModelInfo {
                            id: "gemini-helium".into(),
                            name: "Gemini Helium".into(),
                            description: "Ultra-fast default".into(),
                            supported_efforts: vec!["low".into(), "medium".into(), "high".into(), "xhigh".into()],
                        },
                        ModelInfo {
                            id: "gemini-4-neon".into(),
                            name: "Gemini Neon".into(),
                            description: "Balanced reasoning".into(),
                            supported_efforts: vec!["low".into(), "medium".into(), "high".into(), "xhigh".into()],
                        },
                        ModelInfo {
                            id: "gemini-4-carbon".into(),
                            name: "Gemini Carbon".into(),
                            description: "Deep reasoning".into(),
                            supported_efforts: vec!["low".into(), "medium".into(), "high".into()],
                        },
                    ],
                    source: "live-acp".into(),
                },
                ProviderStatus {
                    kind: ProviderKind::Codex,
                    id: "codex".into(),
                    label: "OpenAI Codex".into(),
                    short_label: "Codex".into(),
                    command: "codex".into(),
                    installed: true,
                    signed_in: Some(true),
                    account_email: None,
                    executable_path: Some(r"C:\Users\alish\AppData\Roaming\npm\codex.cmd".into()),
                    protocol: "codex exec".into(),
                    login_command: "codex login".into(),
                    supports_effort: true,
                    effort_levels: vec!["low".into(), "medium".into(), "high".into(), "xhigh".into()],
                    supports_vision: true,
                    models: vec![ModelInfo {
                        id: "gpt-6.3-astra".into(),
                        name: "GPT-6.3-Astra".into(),
                        description: "OpenAI Codex flagship".into(),
                        supported_efforts: vec!["low".into(), "medium".into(), "high".into(), "xhigh".into()],
                    }],
                    source: "live-rpc".into(),
                },
                ProviderStatus {
                    kind: ProviderKind::Claude,
                    id: "claude".into(),
                    label: "Claude Code".into(),
                    short_label: "Claude".into(),
                    command: "claude".into(),
                    installed: true,
                    signed_in: Some(true),
                    account_email: None,
                    executable_path: Some(r"C:\Users\alish\AppData\Roaming\npm\claude.cmd".into()),
                    protocol: "stream-json".into(),
                    login_command: "claude auth login".into(),
                    supports_effort: true,
                    effort_levels: vec!["low".into(), "medium".into(), "high".into()],
                    supports_vision: true,
                    models: vec![ModelInfo {
                        id: "sonnet".into(),
                        name: "Claude Sonnet".into(),
                        description: "Fast Claude model".into(),
                        supported_efforts: vec!["low".into(), "medium".into(), "high".into()],
                    }],
                    source: "catalog".into(),
                },
            ],
            discovering_providers: false,
            test_results: vec![
                TestCaseResult {
                    name: "Live Calculator (57 * 8 = 456)".into(),
                    mode: TestMode::Live,
                    passed: true,
                    steps: 2,
                    duration_ms: 11720,
                    details: "Batched Clear + 57*8 + Enter, verified Display is 456 via UIA DOM.".into(),
                    run_id: Some(rid.clone()),
                },
                TestCaseResult {
                    name: "3-Word Mid-Flight Voice Steer (YouTube -> MrBeast)".into(),
                    mode: TestMode::Live,
                    passed: true,
                    steps: 3,
                    duration_ms: 16610,
                    details: "Steered mid-flight after 1.2s; Chromium UIA woke Dia.exe and navigated to @MrBeast/videos.".into(),
                    run_id: Some(rid.clone()),
                },
            ],
            test_running: false,
            cfg_snapshot: cfg,
        }
    }

    fn sync_from_live(&mut self) {
        let Some(ref deps) = self.deps else { return };
        let prior = self.runs.last().map(|r| r.run_id.clone());
        self.live_status = deps.harness.status();
        self.voice_ui = deps.voice.ui_state();
        self.runs = deps.harness.traces.runs();
        self.cli_startup = deps
            .harness
            .providers
            .startup_status_for(&self.cfg_snapshot.provider);
        self.active_lens_label = deps.harness.lens.current().map(|sel| {
            let win = if sel.window_title.is_empty() {
                "selected region".to_string()
            } else {
                truncate(&sel.window_title, 28)
            };
            format!("Dive Lens ({:?}) · {}", sel.mode, win)
        });
        if self.selected_run_id.is_none() || self.live_status.running || self.runs.last().map(|r| &r.run_id) != prior.as_ref() {
            if let Some(last) = self.runs.last() {
                self.selected_run_id = Some(last.run_id.clone());
            }
        }
    }

    fn copy_text(&mut self, payload: &str, label: &str) {
        match arboard::Clipboard::new().and_then(|mut cb| cb.set_text(payload.to_string())) {
            Ok(_) => self.toast = Some(format!("Copied {} to clipboard", label)),
            Err(e) => self.toast = Some(format!("Clipboard error: {}", e)),
        }
    }

    fn handle_goal_changed(&mut self) {
        if self.goal_edit.text.trim().is_empty() {
            self.text_steerer.reset();
            self.text_session = glide_voice::next_session();
            return;
        }
        if !self.live_word_steer { return; }
        if let SteerDecision::EmitPartial { full, delta, word_count, .. } =
            self.text_steerer.on_partial(&self.goal_edit.text, true)
        {
            if let Some(deps) = &self.deps {
                deps.hub.send(SteerEvent::text_partial(full, delta, word_count).in_session(self.text_session));
            }
        }
    }

    fn submit_goal(&mut self) {
        let raw = self.goal_edit.text.trim();
        if raw.is_empty() { return; }
        if let Some(commands) = glide_core::app_command::parse(raw).filter(|_| !self.text_steerer.has_started()) {
            if let Some(deps) = &self.deps {
                deps.hub.send_app_commands(&commands);
            }
            self.goal_edit = TextEdit::new("");
            return;
        }
        if let SteerDecision::Finalize { full, word_count, .. } = self.text_steerer.on_final(raw) {
            if let Some(deps) = &self.deps {
                deps.hub.send(SteerEvent::text_final(full, word_count).in_session(self.text_session));
            }
        }
        self.tab = ActiveTab::Timeline;
        self.text_session = glide_voice::next_session();
        self.goal_edit = TextEdit::new("");
    }

    fn finish_setup(&mut self, settings: bool) {
        let path = welcome_marker();
        if let Err(err) = std::fs::create_dir_all(path.parent().unwrap()).and_then(|_| std::fs::write(path, "1")) {
            self.toast = Some(format!("Could not remember setup: {err}"));
        }
        self.setup_page = None;
        self.tab = if settings { ActiveTab::Models } else { ActiveTab::Timeline };
        self.settings_page = 0;
    }

    fn connect_provider(&mut self, kind: ProviderKind, installed: bool, logout: bool) {
        let (Some(deps), Some(handle)) = (self.deps.clone(), self.app_handle.clone()) else { return };
        if self.connecting.is_some() || deps.harness.status().running { return; }
        if logout && self.signout_confirm.as_ref() != Some(&kind) {
            self.signout_confirm = Some(kind.clone());
            self.connection_note = Some(if self.cfg_snapshot.account(&kind).is_none() {
                format!("Sign out of the shared {} CLI? This affects other apps using it.", kind.short_name())
            } else {
                format!("Sign out of this {} account?", kind.short_name())
            });
            return;
        }
        self.signout_confirm = None;
        self.logging_out = logout;
        self.discovery_version += 1;
        self.discovering_providers = false;
        self.connection_note = if kind == ProviderKind::Pi {
            Some("Use /login or /logout in Pi, then close the terminal.".into())
        } else { None };
        let id = self.cfg_snapshot.account_id(&kind);
        let engine = deps.harness.providers.for_account(id);
        self.connecting = Some(kind.clone());
        let onboarding = self.setup_page.is_some();
        deps.runtime.spawn(async move {
            engine.disconnect(&kind).await;
            let result = crate::dependencies::setup(&kind, installed, id, logout).await;
            engine.disconnect(&kind).await;
            let list = probe_all_providers(false).await;
            handle.update(move |s, _| {
                s.connecting = None;
                s.logging_out = false;
                s.providers = list;
                if result.is_ok() && installed { s.reset_session(); }
                if onboarding && result.is_ok() && s.setup_page.is_some() {
                    if s.providers.iter().any(|p| p.kind == kind && p.installed) {
                        s.choose_account(kind, id);
                    }
                }
                s.connection_note = match result {
                    Ok(_) if installed && !logout => {
                        s.prewarm_selected_provider();
                        s.trigger_provider_discovery(true);
                        None
                    }
                    other => Some(other.unwrap_or_else(|e| format!("{e:#}"))),
                };
            });
        });
    }

    fn check_updates(&mut self) {
        let (Some(deps), Some(handle)) = (self.deps.clone(), self.app_handle.clone()) else { return };
        if self.checking { return; }
        self.checking = true;
        deps.runtime.spawn(async move {
            let result = crate::updates::check().await;
            handle.update(move |s, _| {
                s.checking = false;
                s.update_status = result.unwrap_or_else(|e| format!("Check failed · {e}"));
            });
        });
    }

    fn restart_for_update(&mut self) {
        if let (Some(deps), Some(app)) = (&self.deps, &self.app_handle) {
            if deps.harness.status().running || deps.voice.is_listening() || self.test_running || self.connecting.is_some() || self.installing.is_some() {return;}
            crate::updates::restart();
            app.quit();
        }
    }

    /// Switch the recognition language. A model that is not on disk yet only offers its download.
    fn choose_speech_model(&mut self, model: SpeechModel) {
        if self.installing.is_some() || model == self.speech_model { return; }
        self.speech_model = model;
        self.setup_error = None;
        let path = model.installed_path();
        self.speech_installed = path.is_some();
        if let Some(path) = path {
            self.cfg_snapshot.voice.stt_model_path = path;
            self.activate_speech_model("active");
        }
    }

    fn activate_speech_model(&mut self, status: &str) {
        let label = self.speech_model.label();
        self.cfg_snapshot.voice.enabled = true;
        self.speech_installed = true;
        self.commit_config(true);
        if let Some(d) = &self.deps {
            d.voice.reload(self.cfg_snapshot.voice.clone());
            self.voice_ui.last_error = None;
            self.voice_ui.backend_label = format!("Loading {label}…");
        }
        self.toast = Some(format!("{label} {status}"));
    }

    fn install_voice(&mut self) {
        let (Some(deps), Some(handle)) = (self.deps.clone(), self.app_handle.clone()) else { return };
        if self.installing.is_some() { return; }
        let model = self.speech_model;
        let dll_path = std::path::Path::new(&self.cfg_snapshot.voice.transcribe_dll_path);
        let vad_path = std::path::Path::new(&self.cfg_snapshot.voice.vad_model_path);
        let dll_supports_cohere2 = self.cfg_snapshot.voice.transcribe_dll_path.contains("voice-0.6")
            || self.voice_ui.backend_label.contains("0.6.");
        let runtime_ready = dll_path.is_file()
            && vad_path.is_file()
            && (model != SpeechModel::Cohere2Nano || dll_supports_cohere2);
        self.installing = Some(0);
        self.setup_error = None;
        deps.runtime.spawn(async move {
            let result = if runtime_ready {
                let p = crate::install::download_model(model, |percent| {
                    handle.update(move |s, _| { s.installing = Some(percent); });
                }).await;
                p.map(|model_path| (None, Some(model_path)))
            } else {
                async {
                    crate::dependencies::speech_runtime().await?;
                    let dir = crate::install::folder()?;
                    crate::install::download(&dir, model, |percent| {
                        handle.update(move |s, _| { s.installing = Some(percent); });
                    }).await?;
                    Ok::<_, anyhow::Error>((Some(dir), None))
                }.await
            };
            handle.update(move |s, _| {
                s.installing = None;
                match result {
                    Ok((Some(dir), _)) => {
                        crate::install::configure(&mut s.cfg_snapshot.voice, &dir, model);
                        s.activate_speech_model("installed and active");
                    }
                    Ok((None, Some(model_path))) => {
                        s.cfg_snapshot.voice.stt_model_path = model_path.to_string_lossy().into_owned();
                        s.activate_speech_model("installed and active");
                    }
                    Ok((None, None)) => {}
                    Err(e) => s.setup_error = Some(format!("{e:#}")),
                }
            });
        });
    }

    fn test_current_byok(&mut self) {
        let (Some(deps), Some(handle)) = (self.deps.clone(), self.app_handle.clone()) else { return };
        if self.byok_testing { return; }
        self.commit_config(true);
        let kind = self.cfg_snapshot.provider.clone();
        let byok = self.cfg_snapshot.api().clone();
        let model = self.cfg_snapshot.model.clone();
        self.byok_testing = true;
        self.byok_test_status = None;
        deps.runtime.spawn(async move {
            let res = test_byok_connection(&kind, &byok, &model).await;
            handle.update(move |s, _| {
                s.byok_testing = false;
                match res {
                    Ok(msg) => {
                        s.byok_test_status = Some((true, msg.clone()));
                        s.toast = Some(msg);
                    }
                    Err(e) => {
                        let emsg = format!("{e:#}");
                        s.byok_test_status = Some((false, emsg.clone()));
                        s.toast = Some(emsg);
                    }
                }
            });
        });
    }

    fn start_recording_hotkey(&mut self) {
        self.recording_hotkey = !self.recording_hotkey;
        self.hotkey_error = None;
        if self.recording_hotkey {
            self.toast = Some("Press your new shortcut combination (Esc to cancel)".into());
        }
    }

    fn apply_recorded_hotkey(&mut self, chord: String) {
        self.recording_hotkey = false;
        self.hotkey_error = None;
        if self.deps.is_some() {
            if let Err(e) = crate::notch::rebind(&self.cfg_snapshot.hotkeys.toggle_notch, &chord) {
                let msg = e.to_string();
                self.hotkey_error = Some(msg.clone());
                self.toast = Some(msg);
                return;
            }
        }
        self.cfg_snapshot.hotkeys.toggle_notch = chord.clone();
        self.hotkey_edit = TextEdit::new(&chord);
        self.commit_config(true);
        self.toast = Some(format!("Shortcut updated · {}", chord));
    }

    fn prewarm_selected_provider(&self) {
        let Some(ref deps) = self.deps else { return };
        let providers = deps.harness.providers.for_account(self.cfg_snapshot.account_id(&self.cfg_snapshot.provider));
        let kind = self.cfg_snapshot.provider.clone();
        let model = self.cfg_snapshot.model.clone();
        let effort = self.cfg_snapshot.reasoning_effort;
        deps.runtime.spawn(async move {
            let _ = providers
                .warm_up_session(kind, &model, effort, glide_agent::system_prompt())
                .await;
        });
    }

    fn toggle_voice(&mut self) {
        if !self.voice_ui.ready {
            self.tab = ActiveTab::Models;
            self.settings_page = 1;
            return;
        }
        if let Some(ref deps) = self.deps {
            deps.voice.toggle_listening();
            crate::notch::wake();
            self.voice_ui = deps.voice.ui_state();
        }
    }

    fn select_microphone(&mut self, device: Option<String>) {
        self.cfg_snapshot.voice.input_device = device.clone();
        if let Some(ref deps) = self.deps {
            deps.voice.set_input_device(device.clone());
            crate::notch::wake();
            self.voice_ui = deps.voice.ui_state();
        }
        self.commit_config(true);
        self.toast = Some(format!(
            "Microphone · {}",
            device.as_deref().unwrap_or("System default")
        ));
    }

    fn refresh_microphones(&mut self) {
        self.input_devices = list_input_devices();
        self.toast = Some(format!("Found {} microphone(s)", self.input_devices.len()));
    }

    fn stop_active(&mut self) {
        if let Some(ref deps) = self.deps {
            let _ = glide_cursor::emergency_release_all_inputs();
            deps.harness.lens.clear();
            deps.hub.request_cancel();
            deps.voice.stop_listening();
            crate::notch::wake();
            self.toast = Some("Stopped execution and muted microphone".into());
        }
    }

    fn clear_memory(&mut self) {
        let store = glide_core::MemoryStore::new_default();
        match store.clear_all() {
            Ok(_) => {
                if let Some(ref deps) = self.deps {
                    deps.new_session_signal.store(true, Ordering::SeqCst);
                }
                self.toast = Some("Cleared saved memory, scratchpad, session log, and recent tabs".into());
            }
            Err(e) => {
                self.toast = Some(format!("Could not clear memory: {e:#}"));
            }
        }
    }

    fn clear_lens(&mut self) {
        if let Some(ref deps) = self.deps {
            deps.harness.lens.clear();
        }
        self.active_lens_label = None;
        self.toast = Some("Cleared Dive Lens selection".into());
    }

    fn check_network_now(&mut self) {
        let (Some(deps), Some(handle)) = (self.deps.clone(), self.app_handle.clone()) else {
            return;
        };
        if self.network_checking {
            return;
        }
        self.network_checking = true;
        let cfg = self.cfg_snapshot.clone();
        let rt = deps.runtime.clone();
        rt.spawn(async move {
            let snap = deps.harness.refresh_network_status(&cfg, true).await;
            crate::notch::wake();
            let summary = match &snap.status {
                glide_core::NetworkStatus::Healthy { rtt_ms } => format!("Online · {} ms", rtt_ms),
                glide_core::NetworkStatus::Degraded { rtt_ms, loss_pct, .. } => {
                    format!("Slow network · {} ms ({}% loss)", rtt_ms, loss_pct)
                }
                glide_core::NetworkStatus::Offline { .. } => {
                    "Offline · no internet reachability".into()
                }
                glide_core::NetworkStatus::Unknown => "Not checked".into(),
            };
            let toast = snap.user_prompt().unwrap_or_else(|| format!("Internet healthy ({})", summary));
            handle.update(move |s, _| {
                s.network_checking = false;
                s.network_summary = Some(summary);
                s.toast = Some(toast);
                s.sync_from_live();
            });
        });
    }

    /// Hides the window to the tray when that setting is on. Returns `false` when the window
    /// should close as usual, including when there is no tray icon to bring it back.
    fn hide_to_tray(&self, tray_ready: bool) -> bool {
        let Some(app) = &self.app_handle else { return false };
        if !self.cfg_snapshot.close_to_tray || !tray_ready {
            return false;
        }
        app.hide();
        true
    }

    fn commit_config(&mut self, save_to_disk: bool) {
        self.cfg_snapshot.model = self.model_edit.text.trim().to_string();
        self.cfg_snapshot.normalize_model_variant();
        self.model_edit = TextEdit::new(&self.cfg_snapshot.model);
        self.cfg_snapshot.save_model();
        let api = self.cfg_snapshot.accounts.iter_mut()
            .find(|a| a.kind.is_byok() && a.kind == self.cfg_snapshot.provider && a.selected)
            .map_or(&mut self.cfg_snapshot.byok, |a| &mut a.api);
        api.openai_api_key = self.openai_key_edit.text.trim().to_string();
        api.openai_base_url = self.openai_url_edit.text.trim().to_string();
        api.anthropic_api_key = self.anthropic_key_edit.text.trim().to_string();
        api.anthropic_base_url = self.anthropic_url_edit.text.trim().to_string();
        api.gemini_api_key = self.gemini_key_edit.text.trim().to_string();
        api.gemini_base_url = self.gemini_url_edit.text.trim().to_string();

        if let Some(ref deps) = self.deps {
            let account = self.cfg_snapshot.account_id(&self.cfg_snapshot.provider);
            deps.harness
                .providers
                .for_account(account)
                .invalidate_readiness(&self.cfg_snapshot.provider);
            *deps.config.write() = self.cfg_snapshot.clone();
            crate::notch::wake();
        }
        if save_to_disk {
            match self.cfg_snapshot.save() {
                Ok(_) => self.toast = Some("Saved settings".into()),
                Err(e) => self.toast = Some(format!("Save error: {}", e)),
            }
        }
    }

    fn trigger_provider_discovery(&mut self, live: bool) {
        let Some(deps) = self.deps.clone() else { return };
        let Some(handle) = self.app_handle.clone() else { return };
        self.discovery_version += 1;
        let version = self.discovery_version;
        self.discovering_providers = true;
        if live {
            self.toast = Some("Probing installed CLIs via ACP / app-server...".into());
        }
        deps.runtime.spawn(async move {
            let list = probe_all_providers(live).await;
            handle.update(move |s, _| {
                if version != s.discovery_version { return; }
                s.providers = list;
                s.connection_note = None;
                s.discovering_providers = false;
                if live {
                    s.toast = Some("Discovered live subscription models".into());
                }
            });
        });
    }

    fn run_deterministic_sandbox(&mut self) {
        let Some(deps) = self.deps.clone() else { return };
        let Some(handle) = self.app_handle.clone() else { return };
        if self.test_running {
            return;
        }
        self.test_running = true;
        let cfg = deps.config.read().clone();
        let rt = deps.runtime.clone();
        rt.spawn(async move {
            let res = run_sandbox_deterministic_tests(&deps.harness, &cfg).await;
            handle.update(move |s, _| {
                s.test_results.extend(res);
                s.test_running = false;
            });
        });
    }

    fn run_single_test(&mut self, name: &'static str, goal: String, mode: TestMode) {
        let Some(deps) = self.deps.clone() else { return };
        let Some(handle) = self.app_handle.clone() else { return };
        if self.test_running {
            return;
        }
        self.test_running = true;
        let cfg = deps.config.read().clone();
        let rt = deps.runtime.clone();
        rt.spawn(async move {
            let res = run_test_case(&deps.harness, &cfg, name, goal, mode).await;
            handle.update(move |s, _| {
                s.test_results.push(res);
                s.test_running = false;
                s.sync_from_live();
            });
        });
    }
}

fn inter_style(size: f32, weight: f32) -> TextStyle {
    TextStyle::new(size, weight).tracking(size * glide_cursor::typography::TRACKING)
}

fn zinc_kit() -> Kit {
    let mut k = rune_theme_opencode::kit(true).clone();
    let ty = &mut k.ty;
    for style in [&mut ty.ui, &mut ty.ui_medium, &mut ty.ui_compact, &mut ty.small,
        &mut ty.small_medium, &mut ty.body, &mut ty.body_medium, &mut ty.text_small,
        &mut ty.text_small_medium, &mut ty.text_xsmall, &mut ty.text_xsmall_medium, &mut ty.mono] {
        *style = inter_style(style.size, style.weight).lh(style.line_height);
    }
    k.c.page = bg_void();
    k.c.bg_base = bg_surface();
    k.c.bg_deep = bg_code();
    k.c.layer_01 = bg_surface();
    k.c.layer_02 = bg_elevated();
    k.c.layer_03 = bg_hover();
    k.c.layer_04 = Color::srgb(0x303033);
    k.c.bg_button_neutral = bg_elevated();
    k.c.bg_contrast = Color::srgb(0xFAFAFA);
    k.c.text_contrast = Color::srgb(0x0A0A0A);
    k.c.icon_contrast = Color::srgb(0x0A0A0A);
    k.c.border_muted = Color::srgb(0x202022);
    k.c.border_base = border_subtle();
    k.c.border_strong = border_strong();
    k.c.border_focus = text_primary();
    k.c.text_base = text_primary();
    k.c.text_muted = text_muted();
    k.c.text_faint = text_dim();
    k.c.bg_accent = text_primary();
    k.c.text_accent = text_primary();
    k.c.icon_base = text_primary();
    k.c.icon_muted = text_muted();
    k.c.icon_accent = text_primary();
    k
}

fn welcome_marker() -> std::path::PathBuf {
    AppConfig::config_path().with_file_name("welcome-v1")
}

fn welcome(s: &CompanionState, page: usize, k: &Kit) -> El {
    let mut center = col().w_full().grow(1.).center().gap(14.);
    let heading = |title: &str| text(title.to_owned()).font(inter_style(34., 600.).lh(46.)).color(text_primary());
    let note = |line: &str| text(line.to_owned()).font(inter_style(14., 420.).lh(21.)).color(text_muted());
    let next = |label: &'static str, id: &'static str, page| Button::new(label)
        .control_size(ControlSize::Large).variant(if page == 2 && !s.voice_ui.ready { ButtonVariant::GhostMuted } else { ButtonVariant::Contrast })
        .on_press(move |s: &mut CompanionState| s.setup_page = Some(page)).build(k).key(id);
    match page {
        0 => {
            let t = s.intro_seconds;
            let light = 1. - (1. - (t / 1.25).clamp(0., 1.)).powi(4);
            let write = ((t - 0.16) / 1.18).clamp(0., 1.);
            let fade = ((t - 0.84) / 0.52).clamp(0., 1.);
            center = center.child(crate::art::light(770., light))
                .child(crate::art::signature(write))
                .child(text("GLIDE").font(inter_style(60., 630.).lh(72.)).color(text_primary()).opacity(fade))
                .child(note("Speak a task. Watch it happen. Change your mind as you go.").opacity(fade))
                .child(el().h(16.))
                .child(next("Get started", "intro-go", 1));
        }
        1 => {
            center = center.child(crate::art::light(470., 1.))
                .child(heading("Give your computer a voice command."))
                .child(note("Speech is transcribed locally on this computer. Cohere Transcribe 2 Nano (14 languages) is the recommended default."))
                .child(note("Commands and screen context go to your chosen model for planning."))
                .child(el().h(6.))
                .child(
                    SegmentedControl::new(
                        &SpeechModel::ALL.map(SpeechModel::languages),
                        SpeechModel::ALL.iter().position(|m| *m == s.speech_model),
                    )
                    .key("welcome-speech-model")
                    .fit()
                    .on_pick(|s: &mut CompanionState, idx: usize, _| s.choose_speech_model(SpeechModel::ALL[idx]))
                    .build(k),
                )
                .child(el().h(6.))
                .child(voice_setup(s, k))
                .child(el().h(8.))
                .child(next(if s.voice_ui.ready { "Continue" } else { "Continue with text" }, "voice-next", 2));
        }
        _ => {
            let mut choices = row().gap(10.).items_center();
            for provider in s.providers.iter().filter(|p| matches!(p.kind, ProviderKind::Antigravity | ProviderKind::Codex)) {
                choices = choices.child(provider_button(s, provider, k, "welcome"));
            }
            let available = s.providers.iter().any(|p| p.kind == s.cfg_snapshot.provider && p.installed);
            center = center.child(logo(84.)).child(heading("You’re in control."))
                .child(note(&format!("{} toggles the microphone. {} ends the task.", s.cfg_snapshot.hotkeys.toggle_notch,
                    if s.cfg_snapshot.hide_notch { "Esc" } else { "Stop on the notch" })))
                .child(note("Try saying “Open YouTube” or type a command below the timeline."))
                .child(el().h(12.))
                .child(note(&format!("{}  ·  {}", s.cfg_snapshot.model_pill_label(),
                    if available { "Provider detected" } else { "Choose one provider to get started" })))
                .child(choices)
                .child(text(s.connection_note.clone().unwrap_or_else(||
                    format!("{} Sign in with your own account.", crate::dependencies::INSTALL_NOTE).into()))
                    .w(560.).wrap().font(inter_style(12., 400.).lh(17.)).color(text_muted()))
                .child(row().gap(12.).items_center()
                    .child(Button::new("Choose model").variant(ButtonVariant::Neutral).control_size(ControlSize::Large)
                        .on_press(|s: &mut CompanionState| s.finish_setup(true)).build(k).key("choose-model"))
                    .child(Button::new("Open GLIDE").variant(ButtonVariant::Contrast).control_size(ControlSize::Large)
                        .on_press(|s: &mut CompanionState| s.finish_setup(false)).build(k).key("finish")));
        }
    }
    let mut dots = row().w_full().h(68.).center().gap(6.);
    for i in 0..3 {
        dots = dots.child(el().size(if page == i { 20. } else { 6. }, 6.).radius(3.)
            .fill(if page == i { text_primary() } else { border_strong() }));
    }
    col().w_full().h_full().fill(bg_void())
        .child(row().w_full().h(68.).px(24.).justify_between().items_center()
            .child(Button::new("Back").variant(ButtonVariant::GhostMuted).disabled(page == 0)
                .on_press(move |s: &mut CompanionState| s.setup_page = Some(page.saturating_sub(1)))
                .build(k).key("intro-back").opacity(if page == 0 { 0. } else { 1. }))
            .child(Button::new("Skip setup").variant(ButtonVariant::GhostMuted)
                .on_press(|s: &mut CompanionState| s.finish_setup(false)).build(k).key("intro-skip")))
        .child(center).child(dots)
}

fn build_custom_titlebar(s: &CompanionState) -> El {
    let win_btn = |key: &'static str, ic: &'static Icon, hover_bg: Color, label: &'static str| {
        row()
            .key(key)
            .w(42.0)
            .h(34.0)
            .center()
            .fill(Color::TRANSPARENT)
            .hover(hover_bg)
            .role("button")
            .label(label)
            .child(icon(ic, 12.5).color(text_muted()))
    };

    let status_pill = if s.recording_hotkey {
        row()
            .px(8.0)
            .py(2.0)
            .radius(5.0)
            .fill(text_primary().alpha(0.14))
            .border(1.0, text_primary().alpha(0.55))
            .child(
                text("Recording shortcut · Press keys (Esc to cancel)")
                    .font(inter_style(10.5, 500.0).lh(13.0))
                    .color(text_primary()),
            )
    } else if let Some(ref cli_boot) = s.cli_startup {
        row()
            .px(8.0)
            .py(2.0)
            .radius(5.0)
            .fill(bg_elevated())
            .border(1.0, border_strong())
            .child(
                text(format!("First-time startup · {cli_boot}"))
                    .font(inter_style(10.5, 550.0).lh(13.0))
                    .color(text_primary()),
            )
    } else {
        el()
    };

    let kill_switch = if s.live_status.running || s.voice_ui.listening {
        row()
            .key("titlebar-kill-switch")
            .h(22.0)
            .px(10.0)
            .mr(8.0)
            .gap(5.0)
            .items_center()
            .radius(6.0)
            .fill(text_primary())
            .hover(Color::srgb(0xD4D4D8))
            .role("button")
            .label("Stop execution and mic")
            .on_press(|s: &mut CompanionState| s.stop_active())
            .child(icon(&ICON_STOP, 10.5).color(bg_void()))
            .child(
                text("Stop")
                    .font(inter_style(11.0, 650.0).lh(13.0))
                    .color(bg_void()),
            )
    } else {
        el()
    };

    row()
        .key("custom-titlebar")
        .w_full()
        .h(34.0)
        .fill(bg_void())
        .border_sides([0.0, 0.0, 1.0, 0.0], border_subtle())
        .items_center()
        .child(
            row()
                .grow(1.0)
                .h_full()
                .px(12.0)
                .gap(8.0)
                .items_center()
                .window_drag()
                .child(logo(16.0))
                .child(
                    text("GLIDE")
                        .font(inter_style(11.5, 550.0).lh(14.0))
                        .color(text_muted()),
                )
                .child(el().w(8.0))
                .child(status_pill)
                .child(el().grow(1.0)),
        )
        .child(kill_switch)
        .child(
            win_btn("win-min", &ICON_WIN_MIN, bg_hover(), "Minimize")
                .on_press(|_: &mut CompanionState, tx: &mut Tx| tx.minimize()),
        )
        .child(
            win_btn("win-max", &ICON_WIN_MAX, bg_hover(), "Maximize")
                .on_press(|_: &mut CompanionState, tx: &mut Tx| tx.toggle_maximized()),
        )
        .child(
            win_btn("win-close", &ICON_WIN_CLOSE, Color::srgb(0xB91C1C), "Close")
                .on_press(|s: &mut CompanionState, tx: &mut Tx| {
                    // `close_window` skips the close-request hook, so check here as well.
                    if !s.hide_to_tray(crate::notch::tray_ready()) {
                        tx.close_window();
                    }
                }),
        )
}

fn speech_model_banner(s: &CompanionState, k: &Kit) -> Option<El> {
    if s.speech_installed && s.installing.is_none() {
        return None;
    }
    let model = s.speech_model.label();
    let content = if let Some(p) = s.installing {
        row()
            .w_full()
            .items_center()
            .justify_between()
            .gap(12.0)
            .child(
                text(format!("Installing {model} STT · {p}%"))
                    .font(inter_style(12.0, 500.0).lh(15.0))
                    .color(text_primary()),
            )
            .child(
                row()
                    .w(160.0)
                    .h(5.0)
                    .radius(2.5)
                    .fill(bg_hover())
                    .child(el().w(1.6 * p as f32).h(5.0).radius(2.5).fill(text_primary())),
            )
    } else {
        row()
            .w_full()
            .items_center()
            .justify_between()
            .gap(12.0)
            .child(
                col()
                    .grow(1.0)
                    .shrink()
                    .min_w(0.0)
                    .gap(2.0)
                    .child(
                        text(format!("{model} voice model not installed"))
                            .font(inter_style(12.5, 600.0).lh(16.0))
                            .color(text_primary()),
                    )
                    .child(
                        text(
                            s.setup_error
                                .clone()
                                .unwrap_or_else(|| format!("{} speech recognition on this computer ({} MB).",
                                    s.speech_model.languages(), crate::install::download_mb(s.speech_model, true))),
                        )
                        .font(inter_style(11.5, 400.0).lh(15.0))
                        .color(text_muted())
                        .truncate(),
                    ),
            )
            .child(
                Button::new(&format!("Install {model}"))
                    .variant(ButtonVariant::Contrast)
                    .control_size(ControlSize::Small)
                    .on_press(|s: &mut CompanionState| s.install_voice())
                    .build(k)
                    .key("banner-install-speech"),
            )
    };

    Some(
        row()
            .w_full()
            .px(24.0)
            .pt(12.0)
            .child(
                row()
                    .w_full()
                    .px(14.0)
                    .py(10.0)
                    .radius(10.0)
                    .fill(bg_surface())
                    .border(1.0, border_strong())
                    .child(content),
            ),
    )
}

pub fn view(s: &CompanionState, _cx: &mut Cx<CompanionState>) -> El {
    let k = zinc_kit();

    let inner = if let Some(page) = s.setup_page {
        welcome(s, page, &k)
    } else {
        let mut main_col = col().grow(1.0).shrink().min_w(0.0).h_full().fill(bg_void());
        if let Some(banner) = speech_model_banner(s, &k) {
            main_col = main_col.child(banner);
        }
        main_col = main_col.child(match s.tab {
            ActiveTab::Timeline => col()
                .w_full()
                .grow(1.0)
                .shrink()
                .min_h(0.0)
                .child(build_timeline_pane(s, &k))
                .child(build_top_composer(s, &k)),
            ActiveTab::Models => build_models_pane(s, &k),
            ActiveTab::Tests => build_timeline_pane(s, &k),
        });
        row()
            .w_full()
            .grow(1.0)
            .shrink()
            .min_h(0.0)
            .fill(bg_void())
            .child(build_sidebar(s, &k))
            .child(main_col)
    };

    col()
        .w_full()
        .h_full()
        .fill(bg_void())
        .child(build_custom_titlebar(s))
        .child(inner.grow(1.0).shrink().min_h(0.0))
}

fn build_sidebar(s: &CompanionState, k: &Kit) -> El {
    // Brand header: GLIDE PNG logo + GLIDE, then Model · Effort on row 1 and Provider on row 2
    let brand = row()
        .w_full()
        .px(16.0)
        .py(18.0)
        .gap(11.0)
        .items_center()
        .child(logo(36.0))
        .child(
            col()
                .grow(1.0)
                .shrink()
                .min_w(0.0)
                .gap(2.0)
                .child(
                    text("GLIDE")
                        .font(inter_style(15.5, 640.0).lh(19.0))
                        .color(text_primary()),
                )
                .child(
                    text(s.cfg_snapshot.model_effort_label())
                        .font(inter_style(11.5, 500.0).lh(14.0))
                        .color(text_muted())
                        .truncate(),
                )
                .child(
                    text(s.cfg_snapshot.provider.short_name())
                        .font(inter_style(10.5, 450.0).lh(13.0))
                        .color(text_dim())
                        .truncate(),
                ),
        );

    let nav_item = |label: &'static str, ic: &'static Icon, tab: ActiveTab, key: &'static str| {
        let active = s.tab == tab;
        row()
            .key(key)
            .w_full()
            .h(34.0)
            .px(12.0)
            .gap(10.0)
            .items_center()
            .radius(7.0)
            .fill(if active { bg_elevated() } else { Color::TRANSPARENT })
            .border(1.0, if active { border_strong() } else { Color::TRANSPARENT })
            .hover(bg_hover())
            .on_press(move |s: &mut CompanionState| s.tab = tab)
            .child(icon(ic, 14.0).color(if active { text_primary() } else { text_muted() }))
            .child(
                text(label)
                    .font(inter_style(13.0, if active { 600.0 } else { 400.0 }).lh(16.0))
                    .color(if active { text_primary() } else { text_muted() }),
            )
    };

    // Clean focused navigation (Tests tab hidden)
    let nav = col()
        .w_full()
        .px(10.0)
        .gap(3.0)
        .child(nav_item("Timeline", &ICON_TIMELINE, ActiveTab::Timeline, "nav-timeline"))
        .child(nav_item("Settings", &ICON_MODELS, ActiveTab::Models, "nav-models"));

    // Recent Runs list
    let mut runs_list = col().w_full().gap(4.0);
    if s.runs.is_empty() {
        runs_list = runs_list.child(
            text("No recent runs")
                .font(inter_style(11.5, 400.0).lh(16.0))
                .color(text_dim())
                .wrap()
                .px(6.0)
                .py(8.0),
        );
    } else {
        for run in s.runs.iter().rev().take(24) {
            let rid = run.run_id.clone();
            let selected = s.selected_run_id.as_deref() == Some(run.run_id.as_str());
            let dot = if run.success.is_none() { text_primary() } else { text_dim() };
            let commands = run.events.iter().filter(|e| e.kind == TraceEventKind::RunStarted).count();
            let meta = if commands > 1 {
                format!("{commands} commands  ·  {:.1} s", run.total_ms.unwrap_or(0) as f64 / 1000.)
            } else {
                format!("{}  ·  {:.1} s", short_model(&run.model), run.total_ms.unwrap_or(0) as f64 / 1000.)
            };
            runs_list = runs_list.child(
                col()
                    .key(format!("run-{}", run.run_id))
                    .w_full()
                    .px(10.0)
                    .py(8.0)
                    .gap(3.0)
                    .radius(7.0)
                    .fill(if selected { bg_elevated() } else { Color::TRANSPARENT })
                    .border(
                        1.0,
                        if selected {
                            text_primary().alpha(0.32)
                        } else {
                            Color::TRANSPARENT
                        },
                    )
                    .hover(bg_hover())
                    .on_press(move |s: &mut CompanionState| {
                        s.selected_run_id = Some(rid.clone());
                        s.tab = ActiveTab::Timeline;
                    })
                    .child(
                        row()
                            .w_full()
                            .gap(7.0)
                            .items_center()
                            .child(el().size(6.0, 6.0).radius(3.0).fill(dot))
                            .child(
                                text(truncate(&run.goal, 26))
                                    .font(inter_style(12.2, 500.0).lh(15.0))
                                    .color(if selected { text_primary() } else { text_muted() })
                                    .truncate()
                                    .grow(1.0)
                                    .shrink()
                                    .min_w(0.0),
                            ),
                    )
                    .child(
                        text(meta)
                            .font(inter_style(10.5, 400.0).lh(13.0))
                            .color(text_dim())
                            .pl(13.0)
                            .truncate(),
                    ),
            );
        }
    }

    // Bottom nav bar: clickable shortcut recorder right from the sidebar footer!
    let shortcut_pill = row()
        .key("footer-hotkey-recorder")
        .w_full()
        .px(10.0)
        .py(8.0)
        .gap(8.0)
        .items_center()
        .radius(8.0)
        .fill(if s.recording_hotkey {
            text_primary().alpha(0.14)
        } else {
            bg_elevated()
        })
        .border(
            1.0,
            if s.recording_hotkey {
                text_primary().alpha(0.75)
            } else {
                border_subtle()
            },
        )
        .hover(bg_hover())
        .on_press(|s: &mut CompanionState| s.start_recording_hotkey())
        .child(icon(&ICON_MIC, 14.0).color(if s.recording_hotkey {
            text_primary()
        } else {
            text_muted()
        }))
        .child(
            col()
                .grow(1.0)
                .shrink()
                .min_w(0.0)
                .gap(1.0)
                .child(
                    text(if s.recording_hotkey {
                        "Press keys…".to_string()
                    } else {
                        s.cfg_snapshot.hotkeys.toggle_notch.clone()
                    })
                    .font(inter_style(11.5, 550.0).lh(14.0))
                    .color(if s.recording_hotkey {
                        text_primary()
                    } else {
                        text_muted()
                    })
                    .truncate(),
                )
                .child(
                    text(if s.recording_hotkey {
                        "Esc to cancel"
                    } else {
                        "Click to change shortcut"
                    })
                    .font(inter_style(9.5, 450.0).lh(12.0))
                    .color(text_dim()),
                ),
        );

    let footer = if crate::updates::ready() {
        col()
            .w_full()
            .px(12.0)
            .py(12.0)
            .gap(8.0)
            .child(
                Button::new("Update ready")
                    .on_press(|s: &mut CompanionState| {
                        s.tab = ActiveTab::Models;
                        s.settings_page = 4;
                    })
                    .build(k)
                    .key("show-updates"),
            )
            .child(shortcut_pill)
    } else {
        row().w_full().px(12.0).py(12.0).child(shortcut_pill)
    };

    let _ = k;
    col()
        .w(224.0)
        .h_full()
        .fill(bg_sidebar())
        .border_sides([0.0, 1.0, 0.0, 0.0], border_subtle())
        .child(brand)
        .child(nav)
        .child(el().w_full().h(1.0).my(12.0).fill(border_subtle()))
        .child(
            row()
                .w_full()
                .px(16.0)
                .pb(6.0)
                .items_center()
                .justify_between()
                .child(
                    text("RECENT")
                        .font(inter_style(10.0, 600.0).lh(12.0))
                        .color(text_dim()),
                )
                .child(
                    row()
                        .gap(4.0)
                        .items_center()
                        .child(
                            el()
                                .key("clear-memory-sidebar-btn")
                                .px(6.0)
                                .py(2.0)
                                .radius(4.0)
                                .hover(bg_hover())
                                .on_press(|s: &mut CompanionState| s.clear_memory())
                                .child(
                                    text("Clear")
                                        .font(inter_style(10.0, 500.0).lh(12.0))
                                        .color(text_dim()),
                                ),
                        )
                        .child(
                            el()
                                .key("new-session-btn")
                                .px(6.0)
                                .py(2.0)
                                .radius(4.0)
                                .hover(bg_hover())
                                .on_press(|s: &mut CompanionState| {
                                    if let Some(ref d) = s.deps {
                                        d.new_session_signal.store(true, Ordering::SeqCst);
                                        s.toast = Some("Next command starts a fresh session (memory .md persists)".into());
                                    }
                                })
                                .child(
                                    text("+ New")
                                        .font(inter_style(10.0, 500.0).lh(12.0))
                                        .color(text_muted()),
                                ),
                        ),
                ),
        )
        .child(
            runs_list
                .px(8.0)
                .grow(1.0)
                .shrink()
                .min_h(0.0)
                .scroll(ScrollSpec::default()),
        )
        .child(footer)
}

fn build_top_composer(s: &CompanionState, k: &Kit) -> El {
    let run_skin = ButtonSkin::for_variant(k, ButtonVariant::Contrast)
        .fill(text_primary())
        .ink(Color::srgb(0x080808))
        .icon(Color::srgb(0x080808));

    let mic_skin = if s.voice_ui.listening {
        ButtonSkin::for_variant(k, ButtonVariant::Contrast)
            .fill(text_primary().alpha(0.18))
            .ink(text_primary())
            .icon(text_primary())
            .ring(Some((1.0, text_primary())))
    } else {
        ButtonSkin::for_variant(k, ButtonVariant::Neutral)
            .fill(bg_elevated())
            .ink(text_primary())
            .icon(text_muted())
            .ring(Some((1.0, border_subtle())))
    };

    let input = TextInput::new(&s.goal_edit)
        .width(None)
        .height(36.0)
        .placeholder("What would you like to do?")
        .on_edit(|s: &mut CompanionState| &mut s.goal_edit)
        .on_change(|s: &mut CompanionState, _| s.handle_goal_changed())
        .on_submit(|s: &mut CompanionState, _| s.submit_goal())
        .build(k)
        .label("Command prompt");

    let run_btn = Button::new("Run")
        .control_size(ControlSize::Large)
        .skin(run_skin)
        .on_press(|s: &mut CompanionState| s.submit_goal())
        .build(k)
        .key("btn-run");

    let mic_btn = Button::new(if s.voice_ui.listening { "Listening" } else { "Voice" })
        .icon(&ICON_MIC)
        .control_size(ControlSize::Large)
        .skin(mic_skin)
        .on_press(|s: &mut CompanionState| s.toggle_voice())
        .build(k)
        .key("btn-voice");

    let mut top_row = row()
        .w_full()
        .gap(8.0)
        .items_center()
        .child(el().grow(1.0).shrink().min_w(0.0).child(input))
        .child(mic_btn)
        .child(run_btn);

    if s.live_status.running {
        let stop_btn = Button::new("Stop")
            .icon(&ICON_STOP)
            .variant(ButtonVariant::Contrast)
            .control_size(ControlSize::Large)
            .on_press(|s: &mut CompanionState| s.stop_active())
            .build(k)
            .key("btn-stop");
        top_row = top_row.child(stop_btn);
    }

    let message = if s.live_status.running { Some(&s.live_status.status_text) }
        else if !s.voice_ui.partial_transcript.is_empty() { Some(&s.voice_ui.partial_transcript) }
        else { s.toast.as_ref() };
    let mut panel = col().w_full().px(24.).pb(22.).pt(10.).gap(10.);
    if let Some(ref cli_boot) = s.cli_startup {
        panel = panel.child(
            row()
                .w_full()
                .px(12.)
                .py(8.)
                .gap(8.)
                .items_center()
                .fill(bg_elevated())
                .radius(10.)
                .border(1., border_strong())
                .child(
                    text("CLI STARTUP")
                        .font(inter_style(10.5, 650.))
                        .color(text_primary()),
                )
                .child(
                    text(format!("{cli_boot} First-time CLI boot takes a few seconds — subsequent turns stay warm."))
                        .grow(1.)
                        .shrink()
                        .min_w(0.)
                        .font(inter_style(12., 450.))
                        .color(text_muted())
                        .truncate(),
                ),
        );
    }
    if let Some(ref net_msg) = s.live_status.network_prompt {
        let badge = s
            .live_status
            .network_badge
            .as_deref()
            .unwrap_or("Network notice");
        panel = panel.child(
            row()
                .w_full()
                .px(12.)
                .py(8.)
                .gap(8.)
                .items_center()
                .fill(Color::srgb(0x241B08))
                .radius(10.)
                .border(1., Color::srgb(0x6B4A0E))
                .child(
                    text(badge.to_string())
                        .font(inter_style(11.5, 650.))
                        .color(Color::srgb(0xFBBF24)),
                )
                .child(
                    text(net_msg.clone())
                        .grow(1.)
                        .shrink()
                        .min_w(0.)
                        .font(inter_style(12., 450.))
                        .color(Color::srgb(0xFDE68A))
                        .truncate(),
                ),
        );
    }
    if let Some(ref lens_label) = s.active_lens_label {
        panel = panel.child(
            row()
                .w_full()
                .px(12.)
                .py(7.)
                .gap(8.)
                .items_center()
                .justify_between()
                .fill(Color::srgb(0x111C2D))
                .radius(10.)
                .border(1., Color::srgb(0x2563EB))
                .child(
                    text(lens_label.clone())
                        .grow(1.)
                        .shrink()
                        .min_w(0.)
                        .font(inter_style(11.8, 550.))
                        .color(Color::srgb(0x93C5FD))
                        .truncate(),
                )
                .child(
                    Button::new("Clear")
                        .variant(ButtonVariant::GhostMuted)
                        .control_size(ControlSize::Small)
                        .on_press(|s: &mut CompanionState| s.clear_lens())
                        .build(k)
                        .key("btn-clear-lens"),
                ),
        );
    }
    if s.live_status.running && !s.live_status.thinking_text.is_empty() {
        panel = panel.child(text(format!("Thinking  ·  {}", s.live_status.thinking_text))
            .font(inter_style(13., 500.)).color(text_primary()).truncate());
    }
    if let Some(msg) = message {
        panel = panel.child(text(msg.clone()).font(inter_style(12., 450.)).color(text_muted()).truncate());
    }
    panel.child(top_row.px(12.).py(12.).fill(bg_surface()).radius(18.).border(1.,border_strong()))
}

fn build_timeline_pane(s: &CompanionState, k: &Kit) -> El {
    let selected = s
        .selected_run_id
        .as_deref()
        .and_then(|id| s.runs.iter().find(|r| r.run_id == id))
        .or_else(|| s.runs.last());

    let Some(run) = selected else {
        return col().grow(1.).w_full().center().gap(12.)
            .child(crate::art::light(460., 1.))
            .child(text("What can I do for you?").font(inter_style(25., 560.)).color(text_primary()))
            .child(field_label(&format!("Type below or press {} to speak.", s.cfg_snapshot.hotkeys.toggle_notch)));
    };

    let run_id = run.run_id.clone();
    let json_id = run_id.clone();
    let state = match run.success { Some(true) => "Completed", Some(false) => "Stopped", None => "Running" };
    let is_latest = s.runs.last().is_some_and(|l| l.run_id == run.run_id);
    let shown_model = if is_latest && run.model != s.cfg_snapshot.model {
        format!("{} (next: {})", short_model(&run.model), s.cfg_snapshot.model_display_name())
    } else {
        short_model(&run.model)
    };
    let header = row().w_full().px(28.).py(20.).gap(8.).items_center()
        .child(col().grow(1.).shrink().min_w(0.).gap(6.)
            .child(text(run.goal.clone()).font(inter_style(20., 600.).lh(26.)).color(text_primary()).truncate())
            .child(text(format!("{}   ·   {}   ·   {:.2} s", state, shown_model, run.total_ms.unwrap_or(0) as f64 / 1000.))
                .font(inter_style(12., 450.)).color(text_dim())))
        .child(Button::new(if s.details {"Summary"} else {"Details"})
            .variant(ButtonVariant::Neutral).on_press(|s: &mut CompanionState| s.details = !s.details).build(k).key("details"))
        .child(Button::new("Copy").icon(&ICON_COPY).variant(ButtonVariant::GhostMuted)
            .on_press(move |s: &mut CompanionState| {
                if let Some(r) = s.runs.iter().find(|r| r.run_id == run_id) { s.copy_text(&r.to_markdown(), "Markdown"); }
            }).build(k).key("copy-md"))
        .child(Button::new("JSON").variant(ButtonVariant::GhostMuted)
            .on_press(move |s: &mut CompanionState| {
                if let Some(r) = s.runs.iter().find(|r| r.run_id == json_id) { s.copy_text(&r.to_json_pretty(), "JSON"); }
            }).build(k).key("copy-json"));

    let mut feed = col().w_full().px(24.0).py(16.0).gap(10.0);
    for (idx, ev) in run.events.iter().enumerate().rev() {
        if !s.details {
            let (label, body) = match ev.kind {
                TraceEventKind::RunStarted => ("You", ev.content.trim_start_matches("Goal: ")),
                TraceEventKind::ContextHandoff => ("Handoff", ev.content.as_str()),
                TraceEventKind::WordSteer => ("Update", ev.content.split(" | New:").next()
                    .unwrap_or_default().trim_start_matches("Full: ").trim_matches('"')),
                TraceEventKind::ModelThought if ev.title == "Plan Thought" => ("Thinking", ev.content.as_str()),
                TraceEventKind::ToolResult => ("Action", ev.content.as_str()),
                TraceEventKind::Error => ("Error", ev.content.as_str()),
                TraceEventKind::RunCompleted => ("Done", ev.content.as_str()),
                TraceEventKind::RunCancelled => ("Stopped", ev.content.as_str()),
                _ => continue,
            };
            let mut item = row().w_full().gap(18.).px(6.).py(16.)
                .border_sides([1.,0.,0.,0.],border_subtle())
                .child(text(label).w(65.).font(inter_style(13.,550.).lh(21.)).color(text_dim()))
                .child(text(body.to_owned()).grow(1.).shrink().min_w(0.).wrap()
                    .font(inter_style(14.,450.).lh(21.)).color(text_primary()));
            if let Some(ms) = ev.duration_ms {
                item = item.child(text(format!("{ms} ms")).font(inter_style(11.,450.).lh(21.)).color(text_dim()));
            }
            feed = feed.child(item);
            continue;
        }
        let (accent, tag) = match ev.kind {
            TraceEventKind::ContextHandoff => (text_primary(), "HANDOFF"),
            TraceEventKind::ReadinessCheck => (text_muted(), "READY"),
            TraceEventKind::LocalDecision => (text_primary(), "LOCAL"),
            TraceEventKind::WordSteer | TraceEventKind::UserUtterance => (text_primary(), "3-WORD STEER"),
            TraceEventKind::DomChangeSteer => (text_primary(), "DOM EVENT"),
            TraceEventKind::DomSnapshot => (text_muted(), "UIA DOM"),
            TraceEventKind::ModelThought => (text_primary(), "THOUGHT"),
            TraceEventKind::StreamAction => (text_primary(), "STREAM"),
            TraceEventKind::ToolCall => (text_primary(), "TOOL CALL"),
            TraceEventKind::ToolResult => (text_primary(), "RESULT"),
            TraceEventKind::Verification => (text_primary(), "VERIFY"),
            TraceEventKind::LensSelection => (text_primary(), "LENS"),
            TraceEventKind::Error => (text_primary(), "ERROR"),
            TraceEventKind::RunCompleted => (text_primary(), "COMPLETED"),
            TraceEventKind::RunCancelled => (text_primary(), "CANCELLED"),
            _ => (text_muted(), "INFO"),
        };

        let event_id = ev.id.clone();
        let copy_lbl = format!("Step {} {}", ev.step, tag);
        let time_str = ev.timestamp.format("%H:%M:%S%.3f").to_string();

        let mut card_inner = col()
            .grow(1.0)
            .shrink()
            .min_w(0.0)
            .px(14.0)
            .py(11.0)
            .gap(6.0)
            .child(
                row()
                    .w_full()
                    .gap(8.0)
                    .items_center()
                    .child(pill_badge(&format!("S{} · {}", ev.step, tag), accent))
                    .child(
                        text(ev.title.clone())
                            .font(inter_style(13.0, 600.0).lh(17.0))
                            .color(text_primary())
                            .truncate()
                            .grow(1.0)
                            .shrink()
                            .min_w(0.0),
                    )
                    .child(
                        text(match ev.duration_ms {
                            Some(ms) => format!("{}ms · {}", ms, time_str),
                            None => time_str,
                        })
                        .font(inter_style(11.0, 400.0).lh(14.0))
                        .color(text_dim()),
                    )
                    .child(
                        Button::new("Copy")
                            .variant(ButtonVariant::GhostMuted)
                            .control_size(ControlSize::Small)
                            .on_press(move |s: &mut CompanionState| {
                                if let Some(ev) = s.runs.iter().flat_map(|r| &r.events).find(|e| e.id == event_id) {
                                    s.copy_text(&ev.to_markdown(), &copy_lbl);
                                }
                            })
                            .build(k)
                            .key(format!("copy-ev-{idx}")),
                    ),
            );

        if let Some(ref args) = ev.tool_args {
            let pretty = serde_json::to_string_pretty(args).unwrap_or_default();
            card_inner = card_inner.child(code_block(&pretty, text_primary()));
        }

        if !ev.content.trim().is_empty() {
            let is_code = matches!(
                ev.kind,
                TraceEventKind::DomSnapshot | TraceEventKind::DomChangeSteer
            );
            if is_code {
                card_inner = card_inner.child(code_block(ev.content.trim(), text_muted()));
            } else {
                card_inner = card_inner.child(
                    text(ev.content.trim().to_string())
                        .font(inter_style(12.5, 400.0).lh(18.0))
                        .color(text_primary().alpha(0.9))
                        .wrap(),
                );
            }
        }

        let card = row()
            .key(format!("ev-card-{}", ev.id))
            .w_full()
            .radius(9.0)
            .fill(bg_surface())
            .border(1.0, border_subtle())
            .clip_rounded(9.0)
            .child(card_inner);

        feed = feed.child(card);
    }

    col()
        .grow(1.0)
        .shrink()
        .min_h(0.0)
        .w_full()
        .child(header)
        .child(
            feed.grow(1.0)
                .shrink()
                .min_h(0.0)
                .scroll(ScrollSpec::default()),
        )
}

fn provider_button(s: &CompanionState, p: &ProviderStatus, k: &Kit, prefix: &str) -> El {
    let kind = p.kind.clone();
    if kind.is_byok() {
        let pk = kind.clone();
        return Button::new("Configure API")
            .variant(ButtonVariant::Neutral)
            .on_press(move |s: &mut CompanionState| {
                let id = s.cfg_snapshot.account_id(&pk);
                s.choose_account(pk.clone(), id);
                s.settings_page = 0;
            })
            .build(k)
            .key(format!("{prefix}-{}", p.id));
    }
    let installed = p.installed;
    let is_signed_in = p.signed_in == Some(true);
    let verb = if s.connecting.as_ref() == Some(&kind) {
        if s.logging_out { "Signing out…" } else if installed { "Signing in…" } else { "Installing…" }
    } else if is_signed_in {
        "Signed in"
    } else if installed {
        "Sign in"
    } else if crate::dependencies::package(&kind).is_some() {
        "Install"
    } else {
        "Setup guide"
    };
    let label = if prefix == "welcome" {
        format!("{verb}  ·  {}", kind.short_name())
    } else {
        verb.to_string()
    };
    Button::new(label)
        .variant(if is_signed_in { ButtonVariant::GhostMuted } else { ButtonVariant::Neutral })
        .disabled(is_signed_in || s.connecting.is_some() || s.discovering_providers || s.live_status.running)
        .on_press(move |s: &mut CompanionState| s.connect_provider(kind.clone(), installed, false))
        .build(k)
        .key(format!("{prefix}-{}", p.id))
}

fn voice_setup(s: &CompanionState, k: &Kit) -> El {
    let mut panel = col().w_full().gap(12.).items_center();
    let model = s.speech_model.label();
    if let Some(p) = s.installing {
        return panel.child(field_label(&format!("Installing {model}  ·  {p}%")))
            .child(row().w(280.).h(5.).radius(2.5).fill(bg_hover())
                .child(el().w(2.8 * p as f32).h(5.).radius(2.5).fill(text_primary())));
    }
    if s.voice_ui.ready && s.speech_installed {
        panel = panel.child(field_label(&format!("{} is ready on this computer.", s.voice_ui.backend_label)));
        // Give existing Dive 2 users on Moonshine a direct 1-click upgrade button to Cohere Transcribe 2 Nano!
        if s.speech_model == SpeechModel::Moonshine && SpeechModel::Cohere2Nano.installed_path().is_none() {
            let dll_ok = s.cfg_snapshot.voice.transcribe_dll_path.contains("voice-0.6")
                || s.voice_ui.backend_label.contains("0.6.");
            let runtime_ready = std::path::Path::new(&s.cfg_snapshot.voice.transcribe_dll_path).is_file()
                && std::path::Path::new(&s.cfg_snapshot.voice.vad_model_path).is_file()
                && dll_ok;
            let mb = crate::install::download_mb(SpeechModel::Cohere2Nano, runtime_ready);
            panel = panel
                .child(
                    Button::new(&format!("Upgrade to Cohere Transcribe 2 Nano  ·  {mb} MB"))
                        .variant(ButtonVariant::Contrast)
                        .control_size(ControlSize::Regular)
                        .on_press(|s: &mut CompanionState| {
                            s.choose_speech_model(SpeechModel::Cohere2Nano);
                            s.install_voice();
                        })
                        .build(k)
                        .key("upgrade-cohere2"),
                )
                .child(field_label("2x faster on CPU, half the English word errors of Moonshine, 14 languages."));
        }
        return panel;
    }
    if s.voice_ui.last_error.is_none() && (s.voice_ui.backend_label.starts_with("Initializing")
        || s.voice_ui.backend_label.starts_with("Loading")) {
        return panel.child(field_label("Checking speech files…"));
    }
    if let Some(error) = &s.setup_error {
        panel = panel.child(text(error.clone()).w(440.).wrap().color(text_muted()));
    }
    let runtime_ready = std::path::Path::new(&s.cfg_snapshot.voice.transcribe_dll_path).is_file()
        && std::path::Path::new(&s.cfg_snapshot.voice.vad_model_path).is_file();
    let label = if s.setup_error.is_some() {
        format!("Retry {model} download")
    } else {
        format!("Install {model}  ·  {} MB", crate::install::download_mb(s.speech_model, runtime_ready))
    };
    panel.child(Button::new(&label)
        .variant(ButtonVariant::Contrast).control_size(ControlSize::Large)
        .on_press(|s: &mut CompanionState| s.install_voice()).build(k).key("install-voice"))
        .child(field_label(&format!(
            "{model} ({}), Silero VAD and speech libraries",
            s.speech_model.quant_label()
        )))
}

fn build_models_pane(s: &CompanionState, k: &Kit) -> El {
    let active_provider = s.providers.iter().find(|p| p.kind == s.cfg_snapshot.provider);
    let provider_models: Vec<ModelInfo> = active_provider
        .map(|p| p.models.clone())
        .filter(|m| !m.is_empty())
        .unwrap_or_else(|| fallback_models(&s.cfg_snapshot.provider));
    let supported_efforts: Vec<ReasoningEffort> = if s.cfg_snapshot.provider.is_byok() {
        Vec::new()
    } else {
        provider_models
            .iter()
            .find(|m| m.id == s.cfg_snapshot.model)
            .map(|m| {
                m.supported_efforts
                    .iter()
                    .filter_map(|e| ReasoningEffort::from_str_loose(e))
                    .collect::<Vec<_>>()
            })
            .unwrap_or_else(|| {
                active_provider
                    .map(|p| {
                        p.effort_levels
                            .iter()
                            .filter_map(|e| ReasoningEffort::from_str_loose(e))
                            .collect()
                    })
                    .unwrap_or_else(|| {
                        vec![
                            ReasoningEffort::Low,
                            ReasoningEffort::Medium,
                            ReasoningEffort::High,
                            ReasoningEffort::XHigh,
                        ]
                    })
            })
    };
    let effort_labels: Vec<&'static str> = supported_efforts.iter().map(|e| e.label()).collect();
    let effort_idx = supported_efforts
        .iter()
        .position(|e| *e == s.cfg_snapshot.reasoning_effort)
        .unwrap_or(0);

    let header = row()
        .w_full()
        .items_center()
        .justify_between()
        .child(
            col()
                .gap(2.0)
                .child(
                    text("Settings")
                        .font(inter_style(17.0, 600.0).lh(22.0))
                        .color(text_primary()),
                )
                .child(
                    text("Choose how GLIDE works on this computer.")
                        .font(inter_style(12.5, 400.0).lh(17.0))
                        .color(text_muted()),
                ),
        )
        .child(
            row()
                .gap(8.0)
                .child(
                    Button::new(if s.discovering_providers {
                        "Discovering..."
                    } else {
                        "Refresh models"
                    })
                    .disabled(s.discovering_providers)
                    .variant(ButtonVariant::Neutral)
                    .control_size(ControlSize::Regular)
                    .on_press(|s: &mut CompanionState| s.trigger_provider_discovery(true))
                    .build(k)
                    .key("btn-discover"),
                )
                .child(
                    Button::new("Save")
                        .variant(ButtonVariant::Contrast)
                        .control_size(ControlSize::Regular)
                        .on_press(|s: &mut CompanionState| s.commit_config(true))
                        .build(k)
                        .key("btn-save"),
                ),
        );

    // Active Provider chips
    let mut prov_chips = row().w_full().flex_wrap().gap(6.0);
    for p in ProviderKind::all() {
        let active = s.cfg_snapshot.provider == *p;
        let pk = p.clone();
        prov_chips = prov_chips.child(
            row()
                .key(format!("prov-{}", p.id()))
                .px(11.0)
                .py(6.0)
                .radius(7.0)
                .fill(if active {
                    text_primary().alpha(0.14)
                } else {
                    bg_elevated()
                })
                .border(
                    1.0,
                    if active {
                        text_primary().alpha(0.55)
                    } else {
                        border_subtle()
                    },
                )
                .hover(bg_hover())
                .on_press(move |s: &mut CompanionState| {
                    let id = s.cfg_snapshot.account_id(&pk);
                    s.choose_account(pk.clone(), id);
                })
                .child(
                    text(p.short_name())
                        .font(inter_style(12.0, if active { 600.0 } else { 400.0 }).lh(15.0))
                        .color(if active { text_primary() } else { text_muted() }),
                ),
        );
    }

    // Quick-pick models for active provider (always populated from live catalog or fallback)
    let mut model_chips = row().w_full().flex_wrap().gap(6.0);
    for m in provider_models.iter().take(36) {
            let selected = s.cfg_snapshot.model == m.id;
            let mid = m.id.clone();
            let sup_effs = m.supported_efforts.clone();
            model_chips = model_chips.child(
                row()
                    .key(format!("mod-{}", m.id))
                    .px(9.0)
                    .py(5.0)
                    .radius(6.0)
                    .fill(if selected { bg_hover() } else { bg_code() })
                    .border(
                        1.0,
                        if selected {
                            text_primary().alpha(0.6)
                        } else {
                            border_subtle()
                        },
                    )
                    .hover(bg_hover())
                    .on_press(move |s: &mut CompanionState| {
                        s.cfg_snapshot.model = mid.clone();
                        s.model_edit = TextEdit::new(&mid);
                        if !sup_effs.is_empty()
                            && !sup_effs
                                .iter()
                                .any(|e| e.eq_ignore_ascii_case(s.cfg_snapshot.reasoning_effort.as_str()))
                        {
                            if let Some(first) = sup_effs
                                .first()
                                .and_then(|e| ReasoningEffort::from_str_loose(e))
                            {
                                s.cfg_snapshot.reasoning_effort = first;
                            }
                        }
                        s.commit_config(true);
                        s.prewarm_selected_provider();
                    })
                    .child(
                        text(m.name.clone())
                            .font(inter_style(11.5, if selected { 600.0 } else { 400.0 }).lh(14.0))
                            .color(if selected { text_primary() } else { text_muted() }),
                    ),
            );
        }

    let active_card = section_card(
        "Model",
        col()
            .w_full()
            .gap(12.0)
            .child(prov_chips)
            .child(accounts::picker(s, k, &s.cfg_snapshot.provider, "model"))
            .child(
                row()
                    .w_full()
                    .gap(12.0)
                    .items_center()
                    .child(
                        col()
                            .grow(1.0)
                            .shrink()
                            .min_w(0.0)
                            .gap(4.0)
                            .child(field_label("Model ID"))
                            .child(
                                TextInput::new(&s.model_edit)
                                    .width(None)
                                    .on_edit(|s: &mut CompanionState| &mut s.model_edit)
                                    .on_blur(|s: &mut CompanionState, _| {
                                        s.commit_config(true);
                                        s.prewarm_selected_provider();
                                    })
                                    .build(k)
                                    .label("Model ID"),
                            ),
                    )
                    .child(if !effort_labels.is_empty() {
                        let choices = supported_efforts.clone();
                        col()
                            .gap(4.0)
                            .child(field_label("Reasoning Effort"))
                            .child(
                                SegmentedControl::new(&effort_labels, Some(effort_idx))
                                    .key("seg-effort")
                                    .fit()
                                    .on_pick(move |s: &mut CompanionState, idx: usize, _| {
                                        if let Some(&eff) = choices.get(idx) {
                                            s.cfg_snapshot.reasoning_effort = eff;
                                            s.commit_config(true);
                                            s.prewarm_selected_provider();
                                        }
                                    })
                                    .build(k),
                            )
                    } else {
                        el()
                    }),
            )
            .child(model_chips)
            .child(if s.cfg_snapshot.provider.is_byok() {
                build_byok_config_section(s, k)
            } else if let Some(p) = s.providers.iter().find(|p| p.kind == s.cfg_snapshot.provider) {
                row().gap(12.).items_center().child(accounts::controls(s,p,k,"selected"))
                    .child(field_label(s.connection_note.as_deref().unwrap_or(
                        if p.signed_in == Some(true) { p.account_email.as_deref().unwrap_or("Signed in and ready on this computer.") }
                        else if p.signed_in == Some(false) { "Sign in to connect your account." }
                        else if p.installed { "Installed. Manage access in the provider window." }
                        else if crate::dependencies::package(&p.kind).is_some() { crate::dependencies::INSTALL_NOTE }
                        else { "Follow the setup guide, then refresh models." })))
            } else {el()}),
    );

    // Subscription CLI roster table (aligned fixed columns, zero overlap)
    let mut roster = col().w_full().gap(6.0);
    for p in &s.providers {
        let badge_color = if p.installed { text_primary() } else { text_dim() };
        roster = roster.child(
            row()
                .key(format!("roster-{}", p.id))
                .w_full()
                .px(12.0)
                .py(9.0)
                .radius(7.0)
                .fill(bg_code())
                .border(1.0, border_subtle())
                .items_center()
                .gap(12.0)
                .child(
                    text(s.cfg_snapshot.account(&p.kind)
                        .map(|a| format!("{} · {}", p.short_label, a.name))
                        .unwrap_or_else(|| p.label.clone()))
                        .font(inter_style(12.5, 500.0).lh(16.0))
                        .color(text_primary())
                        .w(168.0)
                        .truncate(),
                )
                .child(
                    row()
                        .w(86.0)
                        .child(pill_badge(
                            if p.kind.is_byok() {
                                "Built in"
                            } else if p.signed_in == Some(true) {
                                "Signed in"
                            } else if p.installed {
                                "Installed"
                            } else {
                                "Optional"
                            },
                            badge_color,
                        )),
                )
                .child(text(format!("{}  ·  {} model{}", p.protocol, p.models.len(), if p.models.len() == 1 { "" } else { "s" }))
                    .font(inter_style(11.5, 400.).lh(15.)).color(text_muted())
                    .truncate().grow(1.).shrink().min_w(0.))
                .child(accounts::controls(s, p, k, "roster")),
        );
    }
    let roster_card = col().w_full().gap(14.)
        .child(accounts::panel(s, k))
        .child(section_card("Provider availability", col().w_full().gap(10.)
            .child(field_label(s.connection_note.as_deref().unwrap_or("Access applies to the selected account for each provider.")))
            .child(roster)));

    // Microphone & Always-On Voice selector card
    let mut mic_chips = row().w_full().flex_wrap().gap(6.0);
    let default_selected = self_mic_matches(&s.cfg_snapshot.voice.input_device, None);
    mic_chips = mic_chips.child(
        row()
            .key("mic-default")
            .px(11.0)
            .py(6.0)
            .radius(7.0)
            .fill(if default_selected {
                text_primary().alpha(0.14)
            } else {
                bg_elevated()
            })
            .border(
                1.0,
                if default_selected {
                    text_primary().alpha(0.55)
                } else {
                    border_subtle()
                },
            )
            .hover(bg_hover())
            .on_press(|s: &mut CompanionState| s.select_microphone(None))
            .child(
                text("System default")
                    .font(inter_style(12.0, if default_selected { 600.0 } else { 400.0 }).lh(15.0))
                    .color(if default_selected { text_primary() } else { text_muted() }),
            ),
    );
    for (idx, dev) in s.input_devices.iter().enumerate() {
        let selected = self_mic_matches(&s.cfg_snapshot.voice.input_device, Some(dev.as_str()));
        let dev_clone = dev.clone();
        mic_chips = mic_chips.child(
            row()
                .key(format!("mic-dev-{idx}"))
                .px(11.0)
                .py(6.0)
                .radius(7.0)
                .fill(if selected {
                    text_primary().alpha(0.14)
                } else {
                    bg_elevated()
                })
                .border(
                    1.0,
                    if selected {
                        text_primary().alpha(0.55)
                    } else {
                        border_subtle()
                    },
                )
                .hover(bg_hover())
                .on_press(move |s: &mut CompanionState| s.select_microphone(Some(dev_clone.clone())))
                .child(
                    text(dev.clone())
                        .font(inter_style(12.0, if selected { 600.0 } else { 400.0 }).lh(15.0))
                        .color(if selected { text_primary() } else { text_muted() }),
                ),
        );
    }

    let mic_level_pct = (s.voice_ui.rms_level * 1800.0).clamp(4.0, 140.0);
    let voice_card = section_card(
        "Microphone",
        col()
            .w_full()
            .gap(10.0)
            .child(
                row()
                    .w_full()
                    .items_center()
                    .justify_between()
                    .gap(10.0)
                    .child(
                        row()
                            .gap(8.0)
                            .items_center()
                            .child(pill_badge(
                                if s.voice_ui.listening { "ALWAYS ON" } else { "MUTED" },
                                if s.voice_ui.listening { text_primary() } else { text_primary() },
                            ))
                            .child(
                                text(if s.voice_ui.mic_name.is_empty() {
                                    "Waiting for microphone...".to_string()
                                } else {
                                    format!("Active: {}", s.voice_ui.mic_name)
                                })
                                .font(inter_style(12.0, 500.0).lh(15.0))
                                .color(text_primary())
                                .truncate(),
                            )
                            .child(
                                row()
                                    .w(140.0)
                                    .h(6.0)
                                    .radius(3.0)
                                    .fill(bg_code())
                                    .border(1.0, border_subtle())
                                    .clip_rounded(3.0)
                                    .child(el().w(mic_level_pct).h_full().fill(text_primary())),
                            ),
                    )
                    .child(
                        Button::new("Refresh")
                            .variant(ButtonVariant::GhostMuted)
                            .control_size(ControlSize::Small)
                            .on_press(|s: &mut CompanionState| s.refresh_microphones())
                            .build(k)
                            .key("btn-refresh-mics"),
                    ),
            )
            .child(mic_chips)
            .children(cfg!(target_os = "macos").then(|| {
                row()
                    .w_full()
                    .items_center()
                    .justify_between()
                    .gap(10.0)
                    .child(
                        text("Sound from this Mac is left out. To leave out other people and noise, start listening and choose Voice Isolation.")
                            .font(inter_style(12.0, 400.0).lh(15.0))
                            .color(text_muted()),
                    )
                    .child(
                        Button::new("Voice Isolation")
                            .variant(ButtonVariant::GhostMuted)
                            .control_size(ControlSize::Small)
                            .on_press(|_: &mut CompanionState| {
                                #[cfg(target_os = "macos")]
                                glide_voice::show_microphone_modes();
                            })
                            .build(k)
                            .key("btn-mic-modes"),
                    )
            }))
            .child(
                col()
                    .w_full()
                    .gap(8.0)
                    .child(
                        col()
                            .gap(2.0)
                            .child(
                                text("Speech model")
                                    .font(inter_style(13.0, 500.0).lh(16.0))
                                    .color(text_primary()),
                            )
                            .child(
                                text("Cohere Transcribe 2 Nano (14 languages, recommended — ~2x faster & half the errors of Moonshine), Moonshine Medium (EN), GigaAM v4 (RU+EN), or Qwen3-ASR (ID+EN). All run locally.")
                                    .font(inter_style(11.5, 400.0).lh(15.0))
                                    .color(text_dim())
                                    .wrap(),
                            ),
                    )
                    .child(
                        SegmentedControl::new(
                            &SpeechModel::ALL.map(SpeechModel::languages),
                            SpeechModel::ALL.iter().position(|m| *m == s.speech_model),
                        )
                        .key("seg-speech-model")
                        .fit()
                        .on_pick(|s: &mut CompanionState, idx: usize, _| s.choose_speech_model(SpeechModel::ALL[idx]))
                        .build(k),
                    ),
            )
            .child(toggle_row(
                "Listen on startup",
                "The shortcut toggles listening. Stop cancels the task.",
                s.cfg_snapshot.voice.always_listening,
                "sw-always-listen",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.voice.always_listening = !s.cfg_snapshot.voice.always_listening;
                    if s.cfg_snapshot.voice.always_listening {
                        if let Some(ref deps) = s.deps {
                            deps.voice.start_listening();
                        }
                    } else if let Some(ref deps) = s.deps {
                        deps.voice.stop_listening();
                    }
                    s.commit_config(true);
                },
                k,
            ))
            .child(
                row()
                    .w_full()
                    .items_center()
                    .justify_between()
                    .gap(12.0)
                    .child(
                        col()
                            .grow(1.0)
                            .shrink()
                            .min_w(0.0)
                            .gap(2.0)
                            .child(
                                text("Unload speech model when idle")
                                    .font(inter_style(13.0, 500.0).lh(16.0))
                                    .color(text_primary()),
                            )
                            .child(
                                text("Frees local STT RAM after inactivity and reloads automatically when you press the shortcut.")
                                    .font(inter_style(11.5, 400.0).lh(15.0))
                                    .color(text_dim())
                                    .wrap(),
                            ),
                    )
                    .child({
                        const IDLE_SECS: [u64; 5] = [0, 60, 300, 900, 1800];
                        let idle_idx = IDLE_SECS
                            .iter()
                            .position(|&v| v == s.cfg_snapshot.voice.idle_unload_secs)
                            .unwrap_or(2);
                        SegmentedControl::new(&["Never", "1m", "5m", "15m", "30m"], Some(idle_idx))
                            .key("seg-voice-idle-unload")
                            .fit()
                            .on_pick(|s: &mut CompanionState, idx: usize, _| {
                                s.cfg_snapshot.voice.idle_unload_secs = IDLE_SECS[idx];
                                s.commit_config(true);
                                if let Some(ref deps) = s.deps {
                                    deps.voice.reload(s.cfg_snapshot.voice.clone());
                                }
                            })
                            .build(k)
                    }),
            ),
    );

    // Clean Controls card (NO BYOK keys here — BYOK lives in OpenAI / Anthropic / Gemini under Model!)
    let notch_mode_idx = match s.cfg_snapshot.notch_mode {
        NotchMode::Compact => 0,
        NotchMode::Detailed => 1,
    };
    let toggles_card = section_card(
        "Controls",
        col()
            .w_full()
            .gap(10.0)
            .child(
                row()
                    .w_full()
                    .items_center()
                    .justify_between()
                    .gap(12.0)
                    .child(
                        col()
                            .grow(1.0)
                            .shrink()
                            .min_w(0.0)
                            .gap(2.0)
                            .child(
                                text("Notch style")
                                    .font(inter_style(13.0, 500.0).lh(16.0))
                                    .color(text_primary()),
                            )
                            .child(
                                text("Compact monotone pill with expandable/hideable output drawer, or Full Detailed HUD. Click the notch to switch anytime.")
                                    .font(inter_style(11.5, 400.0).lh(15.0))
                                    .color(text_dim())
                                    .wrap(),
                            ),
                    )
                    .child(
                        SegmentedControl::new(&["Compact", "Detailed"], Some(notch_mode_idx))
                            .key("seg-notch-mode")
                            .fit()
                            .on_pick(|s: &mut CompanionState, idx: usize, _| {
                                s.cfg_snapshot.notch_mode = if idx == 0 {
                                    NotchMode::Compact
                                } else {
                                    NotchMode::Detailed
                                };
                                s.commit_config(true);
                                crate::notch::wake();
                            })
                            .build(k),
                    ),
            )
            .child(toggle_row(
                "Hide notch",
                &format!("Keep the top notch off screen. Shortcuts, the {TRAY} icon and Esc to stop still work."),
                s.cfg_snapshot.hide_notch,
                "sw-hide-notch",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.hide_notch = !s.cfg_snapshot.hide_notch;
                    s.commit_config(true);
                },
                k,
            ))
            .children(cfg!(target_os = "macos").then(|| toggle_row(
                "Answers on screen",
                "Write replies on a blank part of the screen instead of in the notch, and skip confirmations of things you can see. Esc hides a reply.",
                s.cfg_snapshot.answers_on_screen,
                "sw-answers-on-screen",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.answers_on_screen = !s.cfg_snapshot.answers_on_screen;
                    s.commit_config(true);
                    crate::notch::wake();
                },
                k,
            )))
            .child(toggle_row(
                &format!("Close to {TRAY}"),
                &format!("Closing the window hides it to the {TRAY} while keeping the Dynamic Notch and shortcuts active."),
                s.cfg_snapshot.close_to_tray,
                "sw-close-tray",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.close_to_tray = !s.cfg_snapshot.close_to_tray;
                    s.commit_config(true);
                },
                k,
            ))
            .child(toggle_row(
                "Start with Windows",
                "Launch quietly in the background (notch + tray) when you sign in to Windows.",
                s.cfg_snapshot.launch_at_startup,
                "sw-launch-startup",
                |s: &mut CompanionState| {
                    let next = !s.cfg_snapshot.launch_at_startup;
                    match crate::startup::set_launch_at_startup(next) {
                        Ok(()) => {
                            s.cfg_snapshot.launch_at_startup = next;
                            s.commit_config(true);
                            s.toast = Some(if next {
                                "Will launch quietly in the background when Windows starts".into()
                            } else {
                                "Removed from Windows startup".into()
                            });
                        }
                        Err(e) => {
                            s.toast = Some(format!("Startup setting failed: {e:#}"));
                        }
                    }
                },
                k,
            ))
            .child(toggle_row("Live typing", "Start after three words while typing", s.live_word_steer,
                "sw-3word", |s| s.live_word_steer = !s.live_word_steer, k))
            .child(toggle_row(
                "Show agent cursor",
                "Show the current action beside the agent pointer.",
                s.cfg_snapshot.animate_cursor,
                "sw-cursor",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.animate_cursor = !s.cfg_snapshot.animate_cursor;
                    s.commit_config(true);
                },
                k,
            ))
            .child(toggle_row(
                "Follow screen changes",
                "Watch for changes during a task.",
                s.cfg_snapshot.dom_event_steering,
                "sw-dom",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.dom_event_steering = !s.cfg_snapshot.dom_event_steering;
                    s.commit_config(true);
                },
                k,
            ))
            .child(toggle_row(
                "Mouse override",
                "Cancel when you move the mouse quickly during a glide.",
                s.cfg_snapshot.human_override_enabled,
                "sw-override",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.human_override_enabled = !s.cfg_snapshot.human_override_enabled;
                    s.commit_config(true);
                },
                k,
            ))
            .child(toggle_row(
                "Stream actions incrementally",
                "Dispatch validated actions as tokens arrive instead of waiting for full replies.",
                s.cfg_snapshot.streaming_execution,
                "sw-stream-exec",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.streaming_execution = !s.cfg_snapshot.streaming_execution;
                    s.commit_config(true);
                },
                k,
            ))
            .child(toggle_row(
                "Pointer-independent mode",
                "Never move the real Windows cursor; explain if a gesture needs foreground pointer.",
                s.cfg_snapshot.pointer_independent_mode,
                "sw-ptr-indep",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.pointer_independent_mode = !s.cfg_snapshot.pointer_independent_mode;
                    s.commit_config(true);
                },
                k,
            ))
            .child(toggle_row(
                "Numbered screenshot badges (Set-of-Mark)",
                "Stamp #1-#48 badges onto model fallback screenshots so fast models click accurately.",
                s.cfg_snapshot.set_of_mark_enabled,
                "sw-som",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.set_of_mark_enabled = !s.cfg_snapshot.set_of_mark_enabled;
                    s.commit_config(true);
                },
                k,
            ))
            .child(toggle_row(
                "Bypass action permissions",
                "Skip confirmation popups before sending, posting, commenting, or deleting. When off, a dark monotone popup asks by click or voice (\"Yes\" / \"No\").",
                !s.cfg_snapshot.confirm_dialog_enabled,
                "sw-confirm-dlg",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.confirm_dialog_enabled = !s.cfg_snapshot.confirm_dialog_enabled;
                    s.commit_config(true);
                },
                k,
            ))
            .child(toggle_row(
                "Track network health",
                "Detect weak or offline internet and distinguish it from slow AI providers.",
                s.cfg_snapshot.network_health_monitoring,
                "sw-net-health",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.network_health_monitoring = !s.cfg_snapshot.network_health_monitoring;
                    s.commit_config(true);
                },
                k,
            ))
            .child(
                row()
                    .w_full()
                    .items_center()
                    .justify_between()
                    .gap(12.0)
                    .child(
                        text(
                            s.network_summary
                                .clone()
                                .or_else(|| s.live_status.network_badge.clone())
                                .unwrap_or_else(|| "Internet health · ready to check".into()),
                        )
                        .font(inter_style(11.5, 450.0).lh(15.0))
                        .color(if s.live_status.network_badge.is_some() {
                            Color::srgb(0xFBBF24)
                        } else {
                            text_muted()
                        }),
                    )
                    .child(
                        Button::new(if s.network_checking { "Checking…" } else { "Check network" })
                            .disabled(s.network_checking)
                            .variant(ButtonVariant::Neutral)
                            .control_size(ControlSize::Small)
                            .on_press(|s: &mut CompanionState| s.check_network_now())
                            .build(k)
                            .key("btn-check-network"),
                    ),
            )
            .child(toggle_row(
                "Context speech correction",
                "Normalize app & channel names from screen context without changing dictated text.",
                s.cfg_snapshot.voice.contextual_correction,
                "sw-ctx-corr",
                |s: &mut CompanionState| {
                    s.cfg_snapshot.voice.contextual_correction =
                        !s.cfg_snapshot.voice.contextual_correction;
                    s.commit_config(true);
                },
                k,
            ))
            .child(
                row()
                    .w_full()
                    .pt(8.0)
                    .items_center()
                    .justify_between()
                    .gap(12.0)
                    .child(
                        col()
                            .grow(1.0)
                            .shrink()
                            .min_w(0.0)
                            .gap(2.0)
                            .child(
                                text("Saved memory & history")
                                    .font(inter_style(13.0, 500.0).lh(16.0))
                                    .color(text_primary()),
                            )
                            .child(
                                text("Wipe local scratchpad, long-term memory, recent tabs, and session logs, and start a fresh context.")
                                    .font(inter_style(11.5, 400.0).lh(15.0))
                                    .color(text_dim())
                                    .wrap(),
                            ),
                    )
                    .child(
                        Button::new("Clear memory")
                            .variant(ButtonVariant::Neutral)
                            .control_size(ControlSize::Small)
                            .on_press(|s: &mut CompanionState| s.clear_memory())
                            .build(k)
                            .key("btn-clear-memory"),
                    ),
            )
            .child(
                row()
                    .w_full()
                    .pt(8.0)
                    .items_center()
                    .justify_between()
                    .gap(12.0)
                    .child(
                        col()
                            .grow(1.0)
                            .shrink()
                            .min_w(0.0)
                            .gap(2.0)
                            .child(
                                text("Microphone shortcut")
                                    .font(inter_style(13.0, 500.0).lh(16.0))
                                    .color(text_primary()),
                            )
                            .child(
                                text(
                                    s.hotkey_error
                                        .clone()
                                        .unwrap_or_else(|| {
                                            if s.recording_hotkey {
                                                "Press Ctrl/Alt/Shift + key now (Esc to cancel)".into()
                                            } else if s.deps.is_some() && !crate::notch::registered() {
                                                "Current shortcut unavailable — record a new one".into()
                                            } else {
                                                "Click Record or click the bottom-left shortcut badge anytime".into()
                                            }
                                        }),
                                )
                                .font(inter_style(11.5, 400.0).lh(15.0))
                                .color(text_dim()),
                            ),
                    )
                    .child(
                        row()
                            .gap(8.0)
                            .items_center()
                            .child(pill_badge(
                                if s.recording_hotkey {
                                    "Listening for keys…"
                                } else {
                                    &s.cfg_snapshot.hotkeys.toggle_notch
                                },
                                text_primary(),
                            ))
                            .child(
                                Button::new(if s.recording_hotkey { "Cancel" } else { "Record shortcut" })
                                    .variant(if s.recording_hotkey {
                                        ButtonVariant::Contrast
                                    } else {
                                        ButtonVariant::Neutral
                                    })
                                    .control_size(ControlSize::Regular)
                                    .on_press(|s: &mut CompanionState| s.start_recording_hotkey())
                                    .build(k)
                                    .key("btn-record-hotkey"),
                            ),
                    ),
            ),
    );

    col()
        .grow(1.0)
        .shrink()
        .min_h(0.0)
        .w_full()
        .px(24.0)
        .py(20.0)
        .gap(16.0)
        .scroll(ScrollSpec::default())
        .child(header)
        .child(SegmentedControl::new(&["Model", "Voice", "Controls", "Providers", "Updates"], Some(s.settings_page))
            .key("settings-section").fit().on_pick(|s: &mut CompanionState, page, _| s.settings_page = page).build(k))
        .child(match s.settings_page {
            1 => col().w_full().gap(16.).child(voice_card).child(voice_setup(s,k))
                .child(Button::new("Review setup").variant(ButtonVariant::GhostMuted)
                    .on_press(|s: &mut CompanionState| {s.intro_seconds = 3.; s.setup_page = Some(0);})
                    .build(k).key("review-setup")),
            2 => toggles_card,
            3 => roster_card,
            4 => {
                let ready = crate::updates::ready();
                let busy = s.live_status.running || s.voice_ui.listening || s.test_running || s.connecting.is_some() || s.installing.is_some();
                section_card(concat!("GLIDE  ·  ", env!("CARGO_PKG_VERSION")), col().gap(14.)
                    .child(field_label(if s.checking { "Checking GitHub…" } else { &s.update_status }))
                    .child(field_label(if ready && busy { "Finish your task and turn off the microphone to restart." }
                        else { "Checks every six hours. Installed copies update when you quit." }))
                    .child(row().child(Button::new(if ready { "Install and restart" } else { "Check now" })
                        .disabled(s.checking || (ready && busy)).variant(ButtonVariant::Contrast)
                        .on_press(|s: &mut CompanionState| if crate::updates::ready() {s.restart_for_update()} else {s.check_updates()})
                        .build(k).key("check-updates"))))
            }
            _ => active_card,
        })
        .child(field_label(s.toast.as_deref().unwrap_or("")))
}

#[allow(dead_code)]
fn build_tests_pane(s: &CompanionState, k: &Kit) -> El {
    let busy = s.test_running;
    let header = row()
        .w_full()
        .items_center()
        .justify_between()
        .child(
            col()
                .gap(2.0)
                .child(
                    text("Tests")
                        .font(inter_style(17.0, 600.0).lh(22.0))
                        .color(text_primary()),
                )
                .child(
                    text("Sandbox tests use a temporary window. Live tests control your desktop.")
                        .font(inter_style(12.5, 400.0).lh(17.0))
                        .color(text_muted()),
                ),
        )
        .child(
            Button::new("Clear Results")
                .variant(ButtonVariant::GhostMuted)
                .control_size(ControlSize::Regular)
                .on_press(|s: &mut CompanionState| s.test_results.clear())
                .build(k)
                .key("btn-clear-tests"),
        );

    let suite_row = row()
        .w_full()
        .flex_wrap()
        .gap(8.0)
        .child(
            Button::new("Sandbox controls")
                .disabled(busy)
                .variant(ButtonVariant::Neutral)
                .control_size(ControlSize::Large)
                .on_press(|s: &mut CompanionState| s.run_deterministic_sandbox())
                .build(k)
                .key("btn-t1"),
        )
        .child(
            Button::new("Sandbox agent")
                .disabled(busy)
                .variant(ButtonVariant::Neutral)
                .control_size(ControlSize::Large)
                .on_press(|s: &mut CompanionState| {
                    s.run_single_test(
                        "Sandbox End-to-End (LLM)",
                        "In the GLIDE Sandbox Target window, type 'Hello Rune' into the text box, click Submit Query, toggle Enable Turbo, and click Increment Counter, then call done.".into(),
                        TestMode::Sandbox,
                    );
                })
                .build(k)
                .key("btn-t2"),
        )
        .child(
            Button::new("Live calculator")
                .disabled(busy)
                .variant(ButtonVariant::Neutral)
                .control_size(ControlSize::Large)
                .on_press(|s: &mut CompanionState| {
                    s.run_single_test(
                        "Live Calculator 57*8",
                        "Open Calculator and compute 57 * 8, then report the result.".into(),
                        TestMode::Live,
                    );
                })
                .build(k)
                .key("btn-t3"),
        )
        .child(
            Button::new("Live YouTube")
                .disabled(busy)
                .variant(ButtonVariant::Neutral)
                .control_size(ControlSize::Large)
                .on_press(|s: &mut CompanionState| {
                    s.run_single_test(
                        "Live YouTube MrBeast",
                        "Open YouTube and go directly to MrBeast's channel videos.".into(),
                        TestMode::Live,
                    );
                })
                .build(k)
                .key("btn-t4"),
        );

    let custom_bar = row()
        .w_full()
        .gap(8.0)
        .items_center()
        .child(
            el().grow(1.0).shrink().min_w(0.0).child(
                TextInput::new(&s.custom_test_edit)
                    .width(None)
                    .placeholder("Enter a desktop task")
                    .on_edit(|s: &mut CompanionState| &mut s.custom_test_edit)
                    .build(k)
                    .label("Custom benchmark prompt"),
            ),
        )
        .child(
            Button::new("Run on desktop")
                .disabled(busy)
                .variant(ButtonVariant::Contrast)
                .control_size(ControlSize::Regular)
                .on_press(|s: &mut CompanionState| {
                    let p = s.custom_test_edit.text.trim().to_string();
                    if !p.is_empty() {
                        s.run_single_test("Desktop task", p, TestMode::Live);
                    }
                })
                .build(k)
                .key("btn-custom-test"),
        );

    let mut results_col = col().w_full().gap(8.0);
    if s.test_results.is_empty() {
        results_col = results_col.child(
            text("Your results will appear here.")
                .font(inter_style(12.5, 400.0).lh(17.0))
                .color(text_dim())
                .py(10.0),
        );
    } else {
        for (i, r) in s.test_results.iter().rev().enumerate() {
            let accent = if r.passed { text_primary() } else { text_primary() };
            let mut row_top = row()
                .w_full()
                .gap(8.0)
                .items_center()
                .child(pill_badge(if r.passed { "PASS" } else { "FAIL" }, accent))
                .child(
                    text(r.name.clone())
                        .font(inter_style(13.0, 600.0).lh(17.0))
                        .color(text_primary())
                        .grow(1.0)
                        .shrink()
                        .min_w(0.0),
                )
                .child(
                    text(format!("{:?} · {} steps · {} ms", r.mode, r.steps, r.duration_ms))
                        .font(inter_style(11.0, 400.0).lh(14.0))
                        .color(text_muted()),
                );
            if let Some(ref rid) = r.run_id {
                let rid = rid.clone();
                row_top = row_top.child(
                    Button::new("Inspect Trace")
                        .variant(ButtonVariant::GhostMuted)
                        .control_size(ControlSize::Small)
                        .on_press(move |s: &mut CompanionState| {
                            s.selected_run_id = Some(rid.clone());
                            s.tab = ActiveTab::Timeline;
                        })
                        .build(k)
                        .key(format!("btn-tr-{i}")),
                );
            }
            results_col = results_col.child(
                col()
                    .key(format!("res-{i}"))
                    .w_full()
                    .px(14.0)
                    .py(11.0)
                    .gap(5.0)
                    .radius(8.0)
                    .fill(bg_code())
                    .border(1.0, border_subtle())
                    .child(row_top)
                    .child(
                        text(r.details.clone())
                            .font(inter_style(11.5, 400.0).lh(16.0))
                            .color(text_muted())
                            .wrap(),
                    ),
            );
        }
    }

    col()
        .grow(1.0)
        .shrink()
        .min_h(0.0)
        .w_full()
        .px(24.0)
        .py(20.0)
        .gap(16.0)
        .scroll(ScrollSpec::default())
        .child(header)
        .child(section_card("Choose a test", col().w_full().gap(10.0).child(suite_row).child(custom_bar)))
        .child(section_card("Results", results_col))
}

fn section_card(title: &str, content: El) -> El {
    col()
        .w_full()
        .px(16.0)
        .py(16.0)
        .gap(12.0)
        .radius(10.0)
        .fill(bg_surface())
        .border(1.0, border_subtle())
        .child(
            text(title.to_string())
                .font(inter_style(13.0, 600.0).lh(17.0))
                .color(text_primary()),
        )
        .child(content)
}

fn field_label(label: &str) -> El {
    text(label.to_string())
        .font(inter_style(11.5, 500.0).lh(14.0))
        .color(text_muted())
}

fn pill_badge(label: &str, color: Color) -> El {
    row()
        .px(7.0)
        .py(2.0)
        .radius(5.0)
        .fill(bg_elevated())
        .border(1.0, border_subtle())
        .child(
            text(label.to_string())
                .font(inter_style(10.5, 600.0).lh(13.0))
                .color(color),
        )
}

fn code_block(content: &str, color: Color) -> El {
    el()
        .w_full()
        .px(10.0)
        .py(8.0)
        .radius(6.0)
        .fill(bg_code())
        .border(1.0, border_subtle())
        .child(
            text(content.to_string())
                .font(inter_style(11.5, 400.0).lh(16.0))
                .color(color)
                .wrap(),
        )
}

fn toggle_row(
    title: &str,
    subtitle: &str,
    checked: bool,
    key: &'static str,
    on_toggle: impl Fn(&mut CompanionState) + 'static,
    k: &Kit,
) -> El {
    row()
        .w_full()
        .py(4.0)
        .items_center()
        .justify_between()
        .gap(12.0)
        .child(
            col()
                .grow(1.0)
                .shrink()
                .min_w(0.0)
                .gap(2.0)
                .child(
                    text(title.to_string())
                        .font(inter_style(13.0, 500.0).lh(16.0))
                        .color(text_primary()),
                )
                .child(
                    text(subtitle.to_string())
                        .font(inter_style(11.5, 400.0).lh(15.0))
                        .color(text_dim()),
                ),
        )
        .child(
            Switch::new(checked)
                .key(key)
                .label(title)
                .hide_label()
                .track_on_color(text_primary())
                .on_toggle(on_toggle)
                .build(k),
        )
}

fn truncate(s: &str, max: usize) -> String {
    if s.chars().count() <= max {
        s.to_string()
    } else {
        format!("{}…", s.chars().take(max.saturating_sub(1)).collect::<String>())
    }
}

fn self_mic_matches(configured: &Option<String>, candidate: Option<&str>) -> bool {
    match (configured.as_deref().map(str::trim).filter(|s| !s.is_empty()), candidate) {
        (None, None) => true,
        (Some(a), Some(b)) => a == b,
        _ => false,
    }
}

fn short_model(m: &str) -> String {
    m.replace("gemini-4-", "").replace("gemini-", "")
}

/// Inline BYOK API Key + Base URL override + live "Test API" card rendered right inside
/// the OpenAI / Anthropic / Gemini provider area in Settings → Model.
fn build_byok_config_section(s: &CompanionState, k: &Kit) -> El {
    let (key_label, key_placeholder, url_placeholder, key_edit, url_edit, kind) =
        match s.cfg_snapshot.provider {
            ProviderKind::OpenAiByok => (
                "OpenAI API Key",
                "sk-...",
                "https://api.openai.com/v1 (optional proxy/compatible endpoint)",
                &s.openai_key_edit,
                &s.openai_url_edit,
                ProviderKind::OpenAiByok,
            ),
            ProviderKind::AnthropicByok => (
                "Anthropic API Key",
                "sk-ant-...",
                "https://api.anthropic.com (optional proxy/gateway URL)",
                &s.anthropic_key_edit,
                &s.anthropic_url_edit,
                ProviderKind::AnthropicByok,
            ),
            _ => (
                "Gemini API Key",
                "AIza...",
                "https://generativelanguage.googleapis.com (optional URL override)",
                &s.gemini_key_edit,
                &s.gemini_url_edit,
                ProviderKind::GeminiByok,
            ),
        };

    let key_input = match kind {
        ProviderKind::OpenAiByok => TextInput::new(key_edit)
            .secure()
            .width(None)
            .placeholder(key_placeholder)
            .on_edit(|s: &mut CompanionState| &mut s.openai_key_edit)
            .on_blur(|s: &mut CompanionState, _| s.commit_config(true))
            .build(k)
            .label(key_label),
        ProviderKind::AnthropicByok => TextInput::new(key_edit)
            .secure()
            .width(None)
            .placeholder(key_placeholder)
            .on_edit(|s: &mut CompanionState| &mut s.anthropic_key_edit)
            .on_blur(|s: &mut CompanionState, _| s.commit_config(true))
            .build(k)
            .label(key_label),
        _ => TextInput::new(key_edit)
            .secure()
            .width(None)
            .placeholder(key_placeholder)
            .on_edit(|s: &mut CompanionState| &mut s.gemini_key_edit)
            .on_blur(|s: &mut CompanionState, _| s.commit_config(true))
            .build(k)
            .label(key_label),
    };

    let url_input = match kind {
        ProviderKind::OpenAiByok => TextInput::new(url_edit)
            .width(None)
            .placeholder(url_placeholder)
            .on_edit(|s: &mut CompanionState| &mut s.openai_url_edit)
            .on_blur(|s: &mut CompanionState, _| s.commit_config(true))
            .build(k)
            .label("Base URL override"),
        ProviderKind::AnthropicByok => TextInput::new(url_edit)
            .width(None)
            .placeholder(url_placeholder)
            .on_edit(|s: &mut CompanionState| &mut s.anthropic_url_edit)
            .on_blur(|s: &mut CompanionState, _| s.commit_config(true))
            .build(k)
            .label("Base URL override"),
        _ => TextInput::new(url_edit)
            .width(None)
            .placeholder(url_placeholder)
            .on_edit(|s: &mut CompanionState| &mut s.gemini_url_edit)
            .on_blur(|s: &mut CompanionState, _| s.commit_config(true))
            .build(k)
            .label("Base URL override"),
    };

    let status_el = if let Some((ok, ref msg)) = s.byok_test_status {
        text(msg.clone())
            .font(inter_style(11.5, 500.0).lh(15.0))
            .color(if ok { Color::srgb(0x4ADE80) } else { Color::srgb(0xF87171) })
            .truncate()
            .grow(1.0)
            .shrink()
            .min_w(0.0)
    } else {
        field_label("Keys and URL overrides save automatically on blur or Save.")
    };

    col()
        .w_full()
        .mt(4.0)
        .px(12.0)
        .py(12.0)
        .gap(10.0)
        .radius(8.0)
        .fill(bg_code())
        .border(1.0, border_subtle())
        .child(
            row()
                .w_full()
                .gap(12.0)
                .child(
                    col()
                        .grow(1.0)
                        .shrink()
                        .min_w(0.0)
                        .gap(4.0)
                        .child(field_label(key_label))
                        .child(key_input),
                )
                .child(
                    col()
                        .grow(1.0)
                        .shrink()
                        .min_w(0.0)
                        .gap(4.0)
                        .child(field_label("Base URL Override (Optional)"))
                        .child(url_input),
                ),
        )
        .child(if kind == ProviderKind::OpenAiByok {
            let mut presets = row().w_full().flex_wrap().gap(6.0).items_center();
            presets = presets.child(field_label("Presets:"));
            for (label, url) in [
                ("OpenAI", ""),
                ("OpenRouter", "https://openrouter.ai/api/v1"),
                ("Ollama (Local)", "http://127.0.0.1:11434/v1"),
                ("LM Studio (Local)", "http://127.0.0.1:1234/v1"),
            ] {
                let active = s.openai_url_edit.text.trim().eq_ignore_ascii_case(url);
                let target_url = url.to_string();
                presets = presets.child(
                    row()
                        .key(format!("byok-preset-{label}"))
                        .px(8.0)
                        .py(4.0)
                        .radius(5.0)
                        .fill(if active { bg_hover() } else { bg_elevated() })
                        .border(1.0, if active { text_primary().alpha(0.55) } else { border_subtle() })
                        .hover(bg_hover())
                        .on_press(move |s: &mut CompanionState| {
                            s.openai_url_edit = TextEdit::new(&target_url);
                            s.commit_config(true);
                        })
                        .child(
                            text(label)
                                .font(inter_style(11.0, if active { 600.0 } else { 400.0 }).lh(14.0))
                                .color(if active { text_primary() } else { text_muted() }),
                        ),
                );
            }
            presets
        } else {
            row()
        })
        .child(
            row()
                .w_full()
                .gap(10.0)
                .items_center()
                .child(
                    Button::new(if s.byok_testing { "Testing…" } else { "Test API" })
                        .disabled(s.byok_testing)
                        .variant(ButtonVariant::Contrast)
                        .control_size(ControlSize::Small)
                        .on_press(|s: &mut CompanionState| s.test_current_byok())
                        .build(k)
                        .key("btn-test-byok"),
                )
                .child(status_el),
        )
}

/// Captures a live key chord when interactive shortcut recording is active.
fn handle_key_capture(s: &mut CompanionState, ev: &KeyEvent, _tx: &mut Tx) -> bool {
    if !s.recording_hotkey {
        return false;
    }
    if ev.key == Key::Escape {
        s.recording_hotkey = false;
        s.hotkey_error = None;
        s.toast = Some("Shortcut recording cancelled".into());
        return true;
    }
    if matches!(ev.key, Key::Modifier { .. }) {
        return true;
    }

    let key_part = match &ev.key {
        Key::Text(t) if t == " " => Some("Space".to_string()),
        Key::Text(t) if t.len() == 1 && t.as_bytes()[0].is_ascii_alphanumeric() => {
            Some(t.to_ascii_uppercase())
        }
        Key::Command(' ') => Some("Space".to_string()),
        Key::Command(c) if c.is_ascii_alphanumeric() => Some(c.to_ascii_uppercase().to_string()),
        Key::Function(n) if (1..=24).contains(n) && *n != 12 => Some(format!("F{}", n)),
        _ => None,
    };

    let Some(key_name) = key_part else {
        s.hotkey_error = Some("Use Ctrl, Alt, or Shift + Space, letter, digit, or F1–F11".into());
        return true;
    };

    let mut parts = Vec::new();
    #[cfg(target_os = "macos")]
    if ev.mods.cmd {
        parts.push("Cmd".to_string());
    }
    if ev.mods.ctrl || (ev.mods.cmd && cfg!(not(target_os = "macos"))) {
        parts.push("Ctrl".to_string());
    }
    if ev.mods.alt {
        parts.push("Alt".to_string());
    }
    if ev.mods.shift {
        parts.push("Shift".to_string());
    }
    if parts.is_empty() {
        s.hotkey_error = Some("Hold at least one modifier (Ctrl, Alt, or Shift) with the key".into());
        return true;
    }
    parts.push(key_name);
    let chord = parts.join("+");
    s.apply_recorded_hotkey(chord);
    true
}

/// Where the app lives while its window is closed.
const TRAY: &str = if cfg!(target_os = "macos") { "menu bar" } else { "tray" };

/// Handles closes that come from the system, such as Alt+F4, Cmd+W or the taskbar's Close window.
fn handle_close_request(s: &mut CompanionState, _tx: &mut Tx) -> CloseResponse {
    if s.hide_to_tray(crate::notch::tray_ready()) {
        CloseResponse::Defer
    } else {
        CloseResponse::Close
    }
}

/// Applies the executable's embedded GLIDE PNG icon (`glide.ico` resource #1) to our Win32 window
/// so the Windows taskbar and Alt-Tab switcher show the crisp GLIDE logo instead of a generic exe icon.
#[cfg(windows)]
fn apply_window_icon_from_exe() {
    use windows::core::{w, PCWSTR};
    use windows::Win32::Foundation::{LPARAM, WPARAM};
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::UI::WindowsAndMessaging::{
        FindWindowW, LoadImageW, SendMessageW, ICON_BIG, ICON_SMALL, IMAGE_ICON, LR_DEFAULTCOLOR,
        WM_SETICON,
    };
    unsafe {
        let hwnd = FindWindowW(PCWSTR::null(), w!("GLIDE")).unwrap_or_default();
        if hwnd.0.is_null() {
            return;
        }
        let Ok(hmod) = GetModuleHandleW(None) else { return };
        let res_id = PCWSTR(1usize as *const u16);
        if let Ok(sm) = LoadImageW(hmod, res_id, IMAGE_ICON, 16, 16, LR_DEFAULTCOLOR) {
            if !sm.is_invalid() {
                let _ = SendMessageW(hwnd, WM_SETICON, WPARAM(ICON_SMALL as usize), LPARAM(sm.0 as isize));
            }
        }
        if let Ok(lg) = LoadImageW(hmod, res_id, IMAGE_ICON, 64, 64, LR_DEFAULTCOLOR) {
            if !lg.is_invalid() {
                let _ = SendMessageW(hwnd, WM_SETICON, WPARAM(ICON_BIG as usize), LPARAM(lg.0 as isize));
            }
        }
    }
}

/// Launches the pure-Rust GPU-rendered Rune Companion App window.
pub fn run_rune_companion(deps: Arc<AppDeps>) {
    let spec = AppSpec::<CompanionState> {
        fonts: rune_theme_opencode::FONTS,
        families: rune_theme_opencode::FAMILIES,
        ..AppSpec::new(
            "GLIDE",
            (1140.0, 720.0),
            CompanionState::preview_demo,
            view,
        )
    };

    let app = App::new(spec)
        .color_scheme(ColorScheme::Dark)
        .titlebar(Titlebar::new(34.0).controls(false))
        .on_key_capture(handle_key_capture)
        .on_close_request(handle_close_request);
    let handle = app.handle();
    let ready_handle = handle.clone();
    let init_handle = handle.clone();
    let init_deps = Arc::clone(&deps);
    let ready_deps = Arc::clone(&deps);

    app.init(move || CompanionState::from_deps(Arc::clone(&init_deps), Some(init_handle.clone())))
        .on_ready(move |_| {
            #[cfg(windows)]
            apply_window_icon_from_exe();
            if ready_deps.start_in_background && crate::notch::tray_ready() {
                ready_handle.hide();
            }
            #[cfg(target_os = "macos")]
            crate::notch::attach(ready_handle.clone());
            if !welcome_marker().is_file() {
                let intro = ready_handle.clone();
                ready_deps.runtime.spawn(async move {
                    let start = std::time::Instant::now();
                    loop {
                        let seconds = start.elapsed().as_secs_f32();
                        intro.update(move |s, _| s.intro_seconds = seconds);
                        if seconds >= 1.45 { break; }
                        tokio::time::sleep(Duration::from_millis(16)).await;
                    }
                });
            }
            let updates = ready_handle.clone();
            ready_deps.runtime.spawn(async move {
                loop {
                    updates.update(|s, _| s.check_updates());
                    tokio::time::sleep(Duration::from_secs(6 * 60 * 60)).await;
                }
            });
            // Reconcile external CLI sign-ins as well as browser callbacks after the login terminal exits.
            let auth_handle = ready_handle.clone();
            let auth_deps = Arc::clone(&ready_deps);
            ready_deps.runtime.spawn(async move {
                loop {
                    tokio::time::sleep(Duration::from_secs(15)).await;
                    let kind = ProviderKind::Antigravity;
                    let cfg = auth_deps.config.read().clone();
                    if cfg.provider != kind || auth_deps.harness.status().running { continue; }
                    let id = cfg.account_id(&kind);
                    let fresh = glide_providers::discovery::discover_provider(kind.clone(), false).await;
                    if fresh.signed_in.is_none() { continue; }
                    auth_handle.update(move |s, _| {
                        if s.connecting.is_some() || s.live_status.running || s.cfg_snapshot.provider != kind
                            || s.cfg_snapshot.account_id(&kind) != id { return; }
                        let Some(old) = s.providers.iter_mut().find(|p| p.kind == kind) else { return };
                        if old.signed_in == fresh.signed_in && old.account_email == fresh.account_email {return;}
                        *old = fresh;
                        s.connection_note = None;
                        s.reset_session();
                        if let Some(deps) = &s.deps {
                            let engine = deps.harness.providers.for_account(id);
                            deps.runtime.spawn(async move { engine.disconnect(&kind).await; });
                        }
                        s.trigger_provider_discovery(true);
                    });
                }
            });
            // 1. Initial fast CLI probe + automatic background live model discovery
            let probe_handle = ready_handle.clone();
            let probe_deps = Arc::clone(&ready_deps);
            probe_deps.runtime.spawn(async move {
                let quick = probe_all_providers(false).await;
                probe_handle.update(move |s, _| {
                    if s.discovery_version != 0 { return; }
                    s.providers = quick;
                    s.discovering_providers = false;
                });
                let live = probe_all_providers(true).await;
                probe_handle.update(move |s, _| {
                    if s.discovery_version != 0 { return; }
                    s.providers = live;
                });
            });

            // 2. Reactive TraceStore event stream -> pushes UI updates immediately (0% idle spin!)
            let trace_handle = ready_handle.clone();
            let trace_deps = Arc::clone(&ready_deps);
            let trace_rt = trace_deps.runtime.clone();
            trace_rt.spawn(async move {
                let mut rx = trace_deps.harness.traces.subscribe();
                while !matches!(rx.recv().await, Err(tokio::sync::broadcast::error::RecvError::Closed)) {
                    while rx.try_recv().is_ok() {}
                    trace_handle.update(|s, _| s.sync_from_live());
                }
            });

            // 3. Lightweight heartbeat ONLY while voice/agent is active or Notch requested Companion focus
            let pulse_handle = ready_handle.clone();
            let pulse_deps = Arc::clone(&ready_deps);
            let pulse_rt = pulse_deps.runtime.clone();
            pulse_rt.spawn(async move {
                let mut was_active = false;
                let mut was_running = false;
                let mut voice_state = None;
                let mut notch_hidden = pulse_deps.config.read().hide_notch;
                loop {
                    tokio::time::sleep(Duration::from_millis(120)).await;
                    if pulse_deps.quit_signal.load(Ordering::SeqCst) {
                        pulse_handle.quit();
                        break;
                    }
                    let running = pulse_deps.harness.status().running;
                    let listening = pulse_deps.voice.is_listening();
                    let open_req = pulse_deps
                        .open_companion_signal
                        .swap(false, Ordering::SeqCst)
                        | pulse_deps.instance.open_requested();

                    if open_req { pulse_handle.open(); }
                    if (running || listening) && !was_active { crate::notch::wake(); }
                    let pulse_voice = pulse_deps.voice.ui_state();
                    let next = (pulse_voice.ready, pulse_voice.last_error.clone());
                    let voice_changed = voice_state.as_ref() != Some(&next);
                    voice_state = Some(next);
                    // Voice can change this setting. Without this, the next save here would undo it.
                    let hidden = pulse_deps.config.read().hide_notch;
                    if std::mem::replace(&mut notch_hidden, hidden) != hidden {
                        pulse_handle.update(move |s, _| s.cfg_snapshot.hide_notch = hidden);
                    }
                    if running || listening || was_active || open_req || voice_changed {
                        let pulse_deps_status = pulse_deps.harness.status();
                        pulse_handle.update(move |s, _| {
                            s.live_status = pulse_deps_status;
                            s.voice_ui = pulse_voice;
                            if !running && was_running { s.sync_from_live(); }
                        });
                    }
                    was_active = running || listening;
                    was_running = running;
                }
            });
        })
        .run();
}

/// Renders the Rune UI headlessly to a PNG file (zero display required!) so we can visually inspect it.
pub fn render_headless_snap(out_path: &str, tab: ActiveTab, screen: &str) -> anyhow::Result<()> {
    use rune::render::cpu_boot::{CpuPainter, Scene, Target};

    let mut state = CompanionState::preview_demo();
    state.tab = tab;
    match screen {
        "welcome" => state.setup_page = Some(0),
        "setup" => {state.setup_page = Some(1); state.voice_ui.ready = false; state.voice_ui.listening = false;}
        "ready" => state.setup_page = Some(2),
        "fresh" => {
            state.setup_page = Some(2);
            for p in &mut state.providers {p.installed = false; p.signed_in = None;}
        }
        "home" => state.runs.clear(),
        "details" => state.details = true,
        "providers" => { state.tab = ActiveTab::Models; state.settings_page = 3; }
        "add-provider" => {
            state.tab = ActiveTab::Models;
            state.settings_page = 3;
            state.adding_account = Some(ProviderKind::Codex);
            state.account_name = TextEdit::new("Work");
        }
        "accounts" => {
            state.tab = ActiveTab::Models;
            state.settings_page = 3;
            state.cfg_snapshot.add_account(ProviderKind::Codex, "Work", "gpt-6-luna")?;
            if let Some(p) = state.providers.iter_mut().find(|p| p.kind == ProviderKind::Codex) {
                p.signed_in = Some(false);
            }
        }
        "updates" => { state.tab = ActiveTab::Models; state.settings_page = 4; }
        "controls" => { state.tab = ActiveTab::Models; state.settings_page = 2; }
        "byok" => {
            state.tab = ActiveTab::Models;
            state.settings_page = 0;
            state.cfg_snapshot.provider = ProviderKind::OpenAiByok;
            state.cfg_snapshot.model = "gpt-5.4-mini".into();
            state.model_edit = TextEdit::new("gpt-5.4-mini");
        }
        "voice" => { state.tab = ActiveTab::Models; state.settings_page = 1; }
        _ => {}
    }
    let w_pt = 1180.0f32;
    let h_pt = 740.0f32;
    let scale = 1.5f32;
    let mut rt = rune::Runtime::new(state, view, (w_pt, h_pt), rune::Env::new(true, scale));
    for font_bytes in rune_theme_opencode::FONTS {
        rt.add_font(font_bytes.to_vec());
    }
    rt.set_font_families(
        rune_theme_opencode::FAMILIES.0,
        rune_theme_opencode::FAMILIES.1,
    );
    rt.frame(0.0);
    rt.frame(0.1);

    let px_w = (w_pt * scale).round() as u32;
    let px_h = (h_pt * scale).round() as u32;
    let stride = px_w as usize * 4;
    let mut bgra = vec![0u8; stride * px_h as usize];
    let mut painter = CpuPainter::new(2);
    {
        let core = rt.core_mut();
        painter.fill_masks(&mut core.text.atlas);
        let scene = Scene::new(
            &core.instances,
            &core.text.atlas,
            &core.images,
            (px_w, px_h),
            core.clear_color(),
        )
        .srgb_blend(core.srgb_blend());
        painter
            .paint(&scene, &mut Target::with_stride(&mut bgra, px_w, px_h, stride))
            .map_err(|e| anyhow::anyhow!("Rune CpuPainter failed: {:?}", e))?;
    }

    // Convert BGRA (premultiplied) -> straight RGBA for FramePixels::to_png()
    let mut rgba = vec![0u8; bgra.len()];
    for (src, dst) in bgra.chunks_exact(4).zip(rgba.chunks_exact_mut(4)) {
        let a = src[3];
        if a == 255 {
            dst[0] = src[2];
            dst[1] = src[1];
            dst[2] = src[0];
            dst[3] = 255;
        } else if a > 0 {
            let af = a as f32 / 255.0;
            dst[0] = ((src[2] as f32 / af).round().clamp(0.0, 255.0)) as u8;
            dst[1] = ((src[1] as f32 / af).round().clamp(0.0, 255.0)) as u8;
            dst[2] = ((src[0] as f32 / af).round().clamp(0.0, 255.0)) as u8;
            dst[3] = a;
        }
    }

    let fp = rune::FramePixels {
        width: px_w,
        height: px_h,
        scale,
        rgba: rgba.into(),
    };
    let png = fp
        .to_png()
        .ok_or_else(|| anyhow::anyhow!("FramePixels::to_png returned None"))?;
    std::fs::write(out_path, png)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn runtime(close_to_tray: bool) -> rune::Runtime<CompanionState> {
        let app = App::new(AppSpec::new(
            "GLIDE test",
            (1140.0, 720.0),
            CompanionState::preview_demo,
            view,
        ));
        let handle = app.handle();
        app.init(move || {
            let mut state = CompanionState::preview_demo();
            state.app_handle = Some(handle);
            state.cfg_snapshot.close_to_tray = close_to_tray;
            state
        })
        .headless_runtime((1140.0, 720.0), rune::Env::new(true, 1.0))
    }

    #[test]
    fn closing_only_hides_to_tray_when_enabled_and_recoverable() {
        assert!(runtime(true).state.hide_to_tray(true));
        assert!(!runtime(false).state.hide_to_tray(true), "off by default: close still quits");
        assert!(!runtime(true).state.hide_to_tray(false), "never hide without a tray icon to return from");

        let mut detached = CompanionState::preview_demo();
        detached.cfg_snapshot.close_to_tray = true;
        assert!(!detached.hide_to_tray(true), "nothing to hide without a window");
    }

    #[test]
    fn system_close_request_quits_when_the_tray_icon_is_missing() {
        // No notch thread runs in tests, so there is no tray icon.
        let mut rt = runtime(true);
        let mut response = CloseResponse::Defer;
        rt.update(|s, tx| response = handle_close_request(s, tx));
        assert_eq!(response, CloseResponse::Close);
    }
}
