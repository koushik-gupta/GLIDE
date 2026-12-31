//! Pure-Rust local `OmniJev/OneJev-0.8B` multimodal System-1 decision client (`llama-server`).
//!
//! Runs `OneJev-0.8B.Q4_K_M.gguf` (641 MB) + `OneJev-0.8B.mmproj-Q8_0.gguf` (111 MB) locally via
//! `llama-server` with zero Python/PyTorch dependencies. Complements `Dive-Reflex-0.6B`:
//! - `Dive-Reflex-0.6B` = Hands & Reflexes (fast UIA/voice RIL v2 action generation, ~80-180 ms)
//! - `OneJev-0.8B`      = Eyes & Conscience (calibrated 0-output-token `noul`/`choice`/`score`
//!                        for offline voice aside/navigation gating + async visual screen verification)

use crate::discovery::resolve_executable;
use anyhow::{anyhow, Context, Result};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::net::TcpListener;
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, OnceLock};
use std::time::{Duration, Instant};
use tokio::process::{Child, Command};
use tokio::sync::Mutex;

pub const ONEJEV_MODEL_FILE: &str = "OneJev-0.8B.Q4_K_M.gguf";
pub const ONEJEV_MMPROJ_FILE: &str = "OneJev-0.8B.mmproj-Q8_0.gguf";
pub const DIVE_VISION_MODEL_FILE: &str = "dive-vision-0.8b-Q4_K_M.gguf";
pub const DIVE_VISION_MMPROJ_FILE: &str = "dive-vision-0.8b.mmproj-Q8_0.gguf";

const SYSTEM_PROMPT: &str = "Apply the question to the state. Choose exactly one of the listed options. \
Respond with only its uppercase letter, with no explanation or reasoning.";

const LETTERS: &[&str] = &[
    "A", "B", "C", "D", "E", "F", "G", "H", "I", "J", "K", "L", "M",
    "N", "O", "P", "Q", "R", "S", "T", "U", "V", "W", "X", "Y", "Z",
];

#[derive(Debug, Clone)]
pub struct OneJevStatus {
    pub model_path: Option<PathBuf>,
    pub mmproj_path: Option<PathBuf>,
    pub server_exe: Option<PathBuf>,
    pub total_size_mb: u64,
    /// True when the unified 4-mode `Dive-Vision-0.8B` model is installed and backing this slot.
    pub is_unified_vision: bool,
}

impl OneJevStatus {
    pub fn is_installed(&self) -> bool {
        self.model_path.is_some() && self.mmproj_path.is_some()
    }

    pub fn is_ready(&self) -> bool {
        self.model_path.is_some() && self.server_exe.is_some()
    }

    pub fn has_vision(&self) -> bool {
        self.is_ready() && self.mmproj_path.is_some()
    }

    pub fn summary(&self) -> String {
        let label = if self.is_unified_vision {
            "Dive-Vision 0.8B"
        } else {
            "OneJev 0.8B"
        };
        match (&self.model_path, &self.mmproj_path, &self.server_exe) {
            (Some(_), Some(_), Some(_)) => {
                format!("Ready · {label} · {} MB (Vision + Reflex + Voice, offline)", self.total_size_mb)
            }
            (Some(_), None, Some(_)) => {
                format!("Ready (text-only · {} MB; mmproj missing)", self.total_size_mb)
            }
            (Some(_), _, None) => "Installed, but llama-server not found (install ggml.llamacpp)".into(),
            (None, _, Some(_)) => "Not installed (752 MB · offline voice filter + visual verifier)".into(),
            (None, _, None) => "Not installed (752 MB · requires llama-server)".into(),
        }
    }
}

/// Returns `%LOCALAPPDATA%\GLIDE\vision-pack` (unified 4-mode `Dive-Vision-0.8B`).
pub fn vision_pack_dir() -> Option<PathBuf> {
    Some(
        glide_core::paths::local_data_root()?
            .join("GLIDE")
            .join("vision-pack"),
    )
}

/// Returns `%LOCALAPPDATA%\GLIDE\onejev-pack` (or platform equivalent).
pub fn onejev_pack_dir() -> Option<PathBuf> {
    Some(
        glide_core::paths::local_data_root()?
            .join("GLIDE")
            .join("onejev-pack"),
    )
}

/// Discovers the unified 4-mode `Dive-Vision-0.8B` local pack (`vision-pack/` or env overrides).
pub fn discover_dive_vision() -> OneJevStatus {
    let dir = vision_pack_dir();
    let model_path = std::env::var("GLIDE_VISION_MODEL")
        .ok()
        .map(PathBuf::from)
        .filter(|p| p.is_file())
        .or_else(|| {
            let d = dir.as_ref()?;
            [
                DIVE_VISION_MODEL_FILE,
                "dive-vision-0.8b-Q5_K_M.gguf",
                "dive-vision-0.8b-Q8_0.gguf",
            ]
            .iter()
            .map(|n| d.join(n))
            .find(|p| p.is_file())
        });
    let mmproj_path = std::env::var("GLIDE_VISION_MMPROJ")
        .ok()
        .map(PathBuf::from)
        .filter(|p| p.is_file())
        .or_else(|| {
            let d = dir.as_ref()?;
            [DIVE_VISION_MMPROJ_FILE, "dive-vision-0.8b.mmproj-f16.gguf"]
                .iter()
                .map(|n| d.join(n))
                .find(|p| p.is_file())
        });
    let mut bytes = 0u64;
    if let Some(ref p) = model_path {
        bytes += std::fs::metadata(p).map(|m| m.len()).unwrap_or(0);
    }
    if let Some(ref p) = mmproj_path {
        bytes += std::fs::metadata(p).map(|m| m.len()).unwrap_or(0);
    }
    let server_exe = dir
        .map(|d| d.join(if cfg!(windows) { "llama-server.exe" } else { "llama-server" }))
        .filter(|p| p.is_file())
        .or_else(|| {
            onejev_pack_dir()
                .map(|d| d.join(if cfg!(windows) { "llama-server.exe" } else { "llama-server" }))
                .filter(|p| p.is_file())
        })
        .or_else(|| resolve_executable("llama-server"));

    OneJevStatus {
        model_path,
        mmproj_path,
        server_exe,
        total_size_mb: bytes >> 20,
        is_unified_vision: true,
    }
}

