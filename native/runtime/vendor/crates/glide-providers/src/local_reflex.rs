//! Dive 5 Phase D5.2b — Local Sub-1B CPU Reflex Engine (`Dive-Reflex-0.6B`).
//!
//! Bridges the desktop screen (compact UIA/AT-SPI DOM + live streaming voice partials) to either:
//! - Instant offline CPU execution (`80–180 ms`, `$0`, 0 cloud calls) via strict RIL v2, OR
//! - Clean escalation to ANY configured Cloud LLM (`«escalate!vision|plan»` / `«find!"..."»`).
//!
//! Runs a persistent warm `llama-server` on loopback (`127.0.0.1`) with:
//! - Pure CPU execution (`-ngl 0`, low RAM ~450 MB for `Q4_K_M`)
//! - Pinned system-prompt KV cache (`cache_prompt: true` -> `0 ms` system prefill)
//! - Forced `«` assistant prefill + GBNF grammar constraint (`0.0%` syntax error, 0 thinking tokens!)

use crate::discovery::resolve_executable;
use crate::ril::{parse_reflex_ril, ReflexDecision, REFLEX_RIL_GBNF, REFLEX_SYSTEM_PROMPT};
use anyhow::{anyhow, Context, Result};
use serde_json::json;
use std::net::TcpListener;
use std::path::PathBuf;
use std::process::Stdio;
use std::sync::Arc;
use std::time::{Duration, Instant};
use tokio::process::{Child, Command};
use tokio::sync::Mutex;

const MODEL_CANDIDATES: &[&str] = &[
    "dive-reflex-0.6b-Q4_K_M.gguf",
    "dive-reflex-0.6b-Q5_K_M.gguf",
    "dive-reflex-0.6b-Q8_0.gguf",
];

#[derive(Debug, Clone)]
pub struct LocalReflexStatus {
    pub model_path: Option<PathBuf>,
    pub server_exe: Option<PathBuf>,
    pub model_size_mb: u64,
}

impl LocalReflexStatus {
    pub fn is_ready(&self) -> bool {
        self.model_path.is_some() && self.server_exe.is_some()
    }

    pub fn summary(&self) -> String {
        match (&self.model_path, &self.server_exe) {
            (Some(m), Some(_)) => {
                let name = m.file_name().and_then(|n| n.to_str()).unwrap_or("dive-reflex");
                format!("Ready · {} ({} MB)", name, self.model_size_mb)
            }
            (None, Some(_)) => "Model not installed (place dive-reflex-0.6b-Q4_K_M.gguf in reflex-pack/)".into(),
            (Some(_), None) => "llama-server not found (install ggml.llamacpp)".into(),
            (None, None) => "Not installed (optional ~390 MB CPU pack)".into(),
        }
    }
}

/// Returns `%LOCALAPPDATA%\GLIDE\reflex-pack` (or platform equivalent).
pub fn reflex_pack_dir() -> Option<PathBuf> {
    Some(glide_core::paths::local_data_root()?.join("GLIDE").join("reflex-pack"))
}

pub fn discover_local_reflex() -> LocalReflexStatus {
    // Prefer the unified 4-mode `Dive-Vision-0.8B` model when installed (single warm server!).
    let unified = crate::onejev::discover_dive_vision();
    if unified.model_path.is_some() {
        return LocalReflexStatus {
            model_path: unified.model_path,
            server_exe: unified.server_exe,
            model_size_mb: unified.total_size_mb,
        };
    }
    let mut model_path = None;
    let mut model_size_mb = 0;

    if let Ok(env_p) = std::env::var("GLIDE_REFLEX_MODEL") {
        let p = PathBuf::from(env_p.trim());
        if p.is_file() {
            model_size_mb = std::fs::metadata(&p).map(|m| m.len() / (1024 * 1024)).unwrap_or(0);
            model_path = Some(p);
        }
    }
    if model_path.is_none() {
        if let Some(dir) = reflex_pack_dir() {
            for name in MODEL_CANDIDATES {
                let cand = dir.join(name);
                if cand.is_file() {
                    model_size_mb = std::fs::metadata(&cand).map(|m| m.len() / (1024 * 1024)).unwrap_or(0);
                    model_path = Some(cand);
                    break;
                }
            }
        }
    }

    let server_exe = reflex_pack_dir()
        .map(|d| d.join(if cfg!(windows) { "llama-server.exe" } else { "llama-server" }))
        .filter(|p| p.is_file())
        .or_else(|| resolve_executable("llama-server"));

    LocalReflexStatus {
        model_path,
        server_exe,
        model_size_mb,
    }
}

struct RunningReflexServer {
    child: Child,
    port: u16,
    model_path: PathBuf,
}

#[derive(Debug, Clone)]
pub struct LocalReflexReply {
    pub decision: ReflexDecision,
    pub raw_ril: String,
    pub elapsed_ms: u64,
}

/// Persistent warm loopback `llama-server` driver for `Dive-Reflex-0.6B`.
#[derive(Clone)]
pub struct LocalReflexClient {
    server: Arc<Mutex<Option<RunningReflexServer>>>,
    http: reqwest::Client,
}

impl Default for LocalReflexClient {
    fn default() -> Self {
        Self::new()
    }
}

