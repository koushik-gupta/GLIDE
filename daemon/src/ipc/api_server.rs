//! HTTP API Server (axum)
//!
//! Serves the Settings UI static files and exposes a REST API to
//! read/write configuration, report real engine/worker health & capabilities,
//! and dispatch pause/resume/quit controls.

use std::net::SocketAddr;
use std::sync::Arc;

use anyhow::Result;
use axum::{
    extract::State,
    http::StatusCode,
    response::{IntoResponse, Json},
    routing::{get, post},
    Router,
};
use serde_json::{json, Value};
use tokio::sync::RwLock;
use tower_http::{cors::CorsLayer, services::ServeDir};
use tracing::info;

use crate::config::AppConfig;
use crate::engine_supervisor::{
    default_ipc_endpoint, send_engine_control_command, EngineSupervisor, ShutdownCoordinator,
};

#[derive(Clone)]
pub struct ApiState {
    pub config: Arc<RwLock<AppConfig>>,
    pub supervisor: Option<Arc<EngineSupervisor>>,
    pub shutdown: ShutdownCoordinator,
}

pub async fn start(
    config: Arc<RwLock<AppConfig>>,
    supervisor: Option<Arc<EngineSupervisor>>,
    shutdown: ShutdownCoordinator,
    port: u16,
) -> Result<()> {
    let mut shutdown_rx = shutdown.subscribe();
    let state = ApiState {
        config,
        supervisor,
        shutdown,
    };

    let app = Router::new()
        .route("/api/config", get(get_config).post(update_config))
        .route("/api/status", get(get_status))
        .route("/api/action/pause", post(action_pause))
        .route("/api/action/resume", post(action_resume))
        .route("/api/action/quit", post(action_quit))
        .nest_service("/", ServeDir::new("ui/dist"))
        .layer(CorsLayer::permissive())
        .with_state(state);

    let addr = SocketAddr::from(([127, 0, 0, 1], port));
    info!("Settings API listening on http://{}", addr);

    let listener = tokio::net::TcpListener::bind(addr).await?;
    axum::serve(listener, app)
        .with_graceful_shutdown(async move {
            let _ = shutdown_rx.changed().await;
        })
        .await?;
    Ok(())
}

async fn get_config(State(st): State<ApiState>) -> impl IntoResponse {
    let config = st.config.read().await;
    Json(serde_json::to_value(&*config).unwrap_or(json!({})))
}

async fn update_config(
    State(st): State<ApiState>,
    Json(body): Json<Value>,
) -> impl IntoResponse {
    let mut config = st.config.write().await;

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
        Ok(_) => (StatusCode::OK, Json(json!({"status": "saved"}))),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"error": e.to_string()})),
        ),
    }
}

async fn get_status(State(st): State<ApiState>) -> impl IntoResponse {
    let config = st.config.read().await;
    if let Some(ref sup) = st.supervisor {
        let snap = sup.health_snapshot();
        return Json(json!({
            "daemon": "running",
            "version": config.version,
            "camera": config.camera_index,
            "supervisor_state": snap.state,
            "engine": if snap.engine_ready { "ready" } else if snap.engine_alive { "starting" } else { "stopped" },
            "backend": snap.backend_name,
            "backend_ready": snap.backend_ready,
            "ai_layer": if snap.worker_ready && !snap.vision_only { "operational" } else if snap.worker_alive { "starting" } else { "stopped" },
            "capabilities": snap.capabilities,
            "ipc_endpoint": snap.ipc_endpoint,
            "last_error": snap.last_error,
        }));
    }

    Json(json!({
        "daemon": "running",
        "version": config.version,
        "camera": config.camera_index,
        "engine": "unconfigured",
        "ai_layer": "unconfigured",
    }))
}

async fn action_pause(State(st): State<ApiState>) -> impl IntoResponse {
    info!("Pause action triggered via API.");
    let ep = st
        .supervisor
        .as_ref()
        .map(|s| s.health_snapshot().ipc_endpoint)
        .unwrap_or_else(default_ipc_endpoint);
    let _ = send_engine_control_command(&ep, "control.pause");
    Json(json!({"status": "pause_sent"}))
}

async fn action_resume(State(st): State<ApiState>) -> impl IntoResponse {
    info!("Resume action triggered via API.");
    let ep = st
        .supervisor
        .as_ref()
        .map(|s| s.health_snapshot().ipc_endpoint)
        .unwrap_or_else(default_ipc_endpoint);
    let _ = send_engine_control_command(&ep, "control.resume");
    Json(json!({"status": "resume_sent"}))
}

async fn action_quit(State(st): State<ApiState>) -> impl IntoResponse {
    info!("Quit action triggered via API.");
    st.shutdown.trigger("API /api/action/quit request");
    Json(json!({"status": "shutting_down"}))
}