pub fn discover_onejev() -> OneJevStatus {
    let unified = discover_dive_vision();
    if unified.model_path.is_some() {
        return unified;
    }
    let dir = onejev_pack_dir();
    let model_path = std::env::var("GLIDE_ONEJEV_MODEL")
        .ok()
        .map(PathBuf::from)
        .filter(|p| p.is_file())
        .or_else(|| {
            let d = dir.as_ref()?;
            [ONEJEV_MODEL_FILE, "OneJev-0.8B.Q5_K_M.gguf", "OneJev-0.8B.Q8_0.gguf"]
                .iter()
                .map(|n| d.join(n))
                .find(|p| p.is_file())
        });
    let mmproj_path = std::env::var("GLIDE_ONEJEV_MMPROJ")
        .ok()
        .map(PathBuf::from)
        .filter(|p| p.is_file())
        .or_else(|| {
            let d = dir.as_ref()?;
            [ONEJEV_MMPROJ_FILE, "OneJev-0.8B.mmproj-f16.gguf"]
                .iter()
                .map(|n| d.join(n))
                .find(|p| p.is_file())
        });
    let mut bytes = 0u64;
    if let Some(ref p) = model_path {
        bytes += std::fs::metadata(p).map(|m| m.len()).unwrap_or(0);
    }
    if let Some(ref p) = mmproj_path {
        bytes += std::fs::metadata(p).map(|m| m.len()).unwrap_or(0);
    }
    let server_exe = dir
        .map(|d| d.join(if cfg!(windows) { "llama-server.exe" } else { "llama-server" }))
        .filter(|p| p.is_file())
        .or_else(|| resolve_executable("llama-server"));

    OneJevStatus {
        model_path,
        mmproj_path,
        server_exe,
        total_size_mb: bytes >> 20,
        is_unified_vision: false,
    }
}

/// Calibrated visual post-action verification result from `OneJev-0.8B` (single image prefill!).
#[derive(Debug, Clone)]
pub struct VisualCheckResult {
    pub done_prob: f64,
    pub loading_prob: f64,
    pub blocker: String,
    pub blocker_confidence: f64,
    pub elapsed_ms: u64,
}

/// Compact real-time visual scene summary from `Dive-Vision-0.8B` (Mode D continuous Eyes).
#[derive(Debug, Clone)]
pub struct LiveVisualEyeSummary {
    pub summary: String,
    pub elapsed_ms: u64,
}

/// Resolves `--image-max-tokens` for local `llama-server` vision prefill.
/// Unified `Dive-Vision-0.8B` defaults to `768` (~2x sharper than v1's 384 cap so icons,
/// star counts, tabs, and small labels stay legible without cloud screenshots).
pub fn vision_max_tokens_for(is_unified_vision: bool) -> String {
    if let Ok(raw) = std::env::var("GLIDE_VISION_MAX_TOKENS") {
        if let Ok(v) = raw.trim().parse::<u32>() {
            return v.clamp(256, 2048).to_string();
        }
    }
    if is_unified_vision {
        "768".into()
    } else {
        "1024".into()
    }
}

#[derive(Debug, Clone)]
pub struct RenderedQuestion {
    pub id: String,
    pub kind: String,
    pub labels: Vec<String>,
    pub suffix: String,
}

struct RunningOneJevServer {
    child: Child,
    port: u16,
    model_path: PathBuf,
    has_vision: bool,
    media_marker: String,
}

struct ForegroundBusyGuard(Arc<AtomicUsize>);

impl Drop for ForegroundBusyGuard {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Release);
    }
}

/// Persistent warm loopback `llama-server` driver for `OmniJev/OneJev-0.8B`.
#[derive(Clone)]
pub struct OneJevClient {
    server: Arc<Mutex<Option<RunningOneJevServer>>>,
    http: reqwest::Client,
    foreground_busy: Arc<AtomicUsize>,
    background_busy: Arc<AtomicUsize>,
}

impl Default for OneJevClient {
    fn default() -> Self {
        Self::new()
    }
}

pub fn shared_onejev() -> &'static OneJevClient {
    static INSTANCE: OnceLock<OneJevClient> = OnceLock::new();
    INSTANCE.get_or_init(OneJevClient::new)
}

