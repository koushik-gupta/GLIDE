#[cfg(all(test, windows, target_arch = "x86_64"))]
mod replay;

use crate::corrector::ContextSpeechCorrector;
use crate::ffi::TranscribeEngine;
use crate::resampler::Resampler16k;
use crate::ring::AudioRingBuffer;
use crate::silero::VadEngine;
use crate::speaker::{SpeakerProfile, SpeakerVerifier};
use crate::speech_out::SpeechFeedbackGuard;
use crate::steerer::{classify_speech_signal, IncrementalWordSteerer, SteerDecision};
use anyhow::{anyhow, Result};
use glide_core::{SteerEvent, SteerSignal, SteeringHub, VoiceConfig};
use cpal::traits::{DeviceTrait, HostTrait, StreamTrait};
use parking_lot::RwLock;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc};
use std::time::{Duration, Instant};

#[derive(Debug, Clone, Default)]
pub struct VoiceUiState {
    pub ready: bool,
    pub listening: bool,
    pub monitoring: bool,
    pub enrollment_started: Option<Instant>,
    pub enrollment_result: Option<String>,
    /// True when the local STT model was automatically unloaded after inactivity to free RAM.
    /// Pressing the mic shortcut reloads it seamlessly on demand.
    pub unloaded_idle: bool,
    /// True during the brief ~500ms window while an unloaded STT model is reloading into RAM.
    pub reloading: bool,
    pub mic_name: String,
    pub backend_label: String,
    pub partial_transcript: String,
    pub last_heard: String,
    /// Only actual VAD frames refresh the indicator, never background RMS.
    pub last_voice_frame: Option<Instant>,
    pub rms_level: f32,
    pub waveform: [f32; 16],
    pub last_error: Option<String>,
}

enum VoiceCmd {
    Reload(VoiceConfig),
    MonitorFeedback,
    StartListening,
    StopListening,
    FinishListening,
    SetDevice(Option<String>),
    Shutdown,
}

/// Names every microphone (deduplicated, with the system default listed first).
#[cfg(not(target_os = "macos"))]
pub fn list_input_devices() -> Vec<String> {
    let host = cpal::default_host();
    let default_name = host
        .default_input_device()
        .and_then(|d| d.name().ok());
    let mut names = Vec::new();
    if let Some(ref def) = default_name {
        names.push(def.clone());
    }
    if let Ok(devs) = host.input_devices() {
        for d in devs {
            if let Ok(name) = d.name() {
                if !name.trim().is_empty() && !names.iter().any(|existing| existing == &name) {
                    names.push(name);
                }
            }
        }
    }
    names
}

/// Names every microphone (deduplicated, with the system default listed first).
/// Safe on the main thread: cpal opens each microphone to list it, which makes macOS ask for
/// access and blocks the caller until the user answers. This only reads device properties.
#[cfg(target_os = "macos")]
pub fn list_input_devices() -> Vec<String> {
    use coreaudio::audio_unit::macos_helpers::{get_audio_device_ids, get_default_device_id, get_device_name};
    let mut names = Vec::new();
    let devices = get_audio_device_ids().unwrap_or_default();
    for id in get_default_device_id(true).into_iter().chain(devices) {
        if !crate::echo::has_input(id) {
            continue;
        }
        if let Ok(name) = get_device_name(id) {
            if !name.trim().is_empty() && !names.contains(&name) {
                names.push(name);
            }
        }
    }
    names
}

fn select_input_device(preferred: Option<&str>) -> Result<cpal::Device> {
    let host = cpal::default_host();
    if let Some(target) = preferred.map(str::trim).filter(|s| !s.is_empty()) {
        if let Ok(devs) = host.input_devices() {
            for d in devs {
                if d.name().ok().as_deref() == Some(target) {
                    return Ok(d);
                }
            }
        }
        tracing::warn!(
            "Preferred microphone {:?} not found; falling back to system default",
            target
        );
    }
    host.default_input_device()
        .ok_or_else(|| anyhow!("no default microphone found"))
}

/// Manages true always-listening local WASAPI microphone capture, anti-aliased 16 kHz resampling,
/// Moonshine Medium / local streaming STT (`transcribe.dll`), pre-speech buffered VAD,
/// and live ~3-word mid-flight steering into `SteeringHub`.
#[derive(Clone)]
pub struct VoiceEngine {
    tx: mpsc::Sender<VoiceCmd>,
    ui_state: Arc<RwLock<VoiceUiState>>,
    listening_flag: Arc<AtomicBool>,
    confirm_intercept: Arc<AtomicBool>,
    confirm_transcript: Arc<RwLock<String>>,
    corrector: ContextSpeechCorrector,
    speech_guard: SpeechFeedbackGuard,
}

pub type SpeechObserver = Box<dyn Fn(u64, &str, &str, Vec<f32>) + Send>;

impl VoiceEngine {
    pub fn start(cfg: VoiceConfig, hub: SteeringHub) -> Self {
        Self::start_with_observer(cfg, hub, None)
    }

    pub fn start_with_observer(cfg: VoiceConfig, hub: SteeringHub, observer: Option<SpeechObserver>) -> Self {
        let (tx, rx) = mpsc::channel::<VoiceCmd>();
        let ui_state = Arc::new(RwLock::new(VoiceUiState {
            backend_label: "Initializing local STT...".into(),
            ..Default::default()
        }));
        let listening_flag = Arc::new(AtomicBool::new(false));
        let confirm_intercept = Arc::new(AtomicBool::new(false));
        let confirm_transcript = Arc::new(RwLock::new(String::new()));
        let corrector = ContextSpeechCorrector::new();
        let speech_guard = SpeechFeedbackGuard::new(cfg.feedback_mode);

        let ui_bg = Arc::clone(&ui_state);
        let flag_bg = Arc::clone(&listening_flag);
        let confirm_flag_bg = Arc::clone(&confirm_intercept);
        let confirm_text_bg = Arc::clone(&confirm_transcript);
        let corr_bg = corrector.clone();
        let guard_bg = speech_guard.clone();
        std::thread::Builder::new()
            .name("glide-voice-worker".into())
            .spawn(move || {
                run_voice_worker(
                    cfg,
                    hub,
                    rx,
                    ui_bg,
                    flag_bg,
                    confirm_flag_bg,
                    confirm_text_bg,
                    corr_bg,
                    guard_bg,
                    observer,
                );
            })
            .ok();

        Self {
            tx,
            ui_state,
            listening_flag,
            confirm_intercept,
            confirm_transcript,
            corrector,
            speech_guard,
        }
    }

    /// Routes live STT transcripts into the human confirmation popup without sending
    /// `"yes"` / `"no"` as a new agent task into `SteeringHub`.
    pub fn set_confirm_intercept(&self, active: bool) {
        self.confirm_transcript.write().clear();
        self.confirm_intercept.store(active, Ordering::SeqCst);
    }

    pub fn confirm_transcript(&self) -> String {
        self.confirm_transcript.read().clone()
    }

    pub fn corrector(&self) -> &ContextSpeechCorrector {
        &self.corrector
    }

    pub fn speech_guard(&self) -> &SpeechFeedbackGuard {
        &self.speech_guard
    }

    pub fn reload(&self, config: VoiceConfig) {
        let _ = self.tx.send(VoiceCmd::Reload(config));
    }

    /// Open the mic only for local interruption keywords while playing a reply.
    pub fn monitor_feedback(&self) {
        let _ = self.tx.send(VoiceCmd::MonitorFeedback);
    }

    /// Capture one local sample without routing it as a desktop command.
    pub fn enroll_speaker(&self) {
        let mut state = self.ui_state.write();
        if !state.ready || self.is_listening() || self.confirm_intercept.load(Ordering::SeqCst) {
            return;
        }
        state.enrollment_started = Some(Instant::now());
        state.enrollment_result = None;
        drop(state);
        self.start_listening();
    }

    pub fn start_listening(&self) {
        self.speech_guard.cancel_on_barge_in();
        self.listening_flag.store(true, Ordering::SeqCst);
        let _ = self.tx.send(VoiceCmd::StartListening);
    }

    /// Unlike cancellation, key release must pass the tail through normal
    /// transcription, speaker verification, echo and cancellation checks.
    pub fn finish_listening(&self) {
        let _ = self.tx.send(VoiceCmd::FinishListening);
    }

    pub fn stop_listening(&self) {
        self.listening_flag.store(false, Ordering::SeqCst);
        let _ = self.tx.send(VoiceCmd::StopListening);
    }

    /// Preserve the current listening state when selecting an input device.
    pub fn set_input_device(&self, device_name: Option<String>) {
        let _ = self.tx.send(VoiceCmd::SetDevice(device_name));
    }

    pub fn toggle_listening(&self) -> bool {
        if self.is_listening() {
            self.stop_listening();
            false
        } else {
            self.start_listening();
            true
        }
    }

    pub fn is_listening(&self) -> bool {
        self.listening_flag.load(Ordering::SeqCst)
    }

    pub fn ui_state(&self) -> VoiceUiState {
        self.ui_state.read().clone()
    }

