//! AppConfig — Persistent configuration management (Cross-Platform).
//!
//! Reads from / writes to `gestureflow.json` in the platform's standard
//! per-user configuration directory.

use anyhow::Result;
use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use tracing::{info, warn};

pub const DEFAULT_DAEMON_PORT: u16 = 8787;
pub const DEFAULT_ENGINE_PORT: u16 = 7878;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SmootherConfig {
    pub min_cutoff: f32,
    pub beta: f32,
}

impl Default for SmootherConfig {
    fn default() -> Self {
        Self {
            min_cutoff: 1.0,
            beta: 0.007,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GestureConfig {
    pub sensitivity: f32,
    pub wake_gesture: String,
    pub enable_scroll: bool,
    pub enable_media_keys: bool,
    pub dead_zone: f32,
}

impl Default for GestureConfig {
    fn default() -> Self {
        Self {
            sensitivity: 1.0,
            wake_gesture: "PEACE_SIGN".to_string(),
            enable_scroll: true,
            enable_media_keys: true,
            dead_zone: 0.005,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VoiceDaemonConfig {
    #[serde(default = "default_voice_enabled")]
    pub enabled: bool,
    #[serde(default)]
    pub start_muted: bool,
    #[serde(default = "default_voice_model")]
    pub model_name: String,
    #[serde(default = "default_voice_compute")]
    pub compute_type: String,
    #[serde(default = "default_voice_threads")]
    pub cpu_threads: u32,
    #[serde(default = "default_voice_restarts")]
    pub max_restarts_per_minute: u32,
    #[serde(default = "default_voice_observation_only")]
    pub observation_only_g1: bool,
}
fn default_voice_enabled() -> bool { true }
fn default_voice_model() -> String { "base.en".to_string() }
fn default_voice_compute() -> String { "int8".to_string() }
fn default_voice_threads() -> u32 { 4 }
fn default_voice_restarts() -> u32 { 3 }
fn default_voice_observation_only() -> bool { true }
impl Default for VoiceDaemonConfig {
    fn default() -> Self { Self { enabled: true, start_muted: false, model_name: default_voice_model(),
        compute_type: default_voice_compute(), cpu_threads: 4, max_restarts_per_minute: 3,
        observation_only_g1: true } }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppConfig {
    pub version: String,
    pub camera_index: u32,
    pub daemon_port: u16,
    pub engine_port: u16,
    pub gesture: GestureConfig,
    pub smoother: SmootherConfig,
    pub autostart: bool,
    pub show_debug: bool,
    #[serde(default)]
    pub voice: VoiceDaemonConfig,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            version: env!("CARGO_PKG_VERSION").to_string(),
            camera_index: 0,
            daemon_port: DEFAULT_DAEMON_PORT,
            engine_port: DEFAULT_ENGINE_PORT,
            gesture: GestureConfig::default(),
            smoother: SmootherConfig::default(),
            autostart: false,
            show_debug: false,
            voice: VoiceDaemonConfig::default(),
        }
    }
}

impl AppConfig {
    pub fn config_path() -> PathBuf {
        let mut path = dirs_path();
        path.push("gestureflow.json");
        path
    }

    pub fn load_or_default() -> Self {
        let path = Self::config_path();
        if path.exists() {
            match std::fs::read_to_string(&path) {
                Ok(content) => match serde_json::from_str(&content) {
                    Ok(cfg) => {
                        info!("Config loaded from {:?}", path);
                        return cfg;
                    }
                    Err(e) => warn!("Config parse error: {}. Using defaults.", e),
                },
                Err(e) => warn!("Config read error: {}. Using defaults.", e),
            }
        } else {
            info!("No config file found. Using defaults.");
        }
        AppConfig::default()
    }

    pub fn save(&self) -> Result<()> {
        let path = Self::config_path();
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let json = serde_json::to_string_pretty(self)?;
        std::fs::write(&path, json)?;
        info!("Config saved to {:?}", path);
        Ok(())
    }
}

fn dirs_path() -> PathBuf {
    #[cfg(windows)]
    {
        if let Ok(appdata) = std::env::var("LOCALAPPDATA") {
            let mut p = PathBuf::from(appdata);
            p.push("GestureFlow");
            return p;
        }
    }
    #[cfg(target_os = "macos")]
    {
        if let Ok(home) = std::env::var("HOME") {
            let mut p = PathBuf::from(home);
            p.push("Library");
            p.push("Application Support");
            p.push("GestureFlow");
            return p;
        }
    }
    #[cfg(all(not(windows), not(target_os = "macos")))]
    {
        if let Ok(xdg) = std::env::var("XDG_CONFIG_HOME") {
            if !xdg.trim().is_empty() {
                let mut p = PathBuf::from(xdg);
                p.push("gestureflow");
                return p;
            }
        }
        if let Ok(home) = std::env::var("HOME") {
            let mut p = PathBuf::from(home);
            p.push(".config");
            p.push("gestureflow");
            return p;
        }
    }

    std::env::current_exe()
        .unwrap_or_default()
        .parent()
        .unwrap_or(&PathBuf::from("."))
        .to_path_buf()
}
