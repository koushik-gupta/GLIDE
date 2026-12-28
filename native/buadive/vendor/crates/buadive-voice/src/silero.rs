use crate::vad::SimpleVad;
use anyhow::{anyhow, Result};
use ort::session::Session;
use ort::value::Tensor;
use ort::environment::Environment;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

static ORT_ENV: OnceLock<std::result::Result<Environment, String>> = OnceLock::new();

#[cfg(not(windows))]
fn find_onnxruntime_dll(model: &Path) -> Option<PathBuf> {
    Some(model.with_file_name(buadive_core::paths::ONNX_LIB)).filter(|p| p.is_file())
}

#[cfg(windows)]
fn find_onnxruntime_dll(model: &Path) -> Option<PathBuf> {
    let local_app_data = std::env::var("LOCALAPPDATA")
        .unwrap_or_else(|_| r"C:\Users\alish\AppData\Local".to_string());
    let candidates = [
        model.with_file_name("onnxruntime.dll"),
        PathBuf::from(r"C:\AppsNew\LocalJarvis\.venv\Lib\site-packages\onnxruntime\capi\onnxruntime.dll"),
        PathBuf::from(format!(r"{local_app_data}\Handy\onnxruntime.dll")),
    ];
    candidates.into_iter().find(|p| p.is_file())
}

fn ensure_ort_env(model: &Path) -> Result<Environment> {
    let res = ORT_ENV.get_or_init(|| {
        let Some(dll) = find_onnxruntime_dll(model) else {
            return Err("ONNX Runtime is missing. Install the voice pack in Settings.".to_string());
        };
        let env = ort::init_from(&dll)
            .map_err(|e| format!("ort::init_from({}): {e}", dll.display()))?
            .build()
            .map_err(|e| format!("ort::EnvironmentBuilder::build: {e}"))?;
        tracing::info!("Loaded native ONNX Runtime dynamically from {}", dll.display());
        Ok(env)
    });
    match res {
        Ok(env) => Ok(env.clone()),
        Err(msg) => Err(anyhow!("{msg}")),
    }
}

/// Real neural Silero VAD (`silero_vad.onnx`) running locally on CPU via `onnxruntime.dll`.
/// Matches LocalJarvis's exact 512-sample (32ms @ 16kHz) streaming inference with 64-sample context
/// and `[2, 1, 128]` recurrent state, cleanly rejecting USB mic hum & fan noise while catching
/// natural speech at `p >= 0.50`.
pub struct SileroVad {
    session: Session,
    state: Vec<f32>,   // [2, 1, 128] = 256 f32s
    context: Vec<f32>, // 64 f32s
    in_speech: bool,
    silence_frames: usize,
    silence_limit_frames: usize,
    threshold: f32,
}

impl SileroVad {
    pub fn load(model_path: &Path, silence_ms: u64, frame_ms: u64) -> Result<Self> {
        if !model_path.is_file() {
            return Err(anyhow!("silero_vad.onnx not found at {}", model_path.display()));
        }
        let env = ensure_ort_env(model_path)?;
        let session = Session::builder(&env)
            .map_err(|e| anyhow!("Session::builder: {e}"))?
            .with_intra_threads(2)
            .map_err(|e| anyhow!("with_intra_threads: {e}"))?
            .with_inter_threads(1)
            .map_err(|e| anyhow!("with_inter_threads: {e}"))?
            .commit_from_file(model_path)
            .map_err(|e| anyhow!("failed to load {}: {e}", model_path.display()))?;

        let silence_limit_frames = ((silence_ms / frame_ms.max(1)).max(12)) as usize;
        Ok(Self {
            session,
            state: vec![0.0f32; 2 * 1 * 128],
            context: vec![0.0f32; 64],
            in_speech: false,
            silence_frames: 0,
            silence_limit_frames,
            threshold: 0.53,
        })
    }

    pub fn reset(&mut self) {
        self.state.fill(0.0);
        self.context.fill(0.0);
        self.in_speech = false;
        self.silence_frames = 0;
    }

    pub fn reset_utterance(&mut self) {
        self.in_speech = false;
        self.silence_frames = 0;
    }

    pub fn silence_limit_frames(&self) -> usize {
        self.silence_limit_frames
    }