    pub fn shutdown(&self) {
        self.speech_guard.cancel_on_barge_in();
        self.listening_flag.store(false, Ordering::SeqCst);
        let _ = self.tx.send(VoiceCmd::Shutdown);
    }
}

#[allow(clippy::too_many_arguments)]
fn run_voice_worker(
    cfg: VoiceConfig,
    hub: SteeringHub,
    cmd_rx: mpsc::Receiver<VoiceCmd>,
    ui: Arc<RwLock<VoiceUiState>>,
    listening_flag: Arc<AtomicBool>,
    confirm_intercept: Arc<AtomicBool>,
    confirm_transcript: Arc<RwLock<String>>,
    corrector: ContextSpeechCorrector,
    speech_guard: SpeechFeedbackGuard,
    observer: Option<SpeechObserver>,
) {
    let mut cfg = cfg;
    // Automatic listening on startup is distinct from turning on the mic.
    // Preserve an explicit activation across model reloads and device changes.
    #[cfg(target_os = "linux")]
    let mut user_activated = false;
    loop {
        let Some(next) = run_with_config(
            &cfg,
            &hub,
            &cmd_rx,
            &ui,
            &listening_flag,
            &confirm_intercept,
            &confirm_transcript,
            &corrector,
            &speech_guard,
            &observer,
            #[cfg(target_os = "linux")]
            &mut user_activated,
        ) else {
            break;
        };
        cfg = next;
    }
}

#[allow(clippy::too_many_arguments)]
fn run_with_config(
    cfg: &VoiceConfig,
    hub: &SteeringHub,
    cmd_rx: &mpsc::Receiver<VoiceCmd>,
    ui: &Arc<RwLock<VoiceUiState>>,
    listening_flag: &Arc<AtomicBool>,
    confirm_intercept: &Arc<AtomicBool>,
    confirm_transcript: &Arc<RwLock<String>>,
    corrector: &ContextSpeechCorrector,
    speech_guard: &SpeechFeedbackGuard,
    observer: &Option<SpeechObserver>,
    #[cfg(target_os = "linux")] user_activated: &mut bool,
) -> Option<VoiceConfig> {
    speech_guard.set_mode(cfg.feedback_mode);
    let profile = SpeakerProfile::load(&SpeakerProfile::default_path());
    let mut speaker_verifier = SpeakerVerifier::new(
        cfg.speaker_filter_enabled,
        cfg.speaker_threshold,
        profile,
    );
    let mut engine: Option<TranscribeEngine> = None;
    let mut active_backend_label = String::new();
    let mut unloaded_for_idle = false;
    if cfg.enabled {
        match TranscribeEngine::load_for_voice(cfg) {
            Ok(eng) => {
                let label = format!("{} (transcribe.cpp {})", eng.model_label(), eng.version());
                tracing::info!("Local STT ready: {}", label);
                active_backend_label = label.clone();
                let mut st = ui.write();
                st.ready = true;
                st.unloaded_idle = false;
                st.reloading = false;
                st.backend_label = label;
                st.last_error = None;
                engine = Some(eng);
            }
            Err(e) => {
                tracing::warn!("Local STT unavailable (text steering still active): {e:#}");
                let mut st = ui.write();
                st.ready = false;
                st.unloaded_idle = false;
                st.reloading = false;
                st.backend_label = "Text mode (local speech model unavailable)".into();
                st.last_error = Some(format!("{e:#}"));
            }
        }
    } else {
        let mut st = ui.write();
        st.unloaded_idle = false;
        st.reloading = false;
        st.backend_label = "Voice disabled in settings".into();
    }

    let mut steerer = IncrementalWordSteerer::new(cfg.steer_word_stride);
    let mut vad: Option<VadEngine> = Some(VadEngine::load_or_fallback(
        Path::new(&cfg.vad_model_path),
        cfg.vad_silence_ms.clamp(380, 1100),
        32,
    ));

    let mut selected_device: Option<String> = cfg.input_device.clone();
    let mut idle_since = Instant::now();

    #[cfg(target_os = "macos")]
    let mut quiet_mic = None;
    #[cfg(target_os = "macos")]
    if engine.is_some() && crate::echo::microphone_allowed() {
        if let Ok(name) = select_input_device(selected_device.as_deref()).and_then(|d| Ok(d.name()?)) {
            prepare_quiet_mic(&mut quiet_mic, &name);
        }
    }

    // Auto-start true always-listening mode as soon as local STT is ready!
    if engine.is_some() && cfg.always_listening {
        listening_flag.store(true, Ordering::SeqCst);
    }

    loop {
        let monitoring = cfg.enabled && (engine.is_some() || unloaded_for_idle)
            && (cfg.wake_on_hey_glide || speech_guard.is_speaking());
        if listening_flag.load(Ordering::SeqCst) || monitoring {
            // If the STT model was unloaded during idle standby, reload it seamlessly on demand!
            if engine.is_none() && unloaded_for_idle && cfg.enabled {
                {
                    let mut st = ui.write();
                    st.reloading = true;
                    st.backend_label = "Loading speech model…".into();
                    st.last_error = None;
                }
                match TranscribeEngine::load_for_voice(cfg) {
                    Ok(eng) => {
                        let label = format!("{} (transcribe.cpp {})", eng.model_label(), eng.version());
                        tracing::info!("Reloaded local STT on shortcut wake: {}", label);
                        active_backend_label = label.clone();
                        engine = Some(eng);
                        vad = Some(VadEngine::load_or_fallback(
                            Path::new(&cfg.vad_model_path),
                            cfg.vad_silence_ms.clamp(380, 1100),
                            32,
                        ));
                        unloaded_for_idle = false;
                        let mut st = ui.write();
                        st.ready = true;
                        st.unloaded_idle = false;
                        st.reloading = false;
                        st.backend_label = label;
                    }
                    Err(e) => {
                        tracing::error!("Failed to reload STT model on wake: {e:#}");
                        listening_flag.store(false, Ordering::SeqCst);
                        let mut st = ui.write();
                        unloaded_for_idle = false;
                        st.ready = false;
                        st.reloading = false;
                        st.unloaded_idle = false;
                        st.last_error = Some(format!("Speech reload failed: {e:#}"));
                        continue;
                    }
                }
            }

            let Some(ref mut stt) = engine else {
                listening_flag.store(false, Ordering::SeqCst);
                continue;
            };
            let vad_ref = vad.get_or_insert_with(|| {
                VadEngine::load_or_fallback(
                    Path::new(&cfg.vad_model_path),
                    cfg.vad_silence_ms.clamp(380, 1100),
                    32,
                )
            });

            steerer.reset();
            vad_ref.reset();
            {
                let mut st = ui.write();
                st.listening = false;
                st.partial_transcript.clear();
                st.last_error = None;
            }

            // Keep native device handles here. The same decoder loop can also run
            // against finite 16 kHz recordings without opening a microphone.
            let res = (|| {
                #[cfg(target_os = "macos")]
                crate::echo::ask_for_microphone();
                let device = select_input_device(selected_device.as_deref())?;
                let dev_name = device.name().unwrap_or_else(|_| "Default Mic".into());
                #[cfg(target_os = "macos")]
                let quiet = {
                    prepare_quiet_mic(&mut quiet_mic, &dev_name);
                    quiet_mic.as_mut().map(|mic| mic.listen()).transpose()?
                };
                #[cfg(target_os = "macos")]
                tracing::trace!(target: "glide_echo_probe", voice_processing = quiet.is_some(), mic = %dev_name, "capture opened");
                #[cfg(target_os = "macos")]
                let plain = if quiet.is_none() { Some(start_plain_mic(&device, &dev_name, cfg.raw_microphone)?) } else { None };
                #[cfg(not(target_os = "macos"))]
                let plain = Some(start_plain_mic(&device, &dev_name, cfg.raw_microphone)?);
                let pcm_rx = plain.as_ref().map(|(_, rx)| rx);
                #[cfg(target_os = "macos")]
                let pcm_rx = quiet.as_ref().map(|mic| mic.audio()).or(pcm_rx);
                let pcm_rx = pcm_rx.ok_or_else(|| anyhow!("no microphone started"))?;
                {
                    let mut state = ui.write();
                    state.mic_name = dev_name;
                    state.listening = listening_flag.load(Ordering::SeqCst);
                    state.monitoring = !state.listening;
                }
                run_continuous_listening(
                    stt,
                    &mut steerer,
                    vad_ref,
                    &hub,
                    &ui,
                    &listening_flag,
                    &confirm_intercept,
                    &confirm_transcript,
                    &cmd_rx,
                    &mut selected_device,
                    cfg.wake_on_hey_glide,
                    pcm_rx,
                    cfg.contextual_correction,
                    corrector,
                    &mut speaker_verifier,
                    speech_guard,
                    observer,
                    #[cfg(target_os = "linux")]
                    user_activated,
                    #[cfg(target_os = "macos")]
                    || quiet.as_ref().is_some_and(|mic| !mic.output_unchanged()),
                )
            })();

            ui.write().monitoring = false;
            stt.reset();
            idle_since = Instant::now();
            match res {
                Ok(ListenExit::Reload(cfg)) => return Some(cfg),
                Ok(ListenExit::Shutdown) => {
                    let mut st = ui.write();
                    st.listening = false;
                    st.rms_level = 0.0;
                    st.waveform = [0.0; 16];
                    break;
                }
                Ok(ListenExit::SwitchDevice) => {
                    // Immediately re-enter the loop with the newly selected microphone!
                    continue;
                }
                Ok(ListenExit::Muted) => {
                    if !listening_flag.load(Ordering::SeqCst) {
                        ui.write().enrollment_started = None;
                    }
                    #[cfg(target_os = "linux")]
                    { *user_activated = false; }
                    let mut st = ui.write();
                    st.listening = false;
                    st.rms_level = 0.0;
                    st.waveform = [0.0; 16];
                }
                Err(e) => {
                    #[cfg(target_os = "macos")]
                    {
                        quiet_mic = None;
                    }
                    tracing::error!("Always-listening mic stream error: {e:#}");
                    {
                        let mut st = ui.write();
                        st.listening = false;
                        st.rms_level = 0.0;
                        st.waveform = [0.0; 16];
                        st.last_error = Some(format!("Mic error: {e:#}"));
                    }
                    // If user did not mute, retry cleanly after a short backoff (e.g. USB mic reconnect)
                    if monitoring || listening_flag.load(Ordering::SeqCst) {
                        std::thread::sleep(Duration::from_secs(2));
                    }
                }
            }
            continue;
        }

        // Idle / muted: block on commands with 0% CPU usage; if `idle_unload_secs > 0` and
        // the STT model is still loaded in RAM, wake once when the timeout expires to free it!
        let cmd_res = if cfg.idle_unload_secs > 0 && engine.is_some() {
            let limit = Duration::from_secs(cfg.idle_unload_secs);
            let remaining = limit.saturating_sub(idle_since.elapsed());
            if remaining.is_zero() {
                Err(mpsc::RecvTimeoutError::Timeout)
            } else {
                cmd_rx.recv_timeout(remaining)
            }
        } else {
            cmd_rx.recv().map_err(|_| mpsc::RecvTimeoutError::Disconnected)
        };

        match cmd_res {
            Ok(VoiceCmd::Reload(cfg)) => return Some(cfg),
            Ok(VoiceCmd::Shutdown) | Err(mpsc::RecvTimeoutError::Disconnected) => break,
            Err(mpsc::RecvTimeoutError::Timeout) => {
                if engine.take().is_some() {
                    vad = None;
                    unloaded_for_idle = true;
                    tracing::info!(
                        "Unloaded local STT model after {}s of inactivity to save RAM (will reload on shortcut)",
                        cfg.idle_unload_secs
                    );
                    let mut st = ui.write();
                    st.ready = true;
                    st.unloaded_idle = true;
                    st.reloading = false;
                    st.backend_label = if active_backend_label.is_empty() {
                        "Standby (model unloaded to save RAM)".into()
                    } else {
                        format!("{} · Standby (unloaded)", active_backend_label)
                    };
                }
            }
            Ok(VoiceCmd::MonitorFeedback) => {}
            Ok(VoiceCmd::StartListening) => {
                if engine.is_some() || (unloaded_for_idle && cfg.enabled) {
                    #[cfg(target_os = "linux")]
                    { *user_activated = true; }
                    listening_flag.store(true, Ordering::SeqCst);
                } else {
                    listening_flag.store(false, Ordering::SeqCst);
                }
            }
            Ok(VoiceCmd::SetDevice(dev)) => {
                selected_device = dev;
            }
            Ok(VoiceCmd::StopListening | VoiceCmd::FinishListening) => {
                #[cfg(target_os = "linux")]
                { *user_activated = false; }
                idle_since = Instant::now();
                listening_flag.store(false, Ordering::SeqCst);
                let mut st = ui.write();
                st.listening = false;
                st.rms_level = 0.0;
                st.waveform = [0.0; 16];
            }
        }
    }
    None
}