impl LocalReflexClient {
    pub fn new() -> Self {
        let http = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(2))
            .timeout(Duration::from_secs(6))
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());
        Self {
            server: Arc::new(Mutex::new(None)),
            http,
        }
    }

    /// Formats the exact zero-think prefill-locked Qwen3 prompt trained for `Dive-Reflex-0.6B`.
    pub fn build_prompt(speech: &str, is_final: bool, hist: &[String], compact_dom: &str) -> String {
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
        format!(
            "<|im_start|>system\n{REFLEX_SYSTEM_PROMPT}<|im_end|>\n\
             <|im_start|>user\n{user}<|im_end|>\n\
             <|im_start|>assistant\n«"
        )
    }

    async fn ensure_running(&self) -> Result<u16> {
        let status = discover_local_reflex();
        let model_path = status
            .model_path
            .ok_or_else(|| anyhow!("Dive-Reflex-0.6B GGUF not installed"))?;
        let exe = status
            .server_exe
            .ok_or_else(|| anyhow!("llama-server binary not found"))?;

        let mut guard = self.server.lock().await;
        if let Some(ref mut srv) = *guard {
            if srv.model_path == model_path && srv.child.try_wait().ok().flatten().is_none() {
                return Ok(srv.port);
            }
            let _ = srv.child.kill().await;
            *guard = None;
        }

        let port = pick_free_loopback_port()?;
        let threads = std::thread::available_parallelism()
            .map(|n| (n.get() / 2).clamp(2, 8))
            .unwrap_or(4);
        let ngl = std::env::var("GLIDE_LOCAL_NGL").unwrap_or_else(|_| "0".into());

        let mut cmd = Command::new(&exe);
        cmd.args([
            "-m",
            &model_path.to_string_lossy(),
            "--host",
            "127.0.0.1",
            "--port",
            &port.to_string(),
            "--ctx-size",
            "2048",
            "--parallel",
            "1",
            "-fa",
            "on",
            "--threads",
            &threads.to_string(),
            "-ngl",
            &ngl,
            "--no-webui",
        ])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .kill_on_drop(true);
        #[cfg(windows)]
        cmd.creation_flags(0x08000000);

        let child = cmd
            .spawn()
            .with_context(|| format!("failed to spawn {}", exe.display()))?;
        *guard = Some(RunningReflexServer {
            child,
            port,
            model_path,
        });
        drop(guard);

        // Wait up to 8s for /health -> 200 OK
        let health_url = format!("http://127.0.0.1:{port}/health");
        let deadline = Instant::now() + Duration::from_secs(8);
        while Instant::now() < deadline {
            if let Ok(r) = self.http.get(&health_url).send().await {
                if r.status().is_success() {
                    return Ok(port);
                }
            }
            tokio::time::sleep(Duration::from_millis(60)).await;
        }
        Err(anyhow!("local llama-server did not become healthy in 8s"))
    }

    pub async fn infer(
        &self,
        speech: &str,
        is_final: bool,
        hist: &[String],
        compact_dom: &str,
    ) -> Result<LocalReflexReply> {
        if crate::onejev::discover_dive_vision().is_ready() {
            return crate::onejev::shared_onejev()
                .infer_dom_ril(speech, is_final, hist, compact_dom)
                .await;
        }
        let port = self.ensure_running().await?;
        let started = Instant::now();
        let prompt = Self::build_prompt(speech, is_final, hist, compact_dom);

        let body = json!({
            "prompt": prompt,
            "n_predict": 64,
            "temperature": 0.0,
            "top_k": 1,
            "cache_prompt": true,
            "grammar": REFLEX_RIL_GBNF.trim(),
            "stop": ["»", "<|im_end|>"]
        });

        let resp = self
            .http
            .post(format!("http://127.0.0.1:{port}/completion"))
            .json(&body)
            .send()
            .await
            .context("local reflex /completion request failed")?;
        if !resp.status().is_success() {
            return Err(anyhow!("local reflex HTTP {}", resp.status()));
        }
        let val: serde_json::Value = resp.json().await?;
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
        let decision = parse_reflex_ril(&raw_ril).map_err(|e| anyhow!("invalid reflex RIL: {e}"))?;
        Ok(LocalReflexReply {
            decision,
            raw_ril,
            elapsed_ms: started.elapsed().as_millis() as u64,
        })
    }

    /// Pre-warms the local `llama-server` and pins the system prompt KV cache in the background
    /// so the first real turn doesn't pay a 1.5s model-load cold start.
    pub async fn warm_up(&self) -> Result<()> {
        if crate::onejev::discover_dive_vision().is_ready() {
            return crate::onejev::shared_onejev().warm_up().await;
        }
        let port = self.ensure_running().await?;
        let sys_prefix = format!("<|im_start|>system\n{REFLEX_SYSTEM_PROMPT}<|im_end|>\n");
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn builds_prefill_locked_zero_think_prompt() {
        let p = LocalReflexClient::build_prompt(
            "open youtube and",
            false,
            &[],
            "WIN: \"Edge\" (msedge.exe) [0,0..1920,1080]\n",
        );
        assert!(p.contains("SPEECH[partial,w=3]: \"open youtube and\""));
        assert!(p.ends_with("<|im_start|>assistant\n«"));
        assert!(!p.contains("<think>"));
    }
}