impl OneJevClient {
    pub fn new() -> Self {
        let http = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(2))
            .timeout(Duration::from_secs(12))
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());
        Self {
            server: Arc::new(Mutex::new(None)),
            http,
            foreground_busy: Arc::new(AtomicUsize::new(0)),
            background_busy: Arc::new(AtomicUsize::new(0)),
        }
    }

    /// True while a latency-critical foreground call (`infer_dom_ril`, `infer_vision_ril`,
    /// `infer_stream_ril`, or `decide`) is using the single-slot local `llama-server`.
    /// Background `[LIVE EYES]` polling checks this so it never starves foreground turns!
    pub fn is_foreground_busy(&self) -> bool {
        self.foreground_busy.load(Ordering::Acquire) > 0
    }

    /// True while a background `[LIVE EYES]` call is actively occupying the single-slot
    /// local `llama-server` — foreground `Local Reflex` checks this to bypass in 0 ms
    /// instead of queuing behind a 3s vision read and timing out!
    pub fn is_background_busy(&self) -> bool {
        self.background_busy.load(Ordering::Acquire) > 0
    }

    fn acquire_foreground(&self) -> ForegroundBusyGuard {
        self.foreground_busy.fetch_add(1, Ordering::AcqRel);
        ForegroundBusyGuard(Arc::clone(&self.foreground_busy))
    }

    fn acquire_background(&self) -> ForegroundBusyGuard {
        self.background_busy.fetch_add(1, Ordering::AcqRel);
        ForegroundBusyGuard(Arc::clone(&self.background_busy))
    }

    async fn ensure_running(&self) -> Result<(u16, bool, String)> {
        let status = discover_onejev();
        let model_path = status
            .model_path
            .ok_or_else(|| anyhow!("OneJev-0.8B GGUF not installed"))?;
        let exe = status
            .server_exe
            .ok_or_else(|| anyhow!("llama-server binary not found"))?;

        let mut guard = self.server.lock().await;
        if let Some(ref mut srv) = *guard {
            if srv.model_path == model_path && srv.child.try_wait().ok().flatten().is_none() {
                return Ok((srv.port, srv.has_vision, srv.media_marker.clone()));
            }
            let _ = srv.child.kill().await;
            *guard = None;
        }

        let port = pick_free_loopback_port()?;
        let threads = std::thread::available_parallelism()
            .map(|n| (n.get() / 2).clamp(2, 8))
            .unwrap_or(4);
        let ngl = std::env::var("GLIDE_LOCAL_NGL").unwrap_or_else(|_| "99".into());
        let max_img_tokens = vision_max_tokens_for(status.is_unified_vision);

        let mut args = vec![
            "-m".to_string(),
            model_path.to_string_lossy().into_owned(),
            "--host".into(),
            "127.0.0.1".into(),
            "--port".into(),
            port.to_string(),
            "--ctx-size".into(),
            "6144".into(),
            "--parallel".into(),
            "1".into(),
            "-fa".into(),
            "on".into(),
            "--threads".into(),
            threads.to_string(),
            "-ngl".into(),
            ngl,
            "--no-webui".into(),
        ];
        let has_vision = if let Some(ref mm) = status.mmproj_path {
            args.push("--mmproj".into());
            args.push(mm.to_string_lossy().into_owned());
            args.push("--image-min-tokens".into());
            args.push("64".into());
            args.push("--image-max-tokens".into());
            args.push(max_img_tokens.into());
            true
        } else {
            false
        };

        let mut cmd = Command::new(&exe);
        cmd.args(&args)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        #[cfg(windows)]
        cmd.creation_flags(0x08000000);

        let child = cmd
            .spawn()
            .with_context(|| format!("failed to spawn {} for OneJev-0.8B", exe.display()))?;
        *guard = Some(RunningOneJevServer {
            child,
            port,
            model_path,
            has_vision,
            media_marker: "<__media__>".into(),
        });
        drop(guard);

        let props_url = format!("http://127.0.0.1:{port}/props");
        let deadline = Instant::now() + Duration::from_secs(12);
        while Instant::now() < deadline {
            if let Ok(r) = self.http.get(&props_url).send().await {
                if r.status().is_success() {
                    let props: Value = r.json().await.unwrap_or(Value::Null);
                    let marker = props
                        .get("media_marker")
                        .and_then(|v| v.as_str())
                        .unwrap_or("<__media__>")
                        .to_string();
                    if let Some(ref mut srv) = *self.server.lock().await {
                        srv.media_marker = marker.clone();
                    }
                    return Ok((port, has_vision, marker));
                }
            }
            tokio::time::sleep(Duration::from_millis(75)).await;
        }
        Err(anyhow!("local OneJev-0.8B llama-server did not become healthy in 12s"))
    }

    /// Evaluates a TypeSafe `/v1/systemone`-compatible `{state, questions}` payload locally
    /// using OneJev-0.8B's exact `qev-labels-v2` prompt + cached prefix + single-token logprobs.
    /// Returns the exact same `{"answers": {...}}` JSON structure expected by `jev.rs`.
    pub async fn decide(&self, request: &Value, png_base64: Option<&str>) -> Result<Value> {
        let _fg = self.acquire_foreground();
        let (port, has_vision, media_marker) = self.ensure_running().await?;
        if png_base64.is_some() && !has_vision {
            return Err(anyhow!("OneJev-0.8B vision projector (mmproj) not installed"));
        }

        let state_text = render_state(&request["state"], png_base64.is_some(), &media_marker);
        let questions_obj = request["questions"]
            .as_object()
            .ok_or_else(|| anyhow!("missing questions object"))?;
        let mut rendered = Vec::with_capacity(questions_obj.len());
        for (qid, qval) in questions_obj {
            rendered.push(render_question(qid, qval)?);
        }

        let prefix = build_prefix(&state_text);
        let url = format!("http://127.0.0.1:{port}/completion");

        // 1. Prefill shared `<state>` (and image if present) once into slot 0 KV cache!
        let prefill_prompt = make_prompt_field(&prefix, png_base64);
        let _ = self
            .http
            .post(&url)
            .json(&json!({
                "prompt": prefill_prompt,
                "n_predict": 0,
                "cache_prompt": true,
                "id_slot": 0
            }))
            .send()
            .await;

        // 2. Score each question branch reusing the cached state prefix (1 token, n_probs=64).
        let mut answers = serde_json::Map::new();
        for q in &rendered {
            let full_prompt_str = format!(
                "{prefix}{}<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n",
                q.suffix
            );
            let prompt_field = make_prompt_field(&full_prompt_str, png_base64);
            let resp = self
                .http
                .post(&url)
                .json(&json!({
                    "prompt": prompt_field,
                    "n_predict": 1,
                    "temperature": 0.0,
                    "cache_prompt": true,
                    "id_slot": 0,
                    "n_probs": 64
                }))
                .send()
                .await
                .context("OneJev /completion failed")?;
            if !resp.status().is_success() {
                let status = resp.status();
                let err_body = resp.text().await.unwrap_or_default();
                return Err(anyhow!("OneJev HTTP {status}: {err_body}"));
            }
            let payload: Value = resp.json().await?;
            let probs = extract_slot_probs(&payload, q.labels.len())
                .ok_or_else(|| anyhow!("OneJev missing completion_probabilities for {}", q.id))?;
            answers.insert(q.id.clone(), assemble_answer(&q.kind, &q.labels, &probs));
        }

        Ok(json!({ "answers": answers }))
    }

    /// Runs a 3-question visual post-action check on ONE screenshot in a single cached image pass:
    /// - `done`: did the user's requested action visibly succeed?
    /// - `loading`: is the app/page still loading or animating?
    /// - `blocker`: none | popup_modal | captcha | login_wall | error_dialog
    pub async fn verify_visual_outcome(
        &self,
        goal: &str,
        action_summary: &str,
        png_base64: &str,
    ) -> Result<VisualCheckResult> {
        let started = Instant::now();
        let req = json!({
            "state": {
                "goal": goal,
                "last_action": action_summary,
                "screen": "<image:1>"
            },
            "questions": {
                "done": {
                    "type": "noul",
                    "instructions": "Has the user's goal already visibly succeeded on this screen?"
                },
                "loading": {
                    "type": "noul",
                    "instructions": "Is the target page or app still visibly loading, buffering, or transitioning?"
                },
                "blocker": {
                    "type": "choice",
                    "instructions": "Is an unexpected obstacle blocking progress on this screen?",
                    "criteria": {
                        "none": "No unexpected obstacle; normal target UI is visible.",
                        "popup_modal": "A cookie banner, modal popup, permission dialog, or overlay blocks the target.",
                        "captcha": "A CAPTCHA, bot check, or human verification challenge is visible.",
                        "login_wall": "A sign-in, password, or 2FA wall blocks access.",
                        "error_dialog": "An error alert, crash dialog, or failure message is shown."
                    }
                }
            }
        });

        let out = self.decide(&req, Some(png_base64)).await?;
        let answers = &out["answers"];
        let done_prob = answers["done"]["noul"].as_f64().unwrap_or(0.0);
        let loading_prob = answers["loading"]["noul"].as_f64().unwrap_or(0.0);
        let blocker = answers["blocker"]["choice"]
            .as_str()
            .unwrap_or("none")
            .to_string();
        let blocker_confidence = answers["blocker"]["confidence"].as_f64().unwrap_or(0.0);
        Ok(VisualCheckResult {
            done_prob,
            loading_prob,
            blocker,
            blocker_confidence,
            elapsed_ms: started.elapsed().as_millis() as u64,
        })
    }

    /// Mode A (`Dive-Vision-0.8B`): zero-image UIA DOM -> RIL v2 desktop reflex on the shared server.
    pub async fn infer_dom_ril(
        &self,
        speech: &str,
        is_final: bool,
        hist: &[String],
        compact_dom: &str,
    ) -> Result<crate::local_reflex::LocalReflexReply> {
        let _fg = self.acquire_foreground();
        let (port, _, _) = self.ensure_running().await?;
        let started = Instant::now();
        let wc = speech.split_whitespace().count();
        let mode = if is_final {
            "final".to_string()
        } else {
            format!("partial,w={wc}")
        };
        let mut user = format!("SPEECH[{mode}]: \"{speech}\"\n");
        if !hist.is_empty() {
            let tail: Vec<&str> = hist.iter().rev().take(3).rev().map(String::as_str).collect();
            user.push_str(&format!("HIST: [{}]\n", tail.join("; ")));
        }
        user.push_str(compact_dom);
        let prompt = format!(
            "<|im_start|>system\n{}<|im_end|>\n\
             <|im_start|>user\n{user}<|im_end|>\n\
             <|im_start|>assistant\n<think>\n\n</think>\n«",
            crate::ril::DIVE_VISION_DOM_SYSTEM
        );
        let body = json!({
            "prompt": prompt,
            "n_predict": 48,
            "temperature": 0.0,
            "top_k": 1,
            "cache_prompt": true,
            "id_slot": 0,
            "grammar": crate::ril::REFLEX_RIL_GBNF.trim(),
            "stop": ["»", "<|im_end|>"]
        });
        self.post_ril_completion(port, body, started, None).await
    }

    /// Mode B (`Dive-Vision-0.8B`): single-frame visual pixel grounding (`click!x,y` / `annotate!x,y`)
    /// with automatic `0..1000` -> desktop pixel coordinate rescaling inside `target_rect`.
    pub async fn infer_vision_ril(
        &self,
        speech: &str,
        is_final: bool,
        img_base64: &str,
        target_rect: (i32, i32, i32, i32),
    ) -> Result<crate::local_reflex::LocalReflexReply> {
        let _fg = self.acquire_foreground();
        let (port, has_vision, media_marker) = self.ensure_running().await?;
        if !has_vision {
            return Err(anyhow!("Dive-Vision-0.8B mmproj not installed"));
        }
        let started = Instant::now();
        let wc = speech.split_whitespace().count();
        let mode = if is_final {
            "final".to_string()
        } else {
            format!("partial,w={wc}")
        };
        let prompt_str = format!(
            "<|im_start|>system\n{}<|im_end|>\n\
             <|im_start|>user\n{media_marker}\nSPEECH[{mode}]: \"{speech}\"<|im_end|>\n\
             <|im_start|>assistant\n<think>\n\n</think>\n«",
            crate::ril::DIVE_VISION_PIXEL_SYSTEM
        );
        let body = json!({
            "prompt": {
                "prompt_string": prompt_str,
                "multimodal_data": [img_base64]
            },
            "n_predict": 32,
            "temperature": 0.0,
            "top_k": 1,
            "cache_prompt": true,
            "id_slot": 0,
            "grammar": crate::ril::REFLEX_RIL_GBNF.trim(),
            "stop": ["»", "<|im_end|>"]
        });
        let result = self.post_ril_completion(port, body, started, Some(target_rect)).await;
        glide_core::trace::voice_stage(glide_core::trace::VoiceStage::Vision(started.elapsed()));
        result
    }

    /// Mode C (`Dive-Vision-0.8B`): 2-frame DXGI live motion/game stream control (`Frame 1 -> Frame 2`).
    pub async fn infer_stream_ril(
        &self,
        goal: &str,
        prev_img_base64: &str,
        curr_img_base64: &str,
        target_rect: (i32, i32, i32, i32),
    ) -> Result<crate::local_reflex::LocalReflexReply> {
        let _fg = self.acquire_foreground();
        let (port, has_vision, media_marker) = self.ensure_running().await?;
        if !has_vision {
            return Err(anyhow!("Dive-Vision-0.8B mmproj not installed"));
        }
        let started = Instant::now();
        let prompt_str = format!(
            "<|im_start|>system\n{}<|im_end|>\n\
             <|im_start|>user\n{media_marker}\n{media_marker}\nGOAL: \"{goal}\"<|im_end|>\n\
             <|im_start|>assistant\n<think>\n\n</think>\n«",
            crate::ril::DIVE_VISION_STREAM_SYSTEM
        );
        let body = json!({
            "prompt": {
                "prompt_string": prompt_str,
                "multimodal_data": [prev_img_base64, curr_img_base64]
            },
            "n_predict": 32,
            "temperature": 0.0,
            "top_k": 1,
            "cache_prompt": true,
            "id_slot": 0,
            "grammar": crate::ril::REFLEX_RIL_GBNF.trim(),
            "stop": ["»", "<|im_end|>"]
        });
        let result = self.post_ril_completion(port, body, started, Some(target_rect)).await;
        glide_core::trace::voice_stage(glide_core::trace::VoiceStage::Vision(started.elapsed()));
        result
    }

    /// Mode D (`Dive-Vision-0.8B` Continuous Eyes): produces one ultra-compact factual scene
    /// summary (`<=48` tokens, zero-think) from a live `480p` frame so ANY main model immediately
    /// sees popups, loading spinners, visual icons/badges, and layout state in `0 ms` without
    /// wasting a cloud screenshot turn!
    pub async fn describe_screen_live(
        &self,
        win_title: &str,
        goal_hint: &str,
        img_base64: &str,
    ) -> Result<LiveVisualEyeSummary> {
        if self.is_foreground_busy() {
            return Err(anyhow!("background live eyes yielded to active foreground reflex"));
        }
        let _bg = self.acquire_background();
        let (port, has_vision, media_marker) = self.ensure_running().await?;
        if !has_vision {
            return Err(anyhow!("Dive-Vision-0.8B mmproj not installed"));
        }
        let started = Instant::now();
        let prompt_str = build_live_eyes_prompt(win_title, goal_hint, &media_marker);
        let body = json!({
            "prompt": {
                "prompt_string": prompt_str,
                "multimodal_data": [img_base64]
            },
            "n_predict": 64,
            "temperature": 0.0,
            "top_k": 1,
            "cache_prompt": true,
            "id_slot": 0,
            "stop": ["<|im_end|>", "\n\n"]
        });
        let resp = self
            .http
            .post(format!("http://127.0.0.1:{port}/completion"))
            .json(&body)
            .send()
            .await
            .context("Dive-Vision live eyes /completion failed")?;
        if !resp.status().is_success() {
            let status = resp.status();
            let err_body = resp.text().await.unwrap_or_default();
            return Err(anyhow!("Dive-Vision live eyes HTTP {status}: {err_body}"));
        }
        let val: Value = resp.json().await?;
        let raw = val
            .get("content")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim();
        let clean = sanitize_live_eye_summary(raw);
        if clean.is_empty() {
            return Err(anyhow!("Dive-Vision live eyes returned empty summary"));
        }
        Ok(LiveVisualEyeSummary {
            summary: clean,
            elapsed_ms: started.elapsed().as_millis() as u64,
        })
    }

    /// Mode B Foveated Visual Hands helper: grounds a semantic visual target description to
    /// exact `(x, y)` coordinates strictly inside `target_rect`. Used both on coarse `480p`
    /// window frames and on Stage-2 1:1 native `448x448` zoom crops for sub-5px precision!
    pub async fn locate_visual_point(
        &self,
        target_desc: &str,
        img_base64: &str,
        target_rect: (i32, i32, i32, i32),
    ) -> Result<Option<((i32, i32), u64)>> {
        let query = format!("click {}", target_desc.trim());
        let reply = self
            .infer_vision_ril(&query, true, img_base64, target_rect)
            .await?;
        Ok(extract_located_point(&reply.decision, target_rect)
            .map(|pt| (pt, reply.elapsed_ms)))
    }

    /// Pre-warms the shared server and pins the DOM system prompt into KV cache slot 0
    /// so the very first voice/reflex turn avoids cold-load and system-prompt prefill latency.
    pub async fn warm_up(&self) -> Result<()> {
        let (port, _, _) = self.ensure_running().await?;
        let sys_prefix = format!(
            "<|im_start|>system\n{}<|im_end|>\n",
            crate::ril::DIVE_VISION_DOM_SYSTEM
        );
        let _ = self
            .http
            .post(format!("http://127.0.0.1:{port}/completion"))
            .json(&json!({
                "prompt": sys_prefix,
                "n_predict": 0,
                "cache_prompt": true,
                "id_slot": 0
            }))
            .send()
            .await;
        Ok(())
    }

    async fn post_ril_completion(
        &self,
        port: u16,
        body: Value,
        started: Instant,
        scale_rect: Option<(i32, i32, i32, i32)>,
    ) -> Result<crate::local_reflex::LocalReflexReply> {
        let resp = self
            .http
            .post(format!("http://127.0.0.1:{port}/completion"))
            .json(&body)
            .send()
            .await
            .context("Dive-Vision /completion failed")?;
        if !resp.status().is_success() {
            let status = resp.status();
            let err_body = resp.text().await.unwrap_or_default();
            return Err(anyhow!("Dive-Vision HTTP {status}: {err_body}"));
        }
        let val: Value = resp.json().await?;
        let content = val
            .get("content")
            .and_then(|v| v.as_str())
            .unwrap_or("")
            .trim();
        let raw_ril = if content.ends_with('»') {
            format!("«{content}")
        } else {
            format!("«{content}»")
        };
        let mut decision =
            crate::ril::parse_reflex_ril(&raw_ril).map_err(|e| anyhow!("invalid Dive-Vision RIL: {e}"))?;
        if let Some(rect) = scale_rect {
            crate::ril::scale_normalized_vision_decision(&mut decision, rect);
        }
        Ok(crate::local_reflex::LocalReflexReply {
            decision,
            raw_ril,
            elapsed_ms: started.elapsed().as_millis() as u64,
        })
    }

    pub async fn shutdown(&self) {
        if let Some(mut srv) = self.server.lock().await.take() {
            let _ = srv.child.kill().await;
        }
    }
}