/// Sets up the microphone that leaves out the Mac's own sound. Without it the plain one is used.
#[cfg(target_os = "macos")]
fn prepare_quiet_mic(mic: &mut Option<crate::echo::QuietMic>, name: &str) {
    if mic.as_ref().is_none_or(|m| !m.fits(name)) {
        *mic = None;
        *mic = crate::echo::QuietMic::new(name)
            .inspect_err(|e| tracing::warn!("The Mac's own sound can't be left out of the microphone: {e:#}"))
            .ok();
    }
}

enum ListenExit {
    Reload(VoiceConfig),
    Muted,
    SwitchDevice,
    Shutdown,
}

/// Always use Windows WASAPI's native `default_input_config()` (e.g. 44.1 kHz or 48 kHz)
/// and resample cleanly with `Resampler16k`. Never override rate/channels on WASAPI shared mode!
fn open_default_input_config(
    device: &cpal::Device,
) -> Result<(cpal::StreamConfig, cpal::SampleFormat)> {
    let def = device.default_input_config()?;
    let fmt = def.sample_format();
    Ok((def.into(), fmt))
}

fn build_resampled_input_stream(
    device: &cpal::Device,
    stream_cfg: &cpal::StreamConfig,
    sample_fmt: cpal::SampleFormat,
    pcm_tx: mpsc::SyncSender<Vec<f32>>,
) -> Result<cpal::Stream> {
    let src_rate = stream_cfg.sample_rate.0;
    let channels = stream_cfg.channels as usize;
    let err_fn = |err| tracing::warn!("cpal audio input error: {err}");

    let stream = match sample_fmt {
        cpal::SampleFormat::F32 => {
            let mut resampler = Resampler16k::new(src_rate, channels);
            device.build_input_stream(
                stream_cfg,
                move |data: &[f32], _| {
                    let mono16 = resampler.push_interleaved(data);
                    if !mono16.is_empty() {
                        let _ = pcm_tx.try_send(mono16);
                    }
                },
                err_fn,
                None,
            )?
        }
        cpal::SampleFormat::I16 => {
            let mut resampler = Resampler16k::new(src_rate, channels);
            device.build_input_stream(
                stream_cfg,
                move |data: &[i16], _| {
                    let f32s: Vec<f32> = data.iter().map(|&s| s as f32 / 32768.0).collect();
                    let mono16 = resampler.push_interleaved(&f32s);
                    if !mono16.is_empty() {
                        let _ = pcm_tx.try_send(mono16);
                    }
                },
                err_fn,
                None,
            )?
        }
        cpal::SampleFormat::U16 => {
            let mut resampler = Resampler16k::new(src_rate, channels);
            device.build_input_stream(
                stream_cfg,
                move |data: &[u16], _| {
                    let f32s: Vec<f32> = data
                        .iter()
                        .map(|&s| (s as f32 - 32768.0) / 32768.0)
                        .collect();
                    let mono16 = resampler.push_interleaved(&f32s);
                    if !mono16.is_empty() {
                        let _ = pcm_tx.try_send(mono16);
                    }
                },
                err_fn,
                None,
            )?
        }
        other => return Err(anyhow!("unsupported mic sample format {:?}", other)),
    };
    Ok(stream)
}

/// Keeps the microphone on until it is dropped.
enum OpenMic {
    Shared { _stream: cpal::Stream },
    #[cfg(windows)]
    Raw { _mic: crate::raw_mic::RawMic },
}

/// Starts the microphone without the driver's effects.
#[cfg(windows)]
fn start_raw_mic(dev_name: &str) -> Result<(OpenMic, mpsc::Receiver<Vec<f32>>)> {
    let (pcm_tx, pcm_rx) = mpsc::sync_channel::<Vec<f32>>(1024);
    let mic = crate::raw_mic::RawMic::open(dev_name, move |rate, channels| {
        let mut resampler = Resampler16k::new(rate, channels);
        move |data: &[f32]| {
            let mono16 = resampler.push_interleaved(data);
            if !mono16.is_empty() {
                let _ = pcm_tx.try_send(mono16);
            }
        }
    })?;
    tracing::info!(
        "Always-listening mic started without driver effects: {} ({}Hz, {}ch)",
        dev_name, mic.sample_rate, mic.channels
    );
    Ok((OpenMic::Raw { _mic: mic }, pcm_rx))
}

/// Starts the microphone as it is, with whatever it hears.
#[cfg_attr(not(windows), allow(unused_variables))]
fn start_plain_mic(device: &cpal::Device, dev_name: &str, raw: bool) -> Result<(OpenMic, mpsc::Receiver<Vec<f32>>)> {
    #[cfg(windows)]
    if raw {
        match start_raw_mic(dev_name) {
            Ok(mic) => return Ok(mic),
            Err(e) => tracing::warn!("Using the microphone with the driver's effects: {e:#}"),
        }
    }
    let (stream_cfg, sample_fmt) = open_default_input_config(device)?;
    let src_rate = stream_cfg.sample_rate.0;
    let channels = stream_cfg.channels as usize;

    tracing::info!(
        "Always-listening mic started: {} ({}Hz, {}ch, {:?})",
        dev_name,
        src_rate,
        channels,
        sample_fmt
    );
    // Audio arrives in chunks of about 10 ms and is dropped once this is full. Qwen3 can take seconds
    // to decode a long window on a slow CPU, so keep about 10 s.
    let (pcm_tx, pcm_rx) = mpsc::sync_channel::<Vec<f32>>(1024);
    let stream = build_resampled_input_stream(device, &stream_cfg, sample_fmt, pcm_tx)?;
    stream.play()?;
    Ok((OpenMic::Shared { _stream: stream }, pcm_rx))
}

