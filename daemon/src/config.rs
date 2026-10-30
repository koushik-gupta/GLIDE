//! AppConfig — Persistent configuration management.
//!
//! Reads from / writes to `gestureflow.json` in the user's AppData directory.
//! Falls back to compiled-in defaults if the file doesn't exist.

use serde::{Deserialize, Serialize};
use std::path::PathBuf;
use anyhow::Result;
use tracing::{info, warn};

/// Default port for the settings API HTTP server
pub const DEFAULT_DAEMON_PORT: u16 = 8787;
/// Default port for the C++ engine IPC
pub const DEFAULT_ENGINE_PORT: u16 = 7878;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SmootherConfig {
    pub min_cutoff: f32,
    pub beta:       f32,
}

impl Default for SmootherConfig {
    fn default() -> Self {
        Self { min_cutoff: 1.0, beta: 0.007 }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct GestureConfig {
    pub sensitivity:       f32,
    pub wake_gesture:      String,
    pub enable_scroll:     bool,
    pub enable_media_keys: bool,
    pub dead_zone:         f32,   // Minimum movement to register (0.0–0.1)
}

impl Default for GestureConfig {
    fn default() -> Self {
        Self {
            sensitivity:       1.0,
            wake_gesture:      "PEACE_SIGN".to_string(),
            enable_scroll:     true,
            enable_media_keys: true,
            dead_zone:         0.005,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AppConfig {
    pub version:      String,
    pub camera_index: u32,
    pub daemon_port:  u16,
    pub engine_port:  u16,
    pub gesture:      GestureConfig,
    pub smoother:     SmootherConfig,
    pub autostart:    bool,
    pub show_debug:   bool,
}

impl Default for AppConfig {
    fn default() -> Self {
        Self {
            version:      env!("CARGO_PKG_VERSION").to_string(),
            camera_index: 0,
            daemon_port:  DEFAULT_DAEMON_PORT,
            engine_port:  DEFAULT_ENGINE_PORT,
            gesture:      GestureConfig::default(),
            smoother:     SmootherConfig::default(),
            autostart:    false,
            show_debug:   false,
        }
    }
}

impl AppConfig {
    /// Returns the path to the config file in AppData/Local/GestureFlow/
    pub fn config_path() -> PathBuf {
        let mut path = dirs_path();
        path.push("gestureflow.json");
        path
    }

    /// Load config from disk, or return defaults if not found / parse error.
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

    /// Save config to disk.
    pub fn save(&self) -> Result<()> {
        let path = Self::config_path();
        // Ensure parent directory exists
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
    // Try APPDATA/Local/GestureFlow, fall back to exe directory
    if let Ok(appdata) = std::env::var("LOCALAPPDATA") {
        let mut p = PathBuf::from(appdata);
        p.push("GestureFlow");
        return p;
    }
    // Fallback: same directory as the executable
    std::env::current_exe()
        .unwrap_or_default()
        .parent()
        .unwrap_or(&PathBuf::from("."))
        .to_path_buf()
}