fn pick_free_loopback_port() -> Result<u16> {
    let listener = TcpListener::bind("127.0.0.1:0")?;
    Ok(listener.local_addr()?.port())
}

const LIVE_EYES_SYSTEM_PROMPT: &str = "You are GLIDE's fast local visual observer. \
Describe the live desktop screen in ONE concise factual line (<=35 words, no markdown, no reasoning): \
VIEW: <active page/app/view> | VISIBLE: <key visual controls, overlays, modals, canvases, or badges> | STATE: <ready|loading|popup|blocked>.";

pub(crate) fn build_live_eyes_prompt(win_title: &str, goal_hint: &str, media_marker: &str) -> String {
    let short_win: String = win_title.trim().chars().take(64).collect();
    let short_goal: String = goal_hint.trim().chars().take(80).collect();
    format!(
        "<|im_start|>system\n{LIVE_EYES_SYSTEM_PROMPT}<|im_end|>\n\
         <|im_start|>user\n{media_marker}\nWIN: \"{short_win}\"\nGOAL: \"{short_goal}\"<|im_end|>\n\
         <|im_start|>assistant\n<think>\n\n</think>\n"
    )
}

fn sanitize_live_eye_summary(raw: &str) -> String {
    let collapsed = raw
        .replace('\r', " ")
        .replace('\n', " ")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ");
    let trimmed = collapsed.trim();
    if trimmed.is_empty() || trimmed.starts_with('«') {
        return String::new();
    }
    trimmed.chars().take(240).collect()
}