/// Runs ONE continuous always-listening mic session across unlimited utterances until muted, device-switched, or shutdown.
#[allow(clippy::too_many_arguments)]
fn run_continuous_listening(
    stt: &mut TranscribeEngine,
    steerer: &mut IncrementalWordSteerer,
    vad: &mut VadEngine,
    hub: &SteeringHub,
    ui: &Arc<RwLock<VoiceUiState>>,
    listening_flag: &Arc<AtomicBool>,
    confirm_intercept: &Arc<AtomicBool>,
    confirm_transcript: &Arc<RwLock<String>>,
    cmd_rx: &mpsc::Receiver<VoiceCmd>,
    selected_device: &mut Option<String>,
    wake_enabled: bool,
    pcm_rx: &mpsc::Receiver<Vec<f32>>,
    contextual_correction: bool,
    corrector: &ContextSpeechCorrector,
    speaker_verifier: &mut SpeakerVerifier,
    speech_guard: &SpeechFeedbackGuard,
    observer: &Option<SpeechObserver>,
    #[cfg(target_os = "linux")] user_activated: &mut bool,
    #[cfg(target_os = "macos")] output_changed: impl Fn() -> bool,
) -> Result<ListenExit> {
    // On macOS the voice-processed mic can hear a new command during a reply.
    // Standby still handles only its existing local controls.
    let suppress_playback = |standby| {
        (standby || !cfg!(target_os = "macos")) && speech_guard.suppress_commands()
    };
    let is_playback_echo = |heard: &str, is_stop| {
        !cfg!(target_os = "macos") && speech_guard.is_likely_self_echo(heard, is_stop)
    };
    let mut acc: Vec<f32> = Vec::with_capacity(4096);
    // Ephemeral timestamped ring buffer (~1.5s) replays only unconsumed frames across barge-in boundaries
    let mut ring = AudioRingBuffer::new(48);
    let mut recording = Vec::new();
    let mut utterance_pcm: Vec<f32> = Vec::with_capacity(16_000);
    let session_clock = Instant::now();
    let session = crate::steerer::next_session();
    let mut utterance = session;
    let mut utterance_onset_ms: Option<u64> = None;
    let mut last_voiced_ms: Option<u64> = None;
    let mut session_samples_16k: u64 = 0;
    let mut speech_epoch = hub.cancel_epoch();
    #[cfg(target_os = "linux")]
    let mut active_at_onset = false;
    #[cfg(target_os = "linux")]
    let mut partials = PartialCapture { hub, event: None, prepared: false };
    let mut stream_active = false;
    let mut last_partial = String::new();
    let mut speech_frames = 0usize;
    let mut quiet_frames = 0usize;
    let mut exit_reason = ListenExit::Muted;
    let silence_limit = vad.silence_limit_frames();
    let fuzzy_names = stt.allows_fuzzy_names();
    let mut missed = 0;
    #[cfg(target_os = "macos")]
    let mut output_checked = Instant::now();

    let mut standby = !listening_flag.load(Ordering::SeqCst);
    let mut playback = false;
    loop {
        let mut finish = false;
        let enrollment = ui.read().enrollment_started;
        if enrollment.is_some_and(|start| start.elapsed() > Duration::from_secs(15)) {
            let mut state = ui.write();
            state.enrollment_started = None;
            state.enrollment_result = Some("Recording timed out. Try again.".into());
            listening_flag.store(false, Ordering::SeqCst);
            return Ok(ListenExit::Muted);
        }
        let mut switch_now = false;
        while let Ok(c) = cmd_rx.try_recv() {
            match c {
                VoiceCmd::Reload(cfg) => return Ok(ListenExit::Reload(cfg)),
                VoiceCmd::MonitorFeedback => {}
                VoiceCmd::Shutdown => {
                    switch_now = true;
                    exit_reason = ListenExit::Shutdown;
                    listening_flag.store(false, Ordering::SeqCst);
                }
                VoiceCmd::FinishListening => {
                    listening_flag.store(false, Ordering::SeqCst);
                    ui.write().listening = false;
                    finish = stream_active;
                    break;
                }
                VoiceCmd::StopListening => {
                    switch_now = true;
                    exit_reason = ListenExit::Muted;
                    listening_flag.store(false, Ordering::SeqCst);
                }
                VoiceCmd::SetDevice(dev) => {
                    *selected_device = dev;
                    exit_reason = ListenExit::SwitchDevice;
                    switch_now = true;
                }
                VoiceCmd::StartListening => {
                    #[cfg(target_os = "linux")]
                    { *user_activated = true; }
                }
            }
        }
        // Reopen on a manual mode change so an in-flight standby utterance and
        // its pre-roll cannot become the first command of a new session.
        if switch_now
            || (!finish && standby == listening_flag.load(Ordering::SeqCst))
            || (!finish && standby && !wake_enabled && !speech_guard.is_speaking())
        {
            break;
        }

        #[cfg(target_os = "macos")]
        if !stream_active && output_checked.elapsed() >= Duration::from_secs(1) {
            output_checked = Instant::now();
            if output_changed() {
                exit_reason = ListenExit::SwitchDevice;
                break;
            }
        }

        // Pad the partial frame without taking any more microphone input.
        let chunk = if finish {
            vec![0.0; 512usize.saturating_sub(acc.len())]
        } else {
            match pcm_rx.recv_timeout(Duration::from_millis(35)) {
                Ok(c) => {
                    missed = 0;
                    c
                }
                // Sound arrives even in a silent room, so a long gap means the microphone is gone.
                Err(mpsc::RecvTimeoutError::Timeout) if cfg!(target_os = "macos") && missed >= 100 => {
                    return Err(anyhow!("the microphone stopped sending sound"));
                }
                Err(mpsc::RecvTimeoutError::Timeout) => {
                    missed += 1;
                    continue;
                }
                Err(mpsc::RecvTimeoutError::Disconnected) => break,
            }
        };

        acc.extend_from_slice(&chunk);
        while acc.len() >= 512 {
            let frame: Vec<f32> = acc.drain(..512).collect();
            session_samples_16k = session_samples_16k.saturating_add(512);
            let (voiced, rms, _prob, ended) = vad.process(&frame);
            let now_ms = session_clock.elapsed().as_millis() as u64;
            if voiced {
                last_voiced_ms = Some(now_ms);
            }
            let frame_seq = ring.push(now_ms, rms, voiced, frame.clone());

            if !standby {
                let mut st = ui.write();
                if voiced { st.last_voice_frame = Some(Instant::now()); }
                st.rms_level = rms;
                st.waveform.rotate_left(1);
                st.waveform[15] = (rms * 32.0).clamp(0.06, 1.0);
            }

            if !stream_active {
                if voiced {
                    playback = suppress_playback(standby);
                    stt.begin_stream()?;
                    stream_active = true;
                    utterance = crate::steerer::next_session();
                    utterance_onset_ms = Some(now_ms);
                    last_voiced_ms = Some(now_ms);
                    recording.clear();
                    utterance_pcm.clear();
                    speech_epoch = hub.cancel_epoch();
                    #[cfg(target_os = "linux")]
                    {
                        active_at_onset = hub.task_active();
                        partials.prepared = false;
                    }
                    steerer.reset();
                    last_partial.clear();
                    speech_frames = 0;
                    quiet_frames = 0;

                    // Replay ONLY unconsumed ring frames (up to 14 frames / ~448ms) so opening
                    // interruption syllables ("no, Ahmed") are never clipped or double-fed!
                    let lead = ring.take_unconsumed_pcm(14);
                    if !lead.is_empty() {
                        if observer.is_some() { recording.extend_from_slice(&lead); }
                        if utterance_pcm.len() < 48_000 {
                            utterance_pcm.extend_from_slice(&lead);
                        }
                        let _ = stt.feed_voiced(&lead, true);
                        // Current frame was included in `lead`, skip feeding it twice!
                        speech_frames += 1;
                        quiet_frames = 0;
                        continue;
                    }
                } else {
                    continue;
                }
            }

            speech_frames += 1;
            if voiced {
                quiet_frames = 0;
            } else {
                quiet_frames += 1;
            }
            ring.mark_consumed(frame_seq);
            if observer.is_some() { recording.extend_from_slice(&frame); }
            if voiced && utterance_pcm.len() < 48_000 {
                utterance_pcm.extend_from_slice(&frame);
            }

            // Feed clean un-distorted 16kHz PCM directly to local STT (Moonshine's CMVN frontend
            // and Nemotron's log-mel frontend handle low-RMS mics cleanly without pumping AGC).
            playback |= suppress_playback(standby);
            if let Ok(text) = stt.feed_voiced(&frame, voiced) {
                // D4.1 §2: Preserve trailing decoder boundary information BEFORE trimming!
                let had_trailing_ws = text.ends_with(char::is_whitespace);
                let trimmed = text.trim();
                #[cfg(target_os = "macos")]
                if !trimmed.is_empty() && trimmed != last_partial {
                    tracing::trace!(target: "glide_echo_probe", utterance, playback, text = %trimmed, "ASR partial before filtering");
                }
                if standby || playback {
                    // No partial transcript, steering, confirmations or cancel in standby.
                    if !trimmed.is_empty() && trimmed != last_partial {
                        last_partial = trimmed.to_owned();
                        if playback && matches!(local_control(trimmed), Some(MonitorAction::Silence)) {
                            speech_guard.cancel_on_barge_in();
                        }
                    }
                } else if !trimmed.is_empty() && trimmed != last_partial {
                    #[cfg(target_os = "linux")]
                    let previous = std::mem::take(&mut last_partial);
                    last_partial = trimmed.to_string();
                    #[cfg(not(target_os = "linux"))]
                    { ui.write().partial_transcript = last_partial.clone(); }

                    let confirming = confirm_intercept.load(Ordering::Relaxed);
                    let stop = !confirming && is_immediate_stop(&last_partial);
                    let blocked = enrollment.is_some() || confirming || stop || speaker_verifier.requires_verification()
                        || is_playback_echo(&last_partial, false)
                        || speech_epoch != hub.cancel_epoch();
                    #[cfg(target_os = "linux")]
                    let steering = partials.on_partial(ui, steerer, &previous, trimmed, PartialFrame {
                        blocked,
                        user_activated: *user_activated,
                        active_at_onset,
                        speech_epoch,
                        session,
                        utterance,
                        session_samples_16k,
                        utterance_onset_ms,
                        last_voiced_ms,
                    });
                    #[cfg(not(target_os = "linux"))]
                    let steering = !blocked;

                    // While the confirmation card is waiting for a spoken Yes/No, route speech
                    // exclusively to the confirm prompt without launching a separate agent task.
                    if confirming {
                        *confirm_transcript.write() = last_partial.clone();
                    } else if stop {
                        if !cfg!(target_os = "linux") || speech_epoch == hub.cancel_epoch() {
                            #[cfg(target_os = "linux")]
                            tracing::info!("Voice cancel keyword detected");
                            #[cfg(not(target_os = "linux"))]
                            tracing::info!("Voice cancel keyword detected: {:?}", last_partial);
                            hub.request_cancel();
                        }
                    } else if steering {
                        let corrected_out = if contextual_correction {
                            corrector.correct_with(&last_partial, fuzzy_names)
                        } else {
                            crate::corrector::CorrectionOutcome {
                                raw_transcript: last_partial.clone(),
                                corrected: last_partial.clone(),
                                applied_replacements: Vec::new(),
                            }
                        };
                        let steerer_input = if had_trailing_ws
                            && !corrected_out.corrected.ends_with(char::is_whitespace)
                        {
                            format!("{} ", corrected_out.corrected)
                        } else {
                            corrected_out.corrected.clone()
                        };
                        loop {
                            // Keep the whole completed phrase when deciding whether
                            // an active task should be interrupted. A three-word
                            // prefix can lose the action in "and then please open…".
                            let (decision, signal) = steerer.on_partial_adaptive(
                                &steerer_input, cfg!(target_os = "linux"),
                            );
                            match decision {
                                SteerDecision::Stop { .. } => {
                                    hub.request_cancel();
                                    break;
                                }
                                SteerDecision::Hold { raw } => {
                                    hub.set_paused(true);
                                    let mut ev = SteerEvent::voice_partial(raw.clone(), raw, 1)
                                        .in_session(session)
                                        .in_utterance(utterance)
                                        .with_revision(steerer.revision())
                                        .with_intent_generation(hub.intent_generation())
                                        .with_audio_sample_offset(session_samples_16k)
                                        .with_signal(SteerSignal::Hold)
                                        .with_raw_transcript(corrected_out.raw_transcript.clone());
                                    if let Some(onset) = utterance_onset_ms {
                                        ev = ev.with_speech_onset_ms(onset);
                                    }
                                    if let Some(lv) = last_voiced_ms {
                                        ev = ev.with_last_voiced_ms(lv);
                                    }
                                    ev.queued_epoch = Some(speech_epoch);
                                    hub.send(ev);
                                    break;
                                }
                                SteerDecision::PrepareSession { raw } => {
                                    #[cfg(target_os = "linux")]
                                    let raw = { let _ = raw; String::new() };
                                    let mut ev = SteerEvent::prepare_session(raw)
                                        .in_session(session)
                                        .in_utterance(utterance)
                                        .with_audio_sample_offset(session_samples_16k);
                                    if let Some(onset) = utterance_onset_ms {
                                        ev = ev.with_speech_onset_ms(onset);
                                    }
                                    ev.queued_epoch = Some(speech_epoch);
                                    hub.send(ev);
                                    break;
                                }
                                SteerDecision::EmitPartial {
                                    full,
                                    delta,
                                    word_count,
                                    ..
                                } => {
                                    // A stride can cut a valid longer hypothesis down to
                                    // just the name and an unstable word. Re-evaluate the
                                    // actual dispatched text before the planner sees it.
                                    #[cfg(target_os = "linux")]
                                    if !crate::audience::can_steer_early(&full, hub.task_active())
                                    {
                                        steerer.reset();
                                        break;
                                    }
                                    tracing::info!(
                                        "Voice steer ({} words, {:?}, rev={}): full={:?} delta={:?}",
                                        word_count,
                                        signal,
                                        steerer.revision(),
                                        full,
                                        delta
                                    );
                                    let mut ev = SteerEvent::voice_partial(full, delta, word_count)
                                        .in_session(session)
                                        .in_utterance(utterance)
                                        .with_revision(steerer.revision())
                                        .with_intent_generation(hub.intent_generation())
                                        .with_prefix_tail(
                                            steerer.stable_prefix(),
                                            steerer.provisional_tail(),
                                        )
                                        .with_audio_sample_offset(session_samples_16k)
                                        .with_signal(signal)
                                        .with_raw_transcript(corrected_out.raw_transcript.clone());
                                    if let Some(onset) = utterance_onset_ms {
                                        ev = ev.with_speech_onset_ms(onset);
                                    }
                                    if let Some(lv) = last_voiced_ms {
                                        ev = ev.with_last_voiced_ms(lv);
                                    }
                                    ev.queued_epoch = Some(speech_epoch);
                                    hub.send(ev);
                                }
                                SteerDecision::None | SteerDecision::Finalize { .. } => break,
                            }
                        }
                    }
                }
            }

            // Wall-clock gaps between recognizer updates are not pauses. On a
            // loaded CPU, several voiced frames can share the same transcript.
            // Thirteen consecutive silent 32 ms frames. Keep the configured
            // pause for dictation, incomplete commands and in-flight changes.
            // Still run the normal speaker, audience, echo and epoch checks.
            #[cfg(target_os = "linux")]
            let navigation_done = !active_at_onset && quiet_frames == 13 && silence_limit == 780 / 32
                && !confirm_intercept.load(Ordering::Relaxed) && !hub.task_active()
                && !steerer.has_started() && stt.decoded_through_pause()
                && !crate::audience::side_conversation(&last_partial)
                && hub.accepts_short_pause(&last_partial);
            #[cfg(not(target_os = "linux"))]
            let navigation_done = false;
            let vad_done = ended || quiet_frames >= silence_limit || navigation_done;
            let max_len = speech_frames >= 900;
            if (finish && acc.len() < 512) || vad_done || max_len {
                let speech_endpoint_ms = last_voiced_ms.map(|last|
                    (session_clock.elapsed().as_millis() as u64).saturating_sub(last));
                let final_text = stt.finalize().unwrap_or_else(|_| last_partial.clone());
                let stt_final_ms = last_voiced_ms.map(|last| (session_clock.elapsed().as_millis() as u64).saturating_sub(last));
                let chosen_raw = if final_text.trim().is_empty() {
                    last_partial.trim().to_string()
                } else {
                    final_text.trim().to_string()
                };

                // A playback or standby utterance stays isolated even if playback ends
                // or the shortcut changes mode while the final decode is in progress.
                if ui.read().enrollment_started.is_some() && !standby {
                    let mut sample = speaker_verifier.empty_for_enrollment();
                    let result = sample.enroll_sample("Local user", &utterance_pcm)
                        .and_then(|_| sample.profile().unwrap().save(&SpeakerProfile::default_path()));
                    let mut state = ui.write();
                    state.enrollment_started = None;
                    state.partial_transcript.clear();
                    state.enrollment_result = Some(match result {
                        Ok(()) => {
                            *speaker_verifier = sample;
                            "Voice profile saved. Enable Filter other voices to use it.".into()
                        }
                        Err(e) => format!("Could not enroll: {e}"),
                    });
                    listening_flag.store(false, Ordering::SeqCst);
                    return Ok(ListenExit::Muted);
                }
                let mut chosen_raw = chosen_raw;
                let monitored = playback || suppress_playback(standby);
                #[cfg(target_os = "macos")]
                tracing::trace!(target: "glide_echo_probe", utterance, playback = monitored, text = %chosen_raw, "ASR final before filtering");
                if standby || monitored {
                    let may_wake = standby && wake_enabled && !monitored
                        && !confirm_intercept.load(Ordering::SeqCst)
                        && !listening_flag.load(Ordering::SeqCst)
                        && speech_epoch == hub.cancel_epoch();
                    let action = if monitored && crate::speech_out::sounds_like_shush(&chosen_raw, &utterance_pcm) {
                        MonitorAction::Silence
                    } else {
                        monitor_action(&chosen_raw, may_wake, || {
                            speaker_verifier.verify(&utterance_pcm, false).should_accept_for_capture()
                        })
                    };
                    chosen_raw.clear();
                    match action {
                        MonitorAction::Ignore => {}
                        MonitorAction::Silence => { speech_guard.cancel_on_barge_in(); }
                        MonitorAction::Hide => { hub.send_app_commands(&[glide_core::AppCommand::HideOutput]); }
                        MonitorAction::Wake(command) => {
                            standby = false;
                            listening_flag.store(true, Ordering::SeqCst);
                            {
                                let mut state = ui.write();
                                state.monitoring = false;
                                state.listening = true;
                            }
                            #[cfg(target_os = "linux")]
                            { *user_activated = true; }
                            hub.send(SteerEvent::prepare_session(""));
                            chosen_raw = command;
                        }
                    }
                }

                // A task can end while the final decode is still running.
                // An aside heard during that task must not become a new goal.
                #[cfg(target_os = "linux")]
                let in_audience = |text| crate::audience::accept_final(text, active_at_onset || hub.task_active());
                #[cfg(not(target_os = "linux"))]
                let in_audience = |_: &str| true;

                let mut observe = |source: &str| {
                    if let Some(callback) = observer {
                        callback(utterance, source, &chosen_raw, std::mem::take(&mut recording));
                    }
                };
                if confirm_intercept.load(Ordering::Relaxed) {
                    if !chosen_raw.is_empty() && !speech_guard.is_likely_self_echo(&chosen_raw, is_cancel_command(&chosen_raw)) {
                        observe("confirmation");
                        *confirm_transcript.write() = chosen_raw.clone();
                        let mut st = ui.write();
                        st.last_heard = chosen_raw;
                        st.partial_transcript.clear();
                    } else {
                        ui.write().partial_transcript.clear();
                    }
                } else if cfg!(target_os = "linux") && is_cancel_command(&chosen_raw) {
                    if speech_epoch == hub.cancel_epoch() { hub.request_cancel(); }
                } else if !chosen_raw.is_empty() && !is_filler_noise(&chosen_raw) && in_audience(&chosen_raw) {
                    let is_stop = !cfg!(target_os = "linux") && is_cancel_command(&chosen_raw);
                    let spk = speaker_verifier.verify(&utterance_pcm, is_stop);
                    let echo = is_playback_echo(&chosen_raw, is_stop);
                    let corr = if contextual_correction {
                        corrector.correct_with(&chosen_raw, fuzzy_names)
                    } else {
                        crate::corrector::CorrectionOutcome {
                            raw_transcript: chosen_raw.clone(),
                            corrected: chosen_raw.clone(),
                            applied_replacements: Vec::new(),
                        }
                    };
                    let chosen = corr.corrected;
                    #[cfg(not(target_os = "linux"))]
                    {
                        tracing::info!(
                            "Voice utterance finalized: {:?} (speaker={:?}, echo={})",
                            chosen,
                            spk,
                            echo
                        );
                        let mut st = ui.write();
                        st.last_heard = chosen.clone();
                        st.partial_transcript.clear();
                    }
                    if is_stop {
                        observe("stop");
                        hub.request_cancel();
                    } else if echo || !spk.should_accept_for_capture() {
                        tracing::debug!("Ignored utterance (echo={} speaker={:?})", echo, spk);
                    } else if let Some(commands) = glide_core::app_command::parse(&chosen_raw)
                        .filter(|_| !steerer.has_started())
                    {
                        // Before the check for a cancel, because "Stop" may be heard before "listening".
                        tracing::info!("App commands: {commands:?}");
                        observe("control");
                        hub.send_app_commands(&commands);
                    } else if speech_epoch != hub.cancel_epoch() {
                        // Stop must also suppress a late confirmation after cancellation.
                    } else if let Some(fin) = steerer.finalize_utterance(&chosen) {
                        observe("voice");
                        #[cfg(target_os = "linux")]
                        { ui.write().last_heard = chosen.clone(); }
                        let mut ev = final_event(fin)
                            .in_session(session)
                            .in_utterance(utterance)
                            .with_intent_generation(hub.intent_generation())
                            .with_audio_sample_offset(session_samples_16k)
                            .with_raw_transcript(corr.raw_transcript);
                        ev.stt_final_ms = stt_final_ms;
                        ev.speech_endpoint_ms = speech_endpoint_ms;
                        ev.queued_epoch = Some(speech_epoch);
                        if let Some(onset) = utterance_onset_ms {
                            ev = ev.with_speech_onset_ms(onset);
                        }
                        if let Some(lv) = last_voiced_ms {
                            ev = ev.with_last_voiced_ms(lv);
                        }
                        #[cfg(target_os = "linux")]
                        partials.send_final(ev, speech_epoch);
                        #[cfg(not(target_os = "linux"))]
                        hub.send(ev);
                    }
                } else if !cfg!(target_os = "linux") {
                    ui.write().partial_transcript.clear();
                }
                #[cfg(target_os = "linux")]
                {
                    partials.finish();
                    ui.write().partial_transcript.clear();
                }

                // Reset ONLY this utterance and STAY ALWAYS LISTENING!
                stt.reset();
                steerer.reset();
                vad.reset_utterance();
                utterance_pcm.clear();
                utterance_onset_ms = None;
                last_voiced_ms = None;
                last_partial.clear();
                stream_active = false;
                speech_frames = 0;
                quiet_frames = 0;
            }
        }
        if finish { break; }
    }

    Ok(exit_reason)
}

