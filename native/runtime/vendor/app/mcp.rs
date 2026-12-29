//! Dive 3 built-in MCP server (`glide mcp` stdio AND `glide mcp --http 127.0.0.1:8787`
//! Streamable HTTP transport — implements GitHub Issue #5!).
//!
//! Exposes GLIDE's pure-Rust Windows UIA observation, execution, Dive Lens, status,
//! and emergency-stop controls to Claude Code, Codex, Antigravity, Cursor, OpenCode,
//! and T3 Code over standard JSON-RPC 2.0 `stdio` or localhost Streamable HTTP —
//! enforcing `excluded_apps`, `stale_target` re-verification, `confirm_dialog_enabled`,
//! and emergency cancellation on every call!

use anyhow::{Context, Result};
use glide_agent::ToolExecutor;
use glide_core::{AppConfig, SteeringHub};
use glide_cursor::{emergency_release_all_inputs, AppCatalog, DiveLensStore};
use glide_uia::UiaEngine;
use serde_json::{json, Value};
use std::io::{BufRead, Write};
use std::sync::Arc;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpListener;

pub const MCP_PROTOCOL_VERSION: &str = "2024-11-05";

pub fn mcp_tool_catalog() -> Value {
    json!([
        {
            "name": "desktop_observe",
            "description": "Observe the active Windows foreground window via UI Automation (UIA) DOM (respects excluded_apps and redacts password fields).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "max_nodes": { "type": "integer", "default": 90, "minimum": 10, "maximum": 200 }
                }
            }
        },
        {
            "name": "desktop_act",
            "description": "Execute a single GLIDE desktop tool (click, type_text, open_url, open_app, switch_tab, hotkey, scroll, screenshot, show_numbers, click_number, etc.) with live UIA stale_target and privacy guards.",
            "inputSchema": {
                "type": "object",
                "required": ["tool"],
                "properties": {
                    "tool": { "type": "string" },
                    "args": { "type": "object", "default": {} }
                }
            }
        },
        {
            "name": "desktop_lens",
            "description": "Inspect the current Dive Lens visual region selection if active.",
            "inputSchema": { "type": "object", "properties": {} }
        },
        {
            "name": "desktop_status",
            "description": "Return GLIDE version, foreground window metadata, and active privacy/safety settings.",
            "inputSchema": { "type": "object", "properties": {} }
        },
        {
            "name": "desktop_stop",
            "description": "Immediately cancel active automation and release all held synthetic mouse/keyboard inputs.",
            "inputSchema": { "type": "object", "properties": {} }
        }
    ])
}

fn jsonrpc_ok(id: Value, result: Value) -> Value {
    json!({ "jsonrpc": "2.0", "id": id, "result": result })
}

fn jsonrpc_err(id: Value, code: i64, message: impl Into<String>) -> Value {
    json!({
        "jsonrpc": "2.0",
        "id": id,
        "error": { "code": code, "message": message.into() }
    })
}

fn tool_text_result(text: impl Into<String>, is_error: bool) -> Value {
    json!({
        "content": [{ "type": "text", "text": text.into() }],
        "isError": is_error
    })
}

/// Handles protocol-level JSON-RPC messages (`initialize`, `ping`, `tools/list`, notifications)
/// purely deterministically without touching the OS desktop. Returns `None` for notifications
/// or `Some(Err(tool_call))` when the request requires live `tools/call` dispatch.
pub fn handle_protocol_message(msg: &Value) -> Result<Option<Value>, (Value, String, Value)> {
    let method = msg.get("method").and_then(|v| v.as_str()).unwrap_or("");
    let id = msg.get("id").cloned();

    // Notifications (no `id`) never get a response per JSON-RPC 2.0
    if id.is_none() || method.starts_with("notifications/") {
        return Ok(None);
    }
    let id = id.unwrap();

    match method {
        "initialize" => Ok(Some(jsonrpc_ok(
            id,
            json!({
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": { "tools": { "listChanged": false } },
                "serverInfo": {
                    "name": "glide",
                    "version": env!("CARGO_PKG_VERSION")
                }
            }),
        ))),
        "ping" => Ok(Some(jsonrpc_ok(id, json!({})))),
        "tools/list" => Ok(Some(jsonrpc_ok(id, json!({ "tools": mcp_tool_catalog() })))),
        "tools/call" => {
            let params = msg.get("params").cloned().unwrap_or_else(|| json!({}));
            let name = params
                .get("name")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            let args = params
                .get("arguments")
                .cloned()
                .unwrap_or_else(|| json!({}));
            Err((id, name, args))
        }
        other => Ok(Some(jsonrpc_err(
            id,
            -32601,
            format!("Method not found: {other}"),
        ))),
    }
}