pub(crate) fn extract_located_point(
    decision: &crate::ril::ReflexDecision,
    rect: (i32, i32, i32, i32),
) -> Option<(i32, i32)> {
    let (l, t, r, b) = rect;
    let extract_xy = |args: &Value| -> Option<(i32, i32)> {
        let x = args.get("x").and_then(Value::as_i64)? as i32;
        let y = args.get("y").and_then(Value::as_i64)? as i32;
        (x >= l && x <= r && y >= t && y <= b).then_some((x, y))
    };
    match decision {
        crate::ril::ReflexDecision::Actions { steps, .. } => steps.iter().find_map(|s| {
            if matches!(s.step.tool.as_str(), "click" | "annotate_screen") {
                extract_xy(&s.step.args)
            } else {
                None
            }
        }),
        crate::ril::ReflexDecision::Confirm(sa) => extract_xy(&sa.step.args),
        _ => None,
    }
}

fn make_prompt_field(prompt_str: &str, png_base64: Option<&str>) -> Value {
    match png_base64 {
        Some(b64) => json!({
            "prompt_string": prompt_str,
            "multimodal_data": [b64]
        }),
        None => Value::String(prompt_str.to_string()),
    }
}

pub fn render_state(state: &Value, has_image: bool, media_marker: &str) -> String {
    let mut s = match state {
        Value::Null => String::new(),
        Value::String(txt) => txt.clone(),
        other => serde_json::to_string_pretty(other).unwrap_or_default(),
    };
    if has_image {
        // llama-server replaces its per-process `media_marker` nonce with Qwen3.5 vision tokens via mmproj
        if s.contains("<image:1>") {
            s = s.replace("<image:1>", media_marker);
        } else {
            s = format!("{media_marker}\n{s}");
        }
    }
    s
}