// Preserve the revision allocated before reset. An unchanged partial needs
// one explicit end, so pending work can finish without scheduling it again.
fn final_event(fin: crate::steerer::FinalizedSpeech) -> SteerEvent {
    if fin.text_changed {
        let sig = classify_speech_signal(&fin.full);
        SteerEvent::voice_final(fin.full, fin.word_count)
            .with_revision(fin.revision)
            .with_signal(sig)
    } else {
        SteerEvent::utterance_end(fin.full, fin.word_count, fin.revision)
    }
}

#[cfg(target_os = "linux")]
#[derive(Clone, Copy)]
struct PartialFrame {
    blocked: bool,
    user_activated: bool,
    active_at_onset: bool,
    speech_epoch: u64,
    session: u64,
    utterance: u64,
    session_samples_16k: u64,
    utterance_onset_ms: Option<u64>,
    last_voiced_ms: Option<u64>,
}

#[cfg(target_os = "linux")]
struct PartialCapture<'a> {
    hub: &'a SteeringHub,
    event: Option<SteerEvent>,
    prepared: bool,
}

#[cfg(target_os = "linux")]
impl PartialCapture<'_> {
    /// Return true only for normal adaptive steering. An idle, unaddressed
    /// request may dispatch one local prerequisite, never the entire partial.
    fn on_partial(
        &mut self,
        ui: &RwLock<VoiceUiState>,
        steerer: &mut IncrementalWordSteerer,
        previous: &str,
        text: &str,
        frame: PartialFrame,
    ) -> bool {
        use crate::audience;
        let active = self.hub.task_active();
        let blocked = frame.blocked || frame.speech_epoch != self.hub.cancel_epoch();
        if !blocked && audience::show_partial(text, active, frame.user_activated) {
            ui.write().partial_transcript = text.to_owned();
        } else {
            ui.write().partial_transcript.clear();
        }
        if blocked || self.event.is_some() {
            return false;
        }
        if active || audience::addressed(text) {
            return audience::can_steer_early(text, active);
        }
        if frame.active_at_onset || steerer.has_started() || !audience::direct_request(text) {
            return false;
        }
        if !self.prepared {
            // Warm readiness without disclosing speculative text to a planner.
            let mut ev = SteerEvent::prepare_session("");
            ev.queued_epoch = Some(frame.speech_epoch);
            self.hub.send(ev);
            self.prepared = true;
        }
        if let Some(head) = audience::navigation_head(previous, text, frame.user_activated)
            && self.hub.accepts_early_navigation(&head)
            && let (SteerDecision::EmitPartial { full, delta, word_count, .. }, _) =
                steerer.on_partial_adaptive(&format!("{head} "), true)
            && full == head
        {
            let mut ev = SteerEvent::voice_partial(full, delta, word_count)
                .in_session(frame.session)
                .in_utterance(frame.utterance)
                .with_revision(steerer.revision())
                .with_intent_generation(self.hub.intent_generation())
                .with_audio_sample_offset(frame.session_samples_16k)
                .with_signal(SteerSignal::DirectLocal);
            if let Some(t) = frame.utterance_onset_ms { ev = ev.with_speech_onset_ms(t); }
            if let Some(t) = frame.last_voiced_ms { ev = ev.with_last_voiced_ms(t); }
            ev.queued_epoch = Some(frame.speech_epoch);
            let mut end = SteerEvent::utterance_end(head, word_count, ev.revision + 1)
                .in_session(frame.session).in_utterance(frame.utterance);
            end.queued_epoch = Some(frame.speech_epoch);
            self.event = Some(end);
            self.hub.send(ev);
        }
        false
    }

    fn send_final(&mut self, mut ev: SteerEvent, speech_epoch: u64) {
        self.event = None;
        if speech_epoch == self.hub.cancel_epoch() {
            ev.queued_epoch = Some(speech_epoch);
            self.hub.send(ev);
        }
    }

    // On mute, disconnect or a filtered final, seal only the accepted clause.
    fn finish(&mut self) {
        if let Some(end) = self.event.take()
            && end.queued_epoch == Some(self.hub.cancel_epoch())
        {
            self.hub.send(end);
        }
    }
}