async fn dispatch_tool_call(
    executor: &ToolExecutor,
    hub: &SteeringHub,
    lens: &DiveLensStore,
    cfg: &AppConfig,
    name: &str,
    args: &Value,
) -> Value {
    match name {
        "desktop_stop" => {
            hub.request_cancel();
            let (keys, buttons) = emergency_release_all_inputs();
            tool_text_result(
                format!(
                    "Stopped active automation and released {keys} key(s), {buttons} mouse button(s)."
                ),
                false,
            )
        }
        "desktop_status" => {
            let fg = executor.uia.foreground_window_info().await.ok();
            let payload = json!({
                "version": env!("CARGO_PKG_VERSION"),
                "set_of_mark_enabled": cfg.set_of_mark_enabled,
                "confirm_dialog_enabled": cfg.confirm_dialog_enabled,
                "excluded_apps_count": cfg.excluded_apps.len(),
                "foreground": fg.filter(|w| !cfg.is_app_excluded(&w.process_name, &w.title)).map(|w| json!({
                    "title": w.title,
                    "process_name": w.process_name,
                    "hwnd": w.hwnd,
                    "excluded": cfg.is_app_excluded(&w.process_name, &w.title)
                }))
            });
            tool_text_result(serde_json::to_string_pretty(&payload).unwrap_or_default(), false)
        }
        "desktop_lens" => match lens.current() {
            Some(sel) => tool_text_result(
                format!(
                    "Active Dive Lens selection: mode={:?}, bounds={:?}",
                    sel.mode,
                    sel.gesture.physical_bounds()
                ),
                false,
            ),
            None => tool_text_result("No active Dive Lens selection.", false),
        },
        "desktop_observe" => {
            let max_nodes = args
                .get("max_nodes")
                .and_then(|v| v.as_u64())
                .unwrap_or(90)
                .clamp(10, 200) as usize;
            match executor.uia.snapshot_foreground(max_nodes).await {
                Ok(snap) => {
                    if snap.is_excluded_window || cfg.is_app_excluded(&snap.window.process_name, &snap.window.title) {
                        tool_text_result(
                            format!(
                                "Blocked: '{}' is in privacy excluded_apps.",
                                snap.window.process_name
                            ),
                            true,
                        )
                    } else {
                        tool_text_result(snap.to_compact_prompt(max_nodes), false)
                    }
                }
                Err(e) => tool_text_result(format!("Observation failed: {e:#}"), true),
            }
        }
        "desktop_act" => {
            let Some(tool) = args.get("tool").and_then(|v| v.as_str()).filter(|s| !s.is_empty()) else {
                return tool_text_result("Missing required string field 'tool'.", true);
            };
            let tool_args = args.get("args").cloned().unwrap_or_else(|| json!({}));
            let snap = executor.uia.snapshot_foreground(90).await.ok();
            if snap.as_ref().is_none_or(|s| s.is_excluded_window) {
                return tool_text_result("No accessible foreground window.", true);
            }
            if let Some(ref s) = snap {
                if cfg.is_app_excluded(&s.window.process_name, &s.window.title) {
                    return tool_text_result(
                        format!(
                            "Blocked: '{}' is in privacy excluded_apps.",
                            s.window.process_name
                        ),
                        true,
                    );
                }
            }
            let approval = if cfg.confirm_dialog_enabled {
                executor.approval_label(tool, &tool_args, snap.as_ref())
            } else {
                None
            };
            if let Some(label) = approval {
                let req = crate::confirm::ConfirmRequest {
                    action: format!("MCP · {tool} \"{label}\""),
                    target: snap
                        .as_ref()
                        .map(|s| s.window.title.clone())
                        .unwrap_or_else(|| "Active window".into()),
                    detail: tool_args.to_string(),
                };
                let outcome = tokio::task::spawn_blocking(move || {
                    crate::confirm::request_human_confirmation(&req)
                })
                .await
                .unwrap_or(crate::confirm::ConfirmOutcome::Denied);
                if outcome == crate::confirm::ConfirmOutcome::Denied {
                    return tool_text_result(
                        format!("Blocked: consequential MCP action '{tool}' denied by user."),
                        true,
                    );
                }
            }
            match executor
                .execute(tool, &tool_args, snap.as_ref(), cfg)
                .await
            {
                Ok(exec) => tool_text_result(
                    format!("{} ({}ms)\n{}", exec.summary, exec.duration_ms, exec.output),
                    false,
                ),
                Err(e) => tool_text_result(format!("Action failed: {e:#}"), true),
            }
        }
        other => tool_text_result(format!("Unknown MCP tool '{other}'"), true),
    }
}