pub fn build_prefix(state_text: &str) -> String {
    format!(
        "<|im_start|>system\n{SYSTEM_PROMPT}<|im_end|>\n\
         <|im_start|>user\n<state>\n{state_text}\n</state>\n\n"
    )
}

pub fn render_question(qid: &str, q: &Value) -> Result<RenderedQuestion> {
    let kind = q["type"].as_str().unwrap_or("choice").to_string();
    let mut labels = Vec::new();
    let mut lines = Vec::new();
    let (header, instructions) = match kind.as_str() {
        "noul" => {
            let instr = q["instructions"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .unwrap_or("Is the statement true, or is the answer to the question yes?");
            let t = q["criteria"]["true"]
                .as_str()
                .unwrap_or("the statement is true / the answer is yes");
            let f = q["criteria"]["false"]
                .as_str()
                .unwrap_or("the statement is false / the answer is no");
            labels.push("yes".to_string());
            labels.push("no".to_string());
            lines.push(format!("A. yes: {t}"));
            lines.push(format!("B. no: {f}"));
            ("Question:", instr)
        }
        "score" => {
            let instr = q["instructions"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .unwrap_or("Which level describes the state?");
            let arr = q["criteria"]
                .as_array()
                .ok_or_else(|| anyhow!("score question {qid} requires criteria array"))?;
            for (i, item) in arr.iter().take(LETTERS.len()).enumerate() {
                labels.push(i.to_string());
                let desc = item.as_str().map(str::to_string).unwrap_or_else(|| item.to_string());
                lines.push(format!("{}. level {i}: {desc}", LETTERS[i]));
            }
            ("Rate the state:", instr)
        }
        _ => {
            let instr = q["instructions"]
                .as_str()
                .filter(|s| !s.trim().is_empty())
                .unwrap_or("Which option applies to the state?");
            let obj = q["criteria"]
                .as_object()
                .ok_or_else(|| anyhow!("choice question {qid} requires criteria object"))?;
            for (i, (k, v)) in obj.iter().take(LETTERS.len()).enumerate() {
                labels.push(k.clone());
                let desc = v.as_str().map(str::trim).unwrap_or("");
                if desc.is_empty() {
                    lines.push(format!("{}. {k}", LETTERS[i]));
                } else {
                    lines.push(format!("{}. {k}: {desc}", LETTERS[i]));
                }
            }
            ("Question:", instr)
        }
    };

    if labels.is_empty() {
        return Err(anyhow!("question {qid} has no options"));
    }
    let letters_list = LETTERS[..labels.len()].join(", ");
    let suffix = format!(
        "{header} {instructions}\n\nOptions:\n{}\n\nAnswer with one letter: {letters_list}.",
        lines.join("\n")
    );
    Ok(RenderedQuestion {
        id: qid.to_string(),
        kind,
        labels,
        suffix,
    })
}

/// Extracts normalized probabilities over slot letters `A, B, ...` from llama-server's
/// `completion_probabilities[0].top_logprobs` (matching TypeSafe / OneJev readout).
pub fn extract_slot_probs(payload: &Value, n_slots: usize) -> Option<Vec<f64>> {
    let first = payload.get("completion_probabilities")?.as_array()?.first()?;
    let top = first.get("top_logprobs")?.as_array()?;
    let mut best_lp: HashMap<&str, f64> = HashMap::new();
    for entry in top {
        let tok = entry.get("token").and_then(|v| v.as_str())?.trim();
        let lp = entry.get("logprob").and_then(|v| v.as_f64())?;
        for &letter in &LETTERS[..n_slots.min(LETTERS.len())] {
            if tok == letter {
                best_lp
                    .entry(letter)
                    .and_modify(|cur| {
                        if lp > *cur {
                            *cur = lp;
                        }
                    })
                    .or_insert(lp);
            }
        }
    }
    if best_lp.is_empty() {
        return None;
    }
    let min_seen = best_lp
        .values()
        .copied()
        .fold(f64::INFINITY, f64::min)
        .min(-20.0);
    let logprobs: Vec<f64> = LETTERS[..n_slots.min(LETTERS.len())]
        .iter()
        .map(|l| *best_lp.get(l).unwrap_or(&(min_seen - 12.0)))
        .collect();
    let max_lp = logprobs.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    let exps: Vec<f64> = logprobs.iter().map(|lp| (lp - max_lp).exp()).collect();
    let sum: f64 = exps.iter().sum();
    if sum <= 0.0 {
        return None;
    }
    Some(exps.into_iter().map(|e| e / sum).collect())
}

pub fn choice_confidence(probs: &[f64]) -> f64 {
    if probs.len() <= 1 {
        return 1.0;
    }
    let uniform = 1.0 / probs.len() as f64;
    let peak = probs.iter().copied().fold(0.0_f64, f64::max);
    ((peak - uniform) / (1.0 - uniform)).clamp(0.0, 1.0)
}

pub fn assemble_answer(kind: &str, labels: &[String], probs: &[f64]) -> Value {
    match kind {
        "noul" => {
            let p_yes = probs.first().copied().unwrap_or(0.0).clamp(0.0, 1.0);
            json!({
                "type": "noul",
                "noul": (p_yes * 1e6).round() / 1e6
            })
        }
        "score" => {
            let expected: f64 = probs
                .iter()
                .enumerate()
                .map(|(i, p)| i as f64 * p)
                .sum();
            let mut prob_map = serde_json::Map::new();
            for (l, p) in labels.iter().zip(probs) {
                prob_map.insert(l.clone(), json!((p * 1e6).round() / 1e6));
            }
            json!({
                "type": "score",
                "score": (expected * 1e6).round() / 1e6,
                "probabilities": prob_map,
                "confidence": (choice_confidence(probs) * 1e6).round() / 1e6
            })
        }
        _ => {
            let (best_idx, _) = probs
                .iter()
                .enumerate()
                .max_by(|a, b| a.1.total_cmp(b.1))
                .unwrap_or((0, &0.0));
            let choice = labels.get(best_idx).cloned().unwrap_or_default();
            let mut prob_map = serde_json::Map::new();
            for (l, p) in labels.iter().zip(probs) {
                prob_map.insert(l.clone(), json!((p * 1e6).round() / 1e6));
            }
            json!({
                "type": "choice",
                "choice": choice,
                "probabilities": prob_map,
                "confidence": (choice_confidence(probs) * 1e6).round() / 1e6
            })
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn renders_qev_v2_prompt_and_replaces_image_tag_for_llama_server() {
        let st = render_state(&json!({"goal": "click save", "screen": "<image:1>"}), true, "<__media_test__>");
        assert!(st.contains("<__media_test__>"));
        assert!(!st.contains("<image:1>"));

        let q = render_question(
            "done",
            &json!({"type": "noul", "instructions": "Did it succeed?"}),
        )
        .unwrap();
        assert_eq!(q.labels, vec!["yes", "no"]);
        assert!(q.suffix.contains("A. yes:"));
        assert!(q.suffix.contains("Answer with one letter: A, B."));
    }

    #[test]
    fn extracts_normalized_slot_probabilities_and_confidence() {
        let payload = json!({
            "completion_probabilities": [{
                "top_logprobs": [
                    {"token": "A", "logprob": -0.02},
                    {"token": "B", "logprob": -4.00},
                    {"token": "C", "logprob": -8.00}
                ]
            }]
        });
        let probs = extract_slot_probs(&payload, 2).expect("slot probs");
        assert_eq!(probs.len(), 2);
        assert!(probs[0] > 0.98);
        assert!((probs[0] + probs[1] - 1.0).abs() < 1e-6);

        let ans = assemble_answer("choice", &["aside".into(), "other".into()], &probs);
        assert_eq!(ans["choice"], "aside");
        assert!(ans["confidence"].as_f64().unwrap() > 0.95);
    }

    #[test]
    fn dive_vision_uses_high_res_token_budget_and_extracts_bounded_visual_points() {
        assert_eq!(vision_max_tokens_for(true), "768");
        assert_eq!(vision_max_tokens_for(false), "1024");
        let p = build_live_eyes_prompt("GitHub - GLIDE", "highlight stars", "<__media__>");
        assert!(p.contains("<__media__>") && p.ends_with("<think>\n\n</think>\n"));
        let mut d = crate::ril::parse_reflex_ril("«click!500,250»").unwrap();
        crate::ril::scale_normalized_vision_decision(&mut d, (100, 200, 1100, 1200));
        assert_eq!(extract_located_point(&d, (100, 200, 1100, 1200)), Some((600, 450)));
        assert_eq!(extract_located_point(&d, (0, 0, 100, 100)), None);
    }
}