#[cfg(target_os = "linux")]
impl Drop for PartialCapture<'_> {
    fn drop(&mut self) {
        self.finish();
    }
}

#[cfg(target_os = "linux")]
#[test]
fn idle_microphone_shows_the_request_then_dispatches_one_navigation() {
    let hub = SteeringHub::new().with_early_navigation(|head| head == "open youtube");
    let mut rx = hub.subscribe();
    let ui = RwLock::new(VoiceUiState::default());
    let mut steerer = IncrementalWordSteerer::new(3);
    let mut partials = PartialCapture { hub: &hub, event: None, prepared: false };
    let frame = PartialFrame {
        blocked: false, user_activated: true, active_at_onset: false,
        speech_epoch: hub.cancel_epoch(), session: 31, utterance: 32, session_samples_16k: 8000,
        utterance_onset_ms: Some(20), last_voiced_ms: Some(500),
    };
    let first = "Open YouTube";
    let boundary = "Open YouTube and";
    let request = "Open YouTube and search for cats";
    assert!(!hub.task_active());
    assert!(!partials.on_partial(&ui, &mut steerer, "", first, frame));
    assert_eq!(ui.read().partial_transcript, first);
    let prep = rx.try_recv().unwrap();
    assert_eq!(prep.signal, SteerSignal::PrepareSession);
    assert!(prep.text.is_empty() && rx.try_recv().is_err());
    assert!(!partials.on_partial(&ui, &mut steerer, first, boundary, frame));
    assert_eq!(ui.read().partial_transcript, boundary);
    let nav = rx.try_recv().unwrap();
    assert_eq!(nav.signal, SteerSignal::DirectLocal);
    assert_eq!(nav.text, "open youtube");
    assert!(!nav.is_final);
    hub.set_task_active(true);
    assert!(!partials.on_partial(&ui, &mut steerer, boundary, request, frame));
    assert_eq!(ui.read().partial_transcript, request);
    assert!(rx.try_recv().is_err());
    let fin = steerer.finalize_utterance(request).unwrap();
    assert_eq!(fin.delta.as_deref(), Some("and search for cats"));
    partials.send_final(final_event(fin).in_session(frame.session).in_utterance(frame.utterance), frame.speech_epoch);
    partials.finish();
    let end = rx.try_recv().unwrap();
    assert!(end.extends(&nav) && end.is_final && end.revision > nav.revision);
    assert_eq!(end.signal, SteerSignal::Speech);
    assert!(rx.try_recv().is_err());
}