/// Runs the newline-delimited JSON-RPC 2.0 MCP server on stdin/stdout until EOF.
pub async fn run_stdio_server() -> Result<()> {
    let mut cfg = AppConfig::load();
    cfg.confirm_dialog_enabled = true;
    if let Ok(entries) = std::env::var("GLIDE_PRIVATE") {
        cfg.excluded_apps.extend(entries.split(';').map(str::trim)
            .filter(|entry| !entry.is_empty()).map(String::from));
    }
    let hub = SteeringHub::new();
    let lens = DiveLensStore::new();
    let uia = UiaEngine::start()?.with_exclusions(cfg.excluded_apps.clone());
    let apps = AppCatalog::new_indexed();
    let executor = ToolExecutor::new(uia, None, apps);

    let stdin = std::io::stdin();
    let mut stdout = std::io::stdout();
    for line in stdin.lock().lines() {
        let line = line?;
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let msg: Value = match serde_json::from_str(trimmed) {
            Ok(v) => v,
            Err(e) => {
                let err = jsonrpc_err(Value::Null, -32700, format!("Parse error: {e}"));
                writeln!(stdout, "{}", serde_json::to_string(&err)?)?;
                stdout.flush()?;
                continue;
            }
        };
        let reply = match handle_protocol_message(&msg) {
            Ok(Some(v)) => Some(v),
            Ok(None) => None,
            Err((id, name, args)) => {
                let result = dispatch_tool_call(&executor, &hub, &lens, &cfg, &name, &args).await;
                Some(jsonrpc_ok(id, result))
            }
        };
        if let Some(resp) = reply {
            writeln!(stdout, "{}", serde_json::to_string(&resp)?)?;
            stdout.flush()?;
        }
    }
    Ok(())
}

/// Parsed HTTP/1.1 request including security-relevant headers (`Host`, `Origin`, `Authorization`).
#[derive(Debug, Clone)]
pub struct ParsedHttpRequest {
    pub method: String,
    pub path: String,
    pub host: Option<String>,
    pub origin: Option<String>,
    pub authorization: Option<String>,
    pub body: Vec<u8>,
}

/// Parses a single HTTP/1.1 request buffer into `(method, path, body_bytes)`.
#[allow(dead_code)]
pub fn parse_http_request(raw: &[u8]) -> Option<(String, String, Vec<u8>)> {
    let req = parse_http_request_full(raw)?;
    Some((req.method, req.path, req.body))
}

pub fn parse_http_request_full(raw: &[u8]) -> Option<ParsedHttpRequest> {
    let split = raw.windows(4).position(|w| w == b"\r\n\r\n")?;
    let head = std::str::from_utf8(&raw[..split]).ok()?;
    let mut lines = head.lines();
    let req_line = lines.next()?;
    let mut parts = req_line.split_whitespace();
    let method = parts.next()?.to_string();
    let path = parts.next()?.to_string();
    let mut content_len = 0usize;
    let mut host = None;
    let mut origin = None;
    let mut authorization = None;
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            let key = k.trim();
            let val = v.trim();
            if key.eq_ignore_ascii_case("content-length") {
                content_len = val.parse().unwrap_or(0);
            } else if key.eq_ignore_ascii_case("host") {
                host = Some(val.to_string());
            } else if key.eq_ignore_ascii_case("origin") {
                origin = Some(val.to_string());
            } else if key.eq_ignore_ascii_case("authorization") {
                authorization = Some(val.to_string());
            }
        }
    }
    let body_start = split + 4;
    let body = if content_len > 0 && raw.len() >= body_start {
        raw[body_start..raw.len().min(body_start + content_len)].to_vec()
    } else if raw.len() > body_start {
        raw[body_start..].to_vec()
    } else {
        Vec::new()
    };
    Some(ParsedHttpRequest {
        method,
        path,
        host,
        origin,
        authorization,
        body,
    })
}

fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (&x, &y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn is_loopback_host(host: &str) -> bool {
    let h = host.trim().to_ascii_lowercase();
    if let Some(bracketed) = h.strip_prefix('[') {
        let ip = bracketed.split(']').next().unwrap_or("");
        return ip == "::1";
    }
    let without_port = h.split(':').next().unwrap_or("");
    matches!(without_port, "localhost" | "127.0.0.1")
        || without_port.starts_with("127.")
}

fn is_loopback_origin(origin: &str) -> bool {
    let trimmed = origin.trim();
    let rest = trimmed
        .strip_prefix("http://")
        .or_else(|| trimmed.strip_prefix("https://"))
        .unwrap_or("");
    let host_port = rest.split('/').next().unwrap_or("");
    !host_port.is_empty() && is_loopback_host(host_port)
}

/// Rejects non-loopback bind addresses unless `allow_non_loopback` is explicitly set AND a
/// caller-provided `GLIDE_MCP_TOKEN` is configured (#61).
pub fn validate_http_bind_addr(
    bind_addr: &str,
    allow_non_loopback: bool,
    has_explicit_token: bool,
) -> Result<()> {
    let addr: std::net::SocketAddr = bind_addr
        .parse()
        .or_else(|_| {
            // Allow "localhost:PORT" shorthand
            if let Some(port) = bind_addr.strip_prefix("localhost:") {
                format!("127.0.0.1:{port}").parse()
            } else {
                Err(bind_addr.parse::<std::net::SocketAddr>().unwrap_err())
            }
        })
        .with_context(|| format!("Invalid MCP HTTP bind address '{bind_addr}'"))?;
    if !addr.ip().is_loopback() {
        anyhow::ensure!(
            allow_non_loopback && has_explicit_token,
            "Refusing to bind MCP HTTP server on non-loopback address '{bind_addr}'. Set GLIDE_MCP_ALLOW_NON_LOOPBACK=1 and GLIDE_MCP_TOKEN to explicitly expose it."
        );
    }
    Ok(())
}

/// Validates Host (DNS-rebinding defense), Origin (browser CSRF defense), and Bearer token
/// authentication for an incoming MCP HTTP request (#61).
pub fn authorize_http_request(
    req: &ParsedHttpRequest,
    expected_token: &str,
    allow_non_loopback_host: bool,
) -> Result<(), (&'static str, String)> {
    if !allow_non_loopback_host {
        let host_ok = req.host.as_deref().is_some_and(is_loopback_host);
        if !host_ok {
            return Err((
                "403 Forbidden",
                r#"{"error":"Forbidden Host header (loopback required)"}"#.into(),
            ));
        }
    }
    if let Some(ref origin) = req.origin {
        if !is_loopback_origin(origin) {
            return Err((
                "403 Forbidden",
                r#"{"error":"Forbidden cross-origin request"}"#.into(),
            ));
        }
    }
    // `/health` stays readable locally without leaking sensitive data; `/mcp` ALWAYS requires Bearer token!
    if req.method == "GET" && req.path == "/health" {
        return Ok(());
    }
    let provided = req
        .authorization
        .as_deref()
        .and_then(|h| h.strip_prefix("Bearer ").or_else(|| h.strip_prefix("bearer ")))
        .map(str::trim)
        .unwrap_or("");
    if expected_token.is_empty() || !constant_time_eq(provided.as_bytes(), expected_token.as_bytes()) {
        return Err((
            "401 Unauthorized",
            r#"{"error":"Missing or invalid Authorization: Bearer token"}"#.into(),
        ));
    }
    Ok(())
}

/// Runs the Streamable HTTP MCP transport (`POST /mcp`, `GET /health`) bound to `bind_addr`
/// (defaults to loopback `127.0.0.1:8787` for local safety, with mandatory Bearer token, Host,
/// and Origin verification per #61).
pub async fn run_http_server(bind_addr: &str) -> Result<()> {
    let allow_non_loopback = std::env::var("GLIDE_MCP_ALLOW_NON_LOOPBACK")
        .map(|v| v == "1" || v.eq_ignore_ascii_case("true"))
        .unwrap_or(false);
    let env_token = std::env::var("GLIDE_MCP_TOKEN")
        .ok()
        .map(|t| t.trim().to_string())
        .filter(|t| !t.is_empty());
    validate_http_bind_addr(bind_addr, allow_non_loopback, env_token.is_some())?;
    let generated = env_token.is_none();
    let token = Arc::new(env_token.unwrap_or_else(|| {
        format!(
            "{}{}",
            glide_core::Uuid::new_v4().simple(),
            glide_core::Uuid::new_v4().simple()
        )
    }));

    let cfg = Arc::new(AppConfig::load());
    let hub = Arc::new(SteeringHub::new());
    let lens = Arc::new(DiveLensStore::new());
    let uia = UiaEngine::start()?;
    let apps = AppCatalog::new_indexed();
    let executor = Arc::new(ToolExecutor::new(uia, None, apps));

    let listener = TcpListener::bind(bind_addr)
        .await
        .with_context(|| format!("Failed to bind MCP Streamable HTTP server on {bind_addr}"))?;
    tracing::info!("GLIDE MCP Streamable HTTP listening on http://{bind_addr}/mcp (Bearer auth enabled)");
    eprintln!("GLIDE MCP Streamable HTTP listening on http://{bind_addr}/mcp");
    if generated {
        eprintln!("GLIDE MCP Bearer Token (pass as Authorization: Bearer <token>): {token}");
    }

    loop {
        let (mut stream, _) = listener.accept().await?;
        let executor = Arc::clone(&executor);
        let hub = Arc::clone(&hub);
        let lens = Arc::clone(&lens);
        let cfg = Arc::clone(&cfg);
        let token = Arc::clone(&token);
        tokio::spawn(async move {
            let mut buf = Vec::with_capacity(4096);
            let mut tmp = [0u8; 4096];
            let mut expected_total: Option<usize> = None;
            loop {
                let n = match tokio::time::timeout(
                    std::time::Duration::from_secs(5),
                    stream.read(&mut tmp),
                )
                .await
                {
                    Ok(Ok(0)) | Err(_) | Ok(Err(_)) => break,
                    Ok(Ok(n)) => n,
                };
                buf.extend_from_slice(&tmp[..n]);
                if expected_total.is_none() {
                    if let Some(split) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
                        let head = String::from_utf8_lossy(&buf[..split]);
                        let cl = head
                            .lines()
                            .find_map(|l| {
                                let (k, v) = l.split_once(':')?;
                                k.trim()
                                    .eq_ignore_ascii_case("content-length")
                                    .then(|| v.trim().parse::<usize>().ok())
                                    .flatten()
                            })
                            .unwrap_or(0);
                        expected_total = Some(split + 4 + cl);
                    }
                }
                if let Some(tot) = expected_total {
                    if buf.len() >= tot {
                        break;
                    }
                }
                if buf.len() > 2 * 1024 * 1024 {
                    break;
                }
            }

            let (status, body) = match parse_http_request_full(&buf) {
                Some(req) => match authorize_http_request(&req, &token, allow_non_loopback) {
                    Err((code, err_body)) => (code, err_body),
                    Ok(()) if req.method == "GET" && (req.path == "/health" || req.path == "/") => (
                        "200 OK",
                        json!({"ok": true, "server": "glide", "version": env!("CARGO_PKG_VERSION"), "endpoint": "/mcp"}).to_string(),
                    ),
                    Ok(()) if req.method == "POST" && (req.path == "/mcp" || req.path == "/") => {
                        match serde_json::from_slice::<Value>(&req.body) {
                            Ok(msg) => {
                                let reply = match handle_protocol_message(&msg) {
                                    Ok(Some(v)) => Some(v),
                                    Ok(None) => None,
                                    Err((id, name, args)) => {
                                        let res = dispatch_tool_call(&executor, &hub, &lens, &cfg, &name, &args).await;
                                        Some(jsonrpc_ok(id, res))
                                    }
                                };
                                match reply {
                                    Some(v) => ("200 OK", serde_json::to_string(&v).unwrap_or_default()),
                                    None => ("202 Accepted", String::new()),
                                }
                            }
                            Err(e) => (
                                "400 Bad Request",
                                serde_json::to_string(&jsonrpc_err(Value::Null, -32700, format!("Parse error: {e}")))
                                    .unwrap_or_default(),
                            ),
                        }
                    }
                    Ok(()) => ("404 Not Found", r#"{"error":"Use POST /mcp or GET /health"}"#.into()),
                },
                None => ("400 Bad Request", r#"{"error":"Malformed HTTP request"}"#.into()),
            };

            let resp = format!(
                "HTTP/1.1 {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                body.len(),
                body
            );
            let _ = stream.write_all(resp.as_bytes()).await;
            let _ = stream.shutdown().await;
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn mcp_protocol_handles_initialize_tools_list_notifications_and_tool_call() {
        let init = json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{}});
        let resp = handle_protocol_message(&init).unwrap().unwrap();
        assert_eq!(resp["id"], 1);
        assert_eq!(resp["result"]["serverInfo"]["name"], "glide");
        assert_eq!(resp["result"]["protocolVersion"], MCP_PROTOCOL_VERSION);

        let notif = json!({"jsonrpc":"2.0","method":"notifications/initialized"});
        assert!(handle_protocol_message(&notif).unwrap().is_none());

        let list = json!({"jsonrpc":"2.0","id":2,"method":"tools/list"});
        let list_resp = handle_protocol_message(&list).unwrap().unwrap();
        let tools = list_resp["result"]["tools"].as_array().unwrap();
        let names: Vec<&str> = tools.iter().filter_map(|t| t["name"].as_str()).collect();
        assert_eq!(
            names,
            vec![
                "desktop_observe",
                "desktop_act",
                "desktop_lens",
                "desktop_status",
                "desktop_stop"
            ]
        );

        let call = json!({
            "jsonrpc":"2.0",
            "id":3,
            "method":"tools/call",
            "params":{"name":"desktop_stop","arguments":{}}
        });
        let (id, name, _args) = handle_protocol_message(&call).unwrap_err();
        assert_eq!(id, 3);
        assert_eq!(name, "desktop_stop");

        let raw_http = b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:8787\r\nContent-Length: 42\r\n\r\n{\"jsonrpc\":\"2.0\",\"id\":9,\"method\":\"ping\"}  ";
        let (method, path, body) = parse_http_request(raw_http).unwrap();
        assert_eq!(method, "POST");
        assert_eq!(path, "/mcp");
        let parsed: Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(parsed["method"], "ping");
    }

    #[test]
    fn mcp_http_hardening_rejects_non_loopback_missing_token_rebinding_host_and_foreign_origin() {
        // 1. Bind validation
        assert!(validate_http_bind_addr("127.0.0.1:8787", false, false).is_ok());
        assert!(validate_http_bind_addr("[::1]:8787", false, false).is_ok());
        assert!(validate_http_bind_addr("0.0.0.0:8787", false, false).is_err());
        assert!(validate_http_bind_addr("0.0.0.0:8787", true, false).is_err());
        assert!(validate_http_bind_addr("0.0.0.0:8787", true, true).is_ok());

        // 2. Missing token -> 401
        let no_tok = parse_http_request_full(
            b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:8787\r\nContent-Length: 2\r\n\r\n{}",
        )
        .unwrap();
        assert_eq!(authorize_http_request(&no_tok, "secret123", false).unwrap_err().0, "401 Unauthorized");

        // 3. DNS-rebinding Host -> 403
        let rebind = parse_http_request_full(
            b"POST /mcp HTTP/1.1\r\nHost: evil.example:8787\r\nAuthorization: Bearer secret123\r\nContent-Length: 2\r\n\r\n{}",
        )
        .unwrap();
        assert_eq!(authorize_http_request(&rebind, "secret123", false).unwrap_err().0, "403 Forbidden");

        // 4. Foreign Origin -> 403
        let foreign_origin = parse_http_request_full(
            b"POST /mcp HTTP/1.1\r\nHost: 127.0.0.1:8787\r\nOrigin: https://attacker.site\r\nAuthorization: Bearer secret123\r\nContent-Length: 2\r\n\r\n{}",
        )
        .unwrap();
        assert_eq!(authorize_http_request(&foreign_origin, "secret123", false).unwrap_err().0, "403 Forbidden");

        // 5. Valid loopback Host + Bearer token (+ optional loopback Origin) -> Ok
        let good = parse_http_request_full(
            b"POST /mcp HTTP/1.1\r\nHost: localhost:8787\r\nOrigin: http://127.0.0.1:3000\r\nAuthorization: Bearer secret123\r\nContent-Length: 2\r\n\r\n{}",
        )
        .unwrap();
        assert!(authorize_http_request(&good, "secret123", false).is_ok());
    }
}
