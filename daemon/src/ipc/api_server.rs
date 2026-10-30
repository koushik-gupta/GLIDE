//! HTTP API Server (axum)
//!
//! Serves the Settings UI static files and exposes a REST API to
//! read/write configuration without restarting the daemon.
//!
//! Endpoints:
//!   GET  /api/config          → Return current config as JSON
//!   POST /api/config          → Update config (partial update supported)
//!   POST /api/action/pause    → Send pause signal to C++ engine
//!   POST /api/action/resume   → Send resume signal to C++ engine
//!   GET  /api/status          → Return daemon + engine status
//!   GET  /                    → Serve Settings UI (index.html)

use std::sync::Arc;
use std::net::SocketAddr;

use axum::{
    Router,
    routing::{get, post},
    extract::State,
    response::{Json, IntoResponse},
    http::StatusCode,
};
use tower_http::{cors::CorsLayer, services::ServeDir};
use tokio::sync::RwLock;
use serde_json::{json, Value};
use anyhow::Result;
use tracing::info;

use crate::config::AppConfig;

/// Shared state passed to all route handlers
type SharedConfig = Arc<RwLock<AppConfig>>;

pub async fn start(config: SharedConfig, port: u16) -> Result<()> {
    let app = Router::new()
        .route("/api/config",         get(get_config).post(update_config))
        .route("/api/status",         get(get_status))
        .route("/api/action/pause",   post(action_pause))
        .route("/api/action/resume",  post(action_resume))
        // Serve the settings UI built by Vite (npm run build → ui/dist/)
        .nest_service("/", ServeDir::new("ui/dist"))
        // CORS: allow the UI (served from same origin) to call the API
        .layer(CorsLayer::permissive())
        .with_state(config);

    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    info!("Settings API listening on http://{}", addr);

    let listener = tokio::net::TcpListener::bind(addr).await?;
    axum::serve(listener, app).await?;
    Ok(())
}

// ── Route handlers ─────────────────────────────────────────────────────────────

/// GET /api/config — Return full config as JSON
async fn get_config(State(cfg): State<SharedConfig>) -> impl IntoResponse {
    let config = cfg.read().await;
    Json(serde_json::to_value(&*config).unwrap_or(json!({})))
}

/// POST /api/config — Apply partial config update and persist
async fn update_config(
    State(cfg): State<SharedConfig>,
    Json(body): Json<Value>,
) -> impl IntoResponse {
    let mut config = cfg.write().await;

    // Apply individual fields if present in the body
    if let Some(v) = body.get("sensitivity").and_then(|v| v.as_f64()) {
        config.gesture.sensitivity = v as f32;
    }
    if let Some(v) = body.get("camera_index").and_then(|v| v.as_u64()) {
        config.camera_index = v as u32;
    }
    if let Some(v) = body.get("enable_scroll").and_then(|v| v.as_bool()) {
        config.gesture.enable_scroll = v;
    }
    if let Some(v) = body.get("enable_media_keys").and_then(|v| v.as_bool()) {
        config.gesture.enable_media_keys = v;
    }
    if let Some(v) = body.get("min_cutoff").and_then(|v| v.as_f64()) {
        config.smoother.min_cutoff = v as f32;
    }
    if let Some(v) = body.get("beta").and_then(|v| v.as_f64()) {
        config.smoother.beta = v as f32;
    }

    match config.save() {
        Ok(_)  => (StatusCode::OK, Json(json!({"status": "saved"}))),
        Err(e) => (StatusCode::INTERNAL_SERVER_ERROR,
                   Json(json!({"error": e.to_string()}))),
    }
}

/// GET /api/status — Return current daemon status
async fn get_status(State(cfg): State<SharedConfig>) -> impl IntoResponse {
    let config = cfg.read().await;
    Json(json!({
        "daemon":   "running",
        "version":  config.version,
        "camera":   config.camera_index,
        // TODO: Ping C++ engine IPC to check if it's alive
        "engine":   "unknown",
        "ai_layer": "unknown",
    }))
}

/// POST /api/action/pause
async fn action_pause() -> impl IntoResponse {
    // TODO: Send pause command to C++ engine via socket
    info!("Pause action triggered via API.");
    Json(json!({"status": "pause_sent"}))
}

/// POST /api/action/resume  
async fn action_resume() -> impl IntoResponse {
    // TODO: Send resume command to C++ engine via socket
    info!("Resume action triggered via API.");
    Json(json!({"status": "resume_sent"}))
}