#[cfg(target_os = "linux")]
#[test]
fn idle_navigation_requires_a_manual_mic_and_accepted_speech() {
    let hub = SteeringHub::new().with_early_navigation(|_| true);
    let mut rx = hub.subscribe();
    let ui = RwLock::new(VoiceUiState::default());
    let mut steerer = IncrementalWordSteerer::new(3);
    let mut partials = PartialCapture { hub: &hub, event: None, prepared: false };
    let frame = PartialFrame {
        blocked: false, user_activated: true, active_at_onset: false,
        speech_epoch: hub.cancel_epoch(), session: 31, utterance: 32, session_samples_16k: 8000,
        utterance_onset_ms: None, last_voiced_ms: None,
    };
    let aside = "I told him to open YouTube";
    for active in [true, false] {
        hub.set_task_active(active);
        assert!(!partials.on_partial(&ui, &mut steerer, "I told him", aside, frame));
        assert!(ui.read().partial_transcript.is_empty());
        assert!(!crate::audience::accept_final(aside, active));
        assert!(rx.try_recv().is_err());
    }
    let first = "Open YouTube";
    let next = "Open YouTube and";
    assert!(!partials.on_partial(&ui, &mut steerer, first, next, PartialFrame { blocked: true, ..frame }));
    assert!(ui.read().partial_transcript.is_empty() && rx.try_recv().is_err());
    assert!(!partials.on_partial(&ui, &mut steerer, first, next, PartialFrame { user_activated: false, ..frame }));
    assert_eq!(rx.try_recv().unwrap().signal, SteerSignal::PrepareSession);
    assert!(ui.read().partial_transcript.is_empty() && rx.try_recv().is_err());
    assert!(!partials.on_partial(&ui, &mut steerer, "", "Delete the file", frame));
    assert_eq!(ui.read().partial_transcript, "Delete the file");
    assert!(!steerer.has_started() && rx.try_recv().is_err());
    hub.request_cancel();
    assert_eq!(rx.try_recv().unwrap().signal, SteerSignal::Stop);
    assert!(!partials.on_partial(&ui, &mut steerer, first, next, frame));
    assert!(ui.read().partial_transcript.is_empty() && rx.try_recv().is_err());
}

#[cfg(target_os = "linux")]
#[test]
fn interrupted_navigation_seals_the_clause_once_unless_stopped() {
    let hub = SteeringHub::new();
    let mut rx = hub.subscribe();
    let pending = || {
        let mut event = SteerEvent::utterance_end("go to workspace two", 4, 2);
        event.queued_epoch = Some(hub.cancel_epoch());
        PartialCapture { hub: &hub, event: Some(event), prepared: false }
    };
    let mut end = pending();
    end.finish();
    drop(end);
    assert_eq!(rx.try_recv().unwrap().signal, SteerSignal::UtteranceEnd);
    assert!(rx.try_recv().is_err());
    let end = pending();
    hub.request_cancel();
    drop(end);
    assert_eq!(rx.try_recv().unwrap().signal, SteerSignal::Stop);
    assert!(rx.try_recv().is_err());
}

#[cfg(not(any(windows, target_os = "linux")))]
use self::is_cancel_command as is_immediate_stop;

#[cfg(any(windows, target_os = "linux"))]
fn is_immediate_stop(text: &str) -> bool {
    // A provisional "wait" or "never mind" can introduce a correction.
    // Cancelling the utterance here would discard everything after it.
    let clean = text.trim().trim_end_matches(['.', '!', '?', ',']).to_lowercase();
    !matches!(clean.as_str(), "wait" | "hold on" | "hold up" | "never mind" | "nevermind"
        | "cancel that" | "forget it" | "dont do that" | "don't do that")
        && is_cancel_command(text)
}

#[cfg(any(windows, target_os = "linux"))]
#[test]
fn wait_for_a_possible_correction_but_stop_immediately() {
    assert!(!is_immediate_stop("Wait,"));
    assert!(!is_immediate_stop("Never mind."));
    for text in ["Stop", "Cancel!", "Skydive, stop!", "Stop nu", "Afbryd", "Hej Skydive, annuller"] {
        assert!(is_immediate_stop(text), "{text}");
    }
    assert!(!is_immediate_stop("Don't stop"));
    assert!(!is_immediate_stop("Han sagde stop"));
}

/// Only local, harmless controls can cross the standby or playback boundary.
/// In particular "stop" must never cancel a task because it was read aloud.
#[derive(Debug, PartialEq)]
enum MonitorAction {
    Ignore,
    Silence,
    Hide,
    Wake(String),
}

fn local_control(text: &str) -> Option<MonitorAction> {
    use glide_core::AppCommand::{HideOutput, StopSpeaking};
    match glide_core::app_command::parse(text)?.as_slice() {
        [StopSpeaking] => Some(MonitorAction::Silence),
        [HideOutput] => Some(MonitorAction::Hide),
        _ => None,
    }
}

fn monitor_action(text: &str, may_wake: bool, verified: impl FnOnce() -> bool) -> MonitorAction {
    match local_control(text) {
        Some(MonitorAction::Silence) => MonitorAction::Silence,
        Some(MonitorAction::Hide) => if verified() { MonitorAction::Hide } else { MonitorAction::Ignore },
        None if may_wake => crate::steerer::hey_glide(text)
            .filter(|_| verified()).map_or(MonitorAction::Ignore, MonitorAction::Wake),
        _ => MonitorAction::Ignore,
    }
}

#[test]
fn standby_allows_only_scoped_controls() {
    use MonitorAction::*;
    for text in ["Shush!", "Quiet.", "Please be quiet", "Shush, please."] {
        assert_eq!(monitor_action(text, false, || true), Silence);
    }
    assert_eq!(monitor_action("Hide the output", false, || true), Hide);
    assert_eq!(monitor_action("Hide the output", true, || false), Ignore);
    for text in ["stop", "stop listening", "open the app", "quiet mode", "hide output and stop listening"] {
        assert_eq!(monitor_action(text, true, || true), Ignore, "{text}");
    }
    let request = "Hey Glide, what does this mean?";
    assert_eq!(monitor_action(request, false, || true), Ignore, "playback cannot wake");
    assert_eq!(monitor_action(request, true, || false), Ignore, "speaker rejected");
    assert_eq!(monitor_action("Hey Glide.", true, || true), Wake(String::new()));
    assert_eq!(monitor_action(request, true, || true), Wake("what does this mean?".into()));
}