    /// Runs Silero VAD on a 512-sample 16 kHz mono frame.
    /// Returns `(is_voiced_now, rms, speech_prob, utterance_ended)`.
    pub fn process(&mut self, frame: &[f32]) -> Result<(bool, f32, f32, bool)> {
        if frame.len() != 512 {
            return Err(anyhow!("SileroVad expects 512-sample frames, got {}", frame.len()));
        }
        let sum_sq: f32 = frame.iter().map(|s| s * s).sum();
        let rms = (sum_sq / frame.len() as f32).sqrt();

        let mut block = Vec::with_capacity(64 + 512);
        block.extend_from_slice(&self.context);
        block.extend_from_slice(frame);

        let input_tensor = Tensor::from_array(([1usize, 576usize], block))?;
        let state_tensor = Tensor::from_array(([2usize, 1usize, 128usize], self.state.clone()))?;
        let sr_tensor = Tensor::from_array((Vec::<usize>::new(), vec![16000_i64]))?;

        let outputs = self.session.run(ort::inputs![
            "input" => input_tensor,
            "state" => state_tensor,
            "sr" => sr_tensor,
        ])?;

        let (_, prob_slice) = outputs[0].try_extract_tensor::<f32>()?;
        let prob = prob_slice.first().copied().unwrap_or(0.0);

        let (_, next_state) = outputs[1].try_extract_tensor::<f32>()?;
        if next_state.len() == self.state.len() {
            self.state.copy_from_slice(next_state);
        }

        self.context.copy_from_slice(&frame[512 - 64..]);

        let voiced = prob >= self.threshold;
        if voiced {
            self.in_speech = true;
            self.silence_frames = 0;
            Ok((true, rms, prob, false))
        } else if self.in_speech {
            self.silence_frames += 1;
            if self.silence_frames >= self.silence_limit_frames {
                self.in_speech = false;
                self.silence_frames = 0;
                return Ok((false, rms, prob, true));
            }
            Ok((false, rms, prob, false))
        } else {
            Ok((false, rms, prob, false))
        }
    }
}

/// Unified VAD that uses neural `SileroVad` whenever `silero_vad.onnx` + `onnxruntime.dll` are
/// available, and falls back to `SimpleVad` otherwise.
pub enum VadEngine {
    Silero(SileroVad),
    Fallback(SimpleVad),
}

impl VadEngine {
    pub fn load_or_fallback(vad_model_path: &Path, silence_ms: u64, frame_ms: u64) -> Self {
        match SileroVad::load(vad_model_path, silence_ms, frame_ms) {
            Ok(s) => {
                tracing::info!("Neural Silero VAD ready ({})", vad_model_path.display());
                Self::Silero(s)
            }
            Err(e) => {
                tracing::warn!("Silero VAD unavailable, using fallback RMS VAD: {e:#}");
                Self::Fallback(SimpleVad::new(silence_ms, frame_ms))
            }
        }
    }

    pub fn label(&self) -> &'static str {
        match self {
            Self::Silero(_) => "Silero Neural VAD",
            Self::Fallback(_) => "Adaptive RMS VAD",
        }
    }

    pub fn reset(&mut self) {
        match self {
            Self::Silero(s) => s.reset(),
            Self::Fallback(f) => f.reset(),
        }
    }

    pub fn reset_utterance(&mut self) {
        match self {
            Self::Silero(s) => s.reset_utterance(),
            Self::Fallback(f) => f.reset_utterance(),
        }
    }

    pub fn silence_limit_frames(&self) -> usize {
        match self {
            Self::Silero(s) => s.silence_limit_frames(),
            Self::Fallback(f) => f.silence_limit_frames(),
        }
    }

    /// Returns `(is_voiced_now, rms, speech_prob, utterance_ended)`
    pub fn process(&mut self, frame: &[f32]) -> (bool, f32, f32, bool) {
        match self {
            Self::Silero(s) => match s.process(frame) {
                Ok(v) => v,
                Err(e) => {
                    tracing::warn!("SileroVad frame error: {e:#}");
                    (false, 0.0, 0.0, false)
                }
            },
            Self::Fallback(f) => {
                let (v, rms, ended) = f.process(frame);
                (v, rms, if v { 1.0 } else { 0.0 }, ended)
            }
        }
    }
}
