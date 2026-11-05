//! HTTP API Server (axum)
//!
//! Serves the Settings UI static files and exposes a REST API to
//! read/write configuration, report real engine/worker health & capabilities,
//! and dispatch authenticated pause/resume/quit controls through the active
//! Python worker session (Phase 2.2 §4).

use std::net::SocketAddr;
use std::sync::Arc;
use std::time::Duration;

use anyhow::Result;
use axum::{
    extract::State,
    http::{
        header::{HOST, ORIGIN},
        Method, Request, StatusCode,
    },
    middleware::{from_fn_with_state, Next},
    response::{IntoResponse, Json, Response},
    routing::{get, post},
    Router,
};
use serde_json::{json, Value};
use tokio::sync::RwLock;
use tower_http::services::ServeDir;
use tracing::{info, warn};

use crate::config::AppConfig;
use crate::engine_supervisor::{ControlDispatchError, EngineSupervisor, ShutdownCoordinator};

const CONTROL_ACTION_TIMEOUT: Duration = Duration::from_millis(1500);

#[derive(Clone)]
struct LocalMutationPolicy {
    expected_origin: String,
    expected_host: String,
}

/// Protect state-changing loopback routes from browser cross-site requests.
/// The desktop WebView is loaded from this exact origin, and the tray uses the
/// matching Host header without an Origin header. No permissive CORS is needed.
async fn validate_local_mutation_origin(
    State(policy): State<LocalMutationPolicy>,
    request: Request<axum::body::Body>,
    next: Next,
) -> Response {
    let method = request.method();
    let is_mutating = matches!(
        *method,
        Method::POST | Method::PUT | Method::PATCH | Method::DELETE
    );

    if is_mutating {
        let host = request
            .headers()
            .get(HOST)
            .and_then(|value| value.to_str().ok())
            .unwrap_or("");
        if host != policy.expected_host {
            return (
                StatusCode::FORBIDDEN,
                Json(json!({
                    "ok": false,
                    "status": "forbidden",
                    "error": "Mutating requests must target the daemon's exact loopback Host"
                })),
            )
                .into_response();
        }

        // Browser form/fetch requests carry Origin. The tray's native HTTP
        // client intentionally omits it, so absence is allowed only with the
        // exact loopback Host validated above.
        if let Some(origin) = request.headers().get(ORIGIN) {
            if origin.to_str().ok() != Some(policy.expected_origin.as_str()) {
                return (
                    StatusCode::FORBIDDEN,
                    Json(json!({
                        "ok": false,
                        "status": "forbidden",
                        "error": "Cross-origin requests cannot mutate daemon state"
                    })),
                )
                    .into_response();
            }
        }
    }

    next.run(request).await
}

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
        .route("/api/v1/config", get(get_config).post(update_config))
        .route("/api/status", get(get_status))
        .route("/api/v1/status", get(get_status))
        .route("/api/action/pause", post(action_pause))
        .route("/api/v1/action/pause", post(action_pause))
        .route("/api/action/resume", post(action_resume))
        .route("/api/v1/action/resume", post(action_resume))
        .route("/api/voice/status", get(voice_status))
        .route("/api/voice/mute", post(voice_mute))
        .route("/api/voice/unmute", post(voice_unmute))
        .route("/api/action/quit", post(action_quit))
        .route("/api/v1/action/quit", post(action_quit))
        .nest_service("/", ServeDir::new("ui/dist"))
        .layer(from_fn_with_state(
            LocalMutationPolicy {
                expected_origin: format!("http://127.0.0.1:{port}"),
                expected_host: format!("127.0.0.1:{port}"),
            },
            validate_local_mutation_origin,
        ))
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