fn is_cancel_command(text: &str) -> bool {
    let clean: String = text
        .chars()
        .filter(|c| c.is_alphanumeric() || c.is_whitespace())
        .collect::<String>()
        .trim()
        .to_ascii_lowercase();
    // Translated Hold signals retain their existing steering semantics.
    #[cfg(any(windows, target_os = "linux"))]
    if matches!(clean.as_str(), "wait" | "hold on" | "hold up") {
        return true;
    }
    let clean = glide_core::russian::command(&clean)
        .or_else(|| glide_core::arabic::command(&clean))
        .or_else(|| glide_core::indonesian::command(text).map(Into::into))
        .or_else(|| glide_core::romanian::command(text))
        .or_else(|| glide_core::french::command(text))
        .or_else(|| glide_core::turkish_command(text))
        .or_else(|| glide_core::chinese::command(text))
        .unwrap_or(clean);
    let mut command = clean.as_str();
    let prefixes = ["okay ", "ok ", "hey ", "no ", "wait ", "please ", "just "].into_iter();
    #[cfg(any(windows, target_os = "linux"))]
    let prefixes = prefixes.chain(["skydive ", "sky dive ", "glide ", "dive ", "hej ", "nej "]);
    while let Some(rest) = prefixes.clone().find_map(|p| command.strip_prefix(p)) {
        command = rest.trim_start();
    }
    let command = command.strip_suffix(" please").unwrap_or(command);
    #[cfg(any(windows, target_os = "linux"))]
    if matches!(command, "never mind" | "nevermind" | "forget it" | "lets stop"
        | "cancel all" | "stop everything" | "stop doing that" | "stop right now"
        | "dont do that" | "dont do it" | "do not do that" | "dont click" | "dont send it"
        | "i said stop" | "afbryd" | "annuller" | "stop nu" | "stop lige" | "stop det" | "stop alt")
    {
        return true;
    }
    matches!(command, "stop" | "cancel" | "abort" | "stop now" | "cancel that" | "stop it" | "stop that" | "stop this"
        | "stop stop" | "stop stop stop" | "stop drawing" | "stop typing" | "stop clicking" | "cancel it" | "cancel this")
}

#[test]
fn natural_stop_phrases_cancel_but_other_uses_of_stop_do_not() {
    for text in ["Stop.", "Okay, stop.", "ok stop", "No, wait, stop it!", "Stop please", "stop drawing"] {
        assert!(is_cancel_command(text), "{text}");
    }
    for text in ["Hey, GLIDE, stop", "Hey Skydive, stop!", "Wait!", "Never mind.", "Don't do that", "Stop everything"] {
        assert_eq!(is_cancel_command(text), cfg!(any(windows, target_os = "linux")), "{text}");
    }
    for text in ["Stop the music", "Don't stop", "Open the bus stop page", "Okay"] {
        assert!(!is_cancel_command(text), "{text}");
    }
}

#[test]
fn indonesian_stop_words_cancel_but_requests_that_contain_them_do_not() {
    for text in ["Berhenti.", "Berhenti, berhenti!", "Oke, stop dulu.", "Tolong hentikan", "Batal."] {
        assert!(is_cancel_command(text), "{text}");
    }
    for text in ["Jangan berhenti", "Jangan tutup jendela", "Batalkan", "Batalkan pesanan ini", "Berhenti berlangganan", "Tunggu"] {
        assert!(!is_cancel_command(text), "{text}");
    }
}

#[test]
fn french_stop_words_cancel_but_requests_that_contain_them_do_not() {
    for text in ["Arrête.", "Arrête, arrête !", "Bon, arrête-toi", "Arrête d'écrire", "Annuler"] {
        assert!(is_cancel_command(text), "{text}");
    }
    for text in ["Arrête la musique", "N'arrête pas", "Annule la commande", "D'accord", "Oui"] {
        assert!(!is_cancel_command(text), "{text}");
    }
}

#[test]
fn chinese_stop_words_cancel_but_requests_that_contain_them_do_not() {
    for text in ["停止。", "停下来！", "好了，停一下", "别画了", "取消"] {
        assert!(is_cancel_command(text), "{text}");
    }
    for text in ["停止播放音乐", "不要停止", "取消这个订单", "好的", "是的"] {
        assert!(!is_cancel_command(text), "{text}");
    }
}

#[test]
fn romanian_stop_words_cancel_but_requests_that_contain_them_do_not() {
    for text in ["Oprește.", "Oprește-te!", "Opreste", "Gata, oprește-te, te rog.", "Ajunge!", "Anulare"] {
        assert!(is_cancel_command(text), "{text}");
    }
    for text in ["Nu te opri", "Oprește muzica", "Anulează", "Anulează comanda", "Așteaptă", "Nu închide fereastra"] {
        assert!(!is_cancel_command(text), "{text}");
    }
}

#[cfg(test)]
fn same_transcript(a: &str, b: &str) -> bool {
    let normalized = |s: &str| s.trim().trim_end_matches(['.', '?', '!', ',']).to_lowercase();
    normalized(a) == normalized(b)
}

#[test]
fn confirmation_and_stray_speech_do_not_redirect_a_command() {
    assert!(same_transcript("Like this video.", "like this video"));
    assert!(!same_transcript("play this video", "pause this video"));
    assert!(is_filler_noise("I."));
    assert!(is_filler_noise("Uh, can you"));
    assert!(is_filler_noise("And you know"));
    assert!(!is_filler_noise("Pause."));
    assert!(!is_filler_noise("Yo what does this mean?"));
    assert!(!is_filler_noise("What's this?"));
    assert!(is_filler_noise("Yo, uh, what..."));
    assert!(!is_filler_noise("Open Google Docs"));
    assert!(is_filler_noise("Ну, эм"));
    assert!(!is_filler_noise("Да."));
    assert!(is_cancel_command("Стоп.") && is_cancel_command("Отмена."));
    // The start of "отмени последнее действие" must not cancel the run.
    assert!(!is_cancel_command("Отмени.") && !is_cancel_command("Отмени последнее действие"));
}

fn is_filler_noise(text: &str) -> bool {
    !crate::steerer::has_actionable_text(text)
}

/// Live diagnostic probe for `glide test-mic`: opens default WASAPI input, records `duration_ms`,
/// resamples to 16 kHz, and reports device info, sample count, ambient/peak RMS, and Silero neural VAD probabilities.
pub fn probe_microphone(duration_ms: u64) -> Result<String> {
    let cfg = glide_core::VoiceConfig::default();
    let host = cpal::default_host();
    let device = host
        .default_input_device()
        .ok_or_else(|| anyhow!("no default microphone found"))?;
    let dev_name = device.name().unwrap_or_else(|_| "Default Mic".into());
    let (stream_cfg, sample_fmt) = open_default_input_config(&device)?;
    let (pcm_tx, pcm_rx) = mpsc::sync_channel::<Vec<f32>>(256);
    let stream = build_resampled_input_stream(&device, &stream_cfg, sample_fmt, pcm_tx)?;
    stream.play()?;

    let mut vad = VadEngine::load_or_fallback(Path::new(&cfg.vad_model_path), 512, 32);
    let mut acc = Vec::new();
    let mut total_samples = 0usize;
    let mut peak_rms = 0.0f32;
    let mut min_rms = f32::MAX;
    let mut peak_prob = 0.0f32;
    let mut voiced_frames = 0usize;
    let mut total_frames = 0usize;
    let started = Instant::now();
    let target = Duration::from_millis(duration_ms.max(300));

    while started.elapsed() < target {
        if let Ok(chunk) = pcm_rx.recv_timeout(Duration::from_millis(40)) {
            total_samples += chunk.len();
            acc.extend_from_slice(&chunk);
            while acc.len() >= 512 {
                let frame: Vec<f32> = acc.drain(..512).collect();
                let (voiced, rms, prob, _) = vad.process(&frame);
                peak_rms = peak_rms.max(rms);
                min_rms = min_rms.min(rms);
                peak_prob = peak_prob.max(prob);
                if voiced {
                    voiced_frames += 1;
                }
                total_frames += 1;
            }
        }
    }
    drop(stream);

    Ok(format!(
        "Device: {} | Native: {}Hz {}ch {:?} | VAD: {} | 16kHz samples: {} ({} frames) | min_rms={:.5} peak_rms={:.5} | peak_speech_prob={:.3} | voiced_frames={}/{}",
        dev_name,
        stream_cfg.sample_rate.0,
        stream_cfg.channels,
        sample_fmt,
        vad.label(),
        total_samples,
        total_frames,
        if min_rms == f32::MAX { 0.0 } else { min_rms },
        peak_rms,
        peak_prob,
        voiced_frames,
        total_frames
    ))
}