async fn update_config(State(st): State<ApiState>, Json(body): Json<Value>) -> impl IntoResponse {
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
    if let Some(v) = body.pointer("/voice/enabled").and_then(Value::as_bool) { config.voice.enabled = v; }
    if let Some(v) = body.pointer("/voice/start_muted").and_then(Value::as_bool) { config.voice.start_muted = v; }
    if let Some(v) = body.pointer("/voice/model_name").and_then(Value::as_str) { config.voice.model_name = v.chars().take(64).collect(); }
    if let Some(v) = body.pointer("/voice/compute_type").and_then(Value::as_str) { config.voice.compute_type = v.chars().take(32).collect(); }
    if let Some(v) = body.pointer("/voice/cpu_threads").and_then(Value::as_u64) { config.voice.cpu_threads = v.clamp(1, 32) as u32; }
    if let Some(v) = body.pointer("/voice/max_restarts_per_minute").and_then(Value::as_u64) { config.voice.max_restarts_per_minute = v.clamp(1, 10) as u32; }
    // V1-G1 is an observation-only release. This invariant cannot be disabled
    // through the local settings API.
    config.voice.observation_only_g1 = true;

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
            "voice": {
                "worker_alive": snap.voice_worker_alive,
                "worker_ready": snap.voice_worker_ready,
                "listening_state": snap.voice_listening_state,
                "software_muted": snap.voice_software_muted,
                "hardware_mute": snap.voice_hardware_mute,
                "restart_count": snap.voice_restart_count,
                "fault_latched": snap.voice_fault_latched,
                "last_transcript": snap.voice_last_transcript,
                "last_error": snap.voice_last_error,
                "observation_only_g1": true
            }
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

async fn dispatch_runtime_control(
    st: &ApiState,
    action: &'static str,
    success_status_label: &'static str,
) -> (StatusCode, Json<Value>) {
    let Some(sup) = st.supervisor.clone() else {
        return (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(json!({
                "ok": false,
                "status": "unconfigured",
                "action": action,
                "error": "EngineSupervisor is not configured on this daemon instance"
            })),
        );
    };

    let join_res = tokio::task::spawn_blocking(move || {
        sup.dispatch_control_action(action, CONTROL_ACTION_TIMEOUT)
    })
    .await;

    match join_res {
        Ok(Ok(outcome)) => (
            StatusCode::OK,
            Json(json!({
                "ok": true,
                "status": success_status_label,
                "action": action,
                "engine_status": outcome.status,
                "session_state": outcome.session_state,
                "paused": outcome.paused,
                "session_id": outcome.session_id,
                "voice": outcome.voice
            })),
        ),
        Ok(Err(err)) => {
            warn!("Control action '{}' failed: {}", action, err);
            match err {
                ControlDispatchError::EngineNotReady(msg)
                | ControlDispatchError::WorkerNotConnected(msg) => (
                    StatusCode::SERVICE_UNAVAILABLE,
                    Json(json!({
                        "ok": false,
                        "status": "unavailable",
                        "action": action,
                        "error": msg
                    })),
                ),
                ControlDispatchError::Timeout(msg) => (
                    StatusCode::GATEWAY_TIMEOUT,
                    Json(json!({
                        "ok": false,
                        "status": "timeout",
                        "action": action,
                        "error": msg
                    })),
                ),
                ControlDispatchError::Rejected { status, message } => (
                    StatusCode::CONFLICT,
                    Json(json!({
                        "ok": false,
                        "status": status,
                        "action": action,
                        "error": message
                    })),
                ),
                ControlDispatchError::TransportError(msg) => (
                    StatusCode::BAD_GATEWAY,
                    Json(json!({
                        "ok": false,
                        "status": "transport_error",
                        "action": action,
                        "error": msg
                    })),
                ),
            }
        }
        Err(join_err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({
                "ok": false,
                "status": "internal_error",
                "action": action,
                "error": format!("Control dispatch task failed: {}", join_err)
            })),
        ),
    }
}

async fn voice_status(State(st): State<ApiState>) -> impl IntoResponse {
    dispatch_runtime_control(&st, "voice_status", "voice_status").await
}
async fn voice_mute(State(st): State<ApiState>) -> impl IntoResponse {
    dispatch_runtime_control(&st, "voice_mute", "voice_muted").await
}
async fn voice_unmute(State(st): State<ApiState>) -> impl IntoResponse {
    dispatch_runtime_control(&st, "voice_unmute", "voice_unmuted").await
}

async fn action_pause(State(st): State<ApiState>) -> impl IntoResponse {
    info!("Pause action triggered via API.");
    dispatch_runtime_control(&st, "pause", "paused").await
}

async fn action_resume(State(st): State<ApiState>) -> impl IntoResponse {
    info!("Resume action triggered via API.");
    dispatch_runtime_control(&st, "resume", "resumed").await
}

async fn action_quit(State(st): State<ApiState>) -> impl IntoResponse {
    info!("Quit action triggered via API.");
    st.shutdown.trigger("API /api/action/quit request");
    (
        StatusCode::OK,
        Json(json!({
            "ok": true,
            "status": "shutting_down"
        })),
    )
}
