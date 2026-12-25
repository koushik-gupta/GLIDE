/**
 * @file InputRouter.cpp
 * @brief Routes gesture events and versioned IPC commands to OS actions with full safety engine.
 *
 * Implements:
 *   - Authoritative SessionState safety state machine (starts non-injecting)
 *   - Common validation boundary for all versioned IPC operations
 *   - Central tracking of held buttons and keys with deterministic release_all
 *   - Structured Result<void> propagation from native backend to IPC caller
 *   - Preserved 5-layer gesture safety pipeline for legacy GestureEvent routing
 */

#include "pipeline/InputRouter.hpp"
#include "platform/BackendFactory.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <iostream>
#include <utility>

namespace gestureflow {
namespace pipeline {

using GestureType  = gesture::GestureType;
using GestureEvent = gesture::GestureEvent;
using namespace platform;

// ─────────────────────────────────────────────────────────────────────────────
// Constructors / Destructor
// ─────────────────────────────────────────────────────────────────────────────

InputRouter::InputRouter(
    std::unique_ptr<IInputBackend> backend,
    std::string backend_name,
    std::string backend_reason
)
    : m_backend(std::move(backend))
    , m_backend_name(std::move(backend_name))
    , m_backend_reason(std::move(backend_reason))
    , m_smoother(std::make_unique<utils::SmoothingFilter>(30.0, 1.0, 0.007))
    , m_enabled(false)
    , m_session_state(SessionState::WAITING_FOR_SESSION)
{
    if (m_backend) {
        auto disp = m_backend->displays();
        if (disp.is_ok() && !disp.value().empty()) {
            m_screen_w = disp.value().front().width;
            m_screen_h = disp.value().front().height;
        }
    } else {
        m_session_state = SessionState::ERROR;
        if (m_backend_reason.empty()) {
            m_backend_reason = "No input backend provided";
        }
    }
}

InputRouter::InputRouter()
    : m_smoother(std::make_unique<utils::SmoothingFilter>(30.0, 1.0, 0.007))
    , m_enabled(false)
    , m_session_state(SessionState::WAITING_FOR_SESSION)
{
    auto sel = platform::create_backend();
    m_backend        = std::move(sel.backend);
    m_backend_name   = platform::backend_kind_name(sel.kind);
    m_backend_reason = sel.reason;
    if (m_backend) {
        auto disp = m_backend->displays();
        if (disp.is_ok() && !disp.value().empty()) {
            m_screen_w = disp.value().front().width;
            m_screen_h = disp.value().front().height;
        }
    } else {
        m_session_state = SessionState::ERROR;
    }
}

InputRouter::~InputRouter() {
    std::lock_guard<std::mutex> lock(m_mutex);
    release_all_locked();
}

// ─────────────────────────────────────────────────────────────────────────────
// Session & Safety State Machine (§3)
// ─────────────────────────────────────────────────────────────────────────────

SessionState InputRouter::session_state() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_session_state;
}

std::string InputRouter::active_session_id() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_active_session_id;
}

Result<void> InputRouter::begin_session(const std::string& session_id) {
    std::lock_guard<std::mutex> lock(m_mutex);

    if (m_emergency_stopped || m_session_state == SessionState::STOPPED) {
        return Result<void>::fail("Engine has been stopped", ResultStatus::EMERGENCY_STOPPED);
    }
    if (session_id.empty() || session_id.size() > 128) {
        return Result<void>::fail("Invalid session_id", ResultStatus::INVALID_SESSION);
    }
    if (m_invalidated_sessions.count(session_id) > 0) {
        return Result<void>::fail(
            "Session ID '" + session_id + "' was previously invalidated; reconnect requires a new session_id",
            ResultStatus::INVALID_SESSION
        );
    }

    // Retire the previous session before accepting a replacement. A failed
    // release must fail the handshake closed: never let a new client start
    // issuing input while the backend still reports keys/buttons held.
    if (!m_active_session_id.empty() && m_active_session_id != session_id) {
        m_invalidated_sessions.insert(m_active_session_id);
        m_active_session_id.clear();
    }

    m_enabled = false;
    auto released = release_all_locked();
    if (released.is_error()) {
        reset_safety_state();
        m_session_state = SessionState::ERROR;
        return Result<void>::fail(
            "Cannot begin a new session because previously held inputs could not be released: "
                + released.error().message,
            ResultStatus::BACKEND_FAILURE
        );
    }

    reset_safety_state();
    m_command_timestamps.clear();

    m_active_session_id = session_id;
    m_enabled           = false;
    m_session_state     = SessionState::SESSION_READY_PAUSED;
    return Result<void>::ok();
}

Result<void> InputRouter::resume_session(const std::string& session_id) {
    std::lock_guard<std::mutex> lock(m_mutex);

    if (m_emergency_stopped || m_session_state == SessionState::STOPPED) {
        return Result<void>::fail("Engine is stopped; cannot resume", ResultStatus::EMERGENCY_STOPPED);
    }
    if (m_session_state == SessionState::WAITING_FOR_SESSION ||
        m_session_state == SessionState::DISCONNECTED ||
        m_session_state == SessionState::WATCHDOG_TRIGGERED) {
        return Result<void>::fail(
            std::string("Cannot resume from state ") + session_state_str(m_session_state)
            + "; an active session handshake is required first",
            ResultStatus::INVALID_SESSION
        );
    }
    if (!session_id.empty() && session_id != m_active_session_id) {
        return Result<void>::fail(
            "Session ID mismatch on resume",
            ResultStatus::INVALID_SESSION
        );
    }
    if (!m_backend || m_backend->capabilities().empty() || !m_backend->has(BackendCapability::PointerMove)) {
        m_enabled = false;
        return Result<void>::fail(
            "Backend is not ready or lacks required permissions",
            ResultStatus::PERMISSION_DENIED
        );
    }

    auto rel = release_all_locked();
    if (rel.is_error()) {
        m_enabled = false;
        return Result<void>::fail(
            "Cannot resume because release_all failed: " + rel.error().message,
            ResultStatus::BACKEND_FAILURE
        );
    }

    m_is_dragging   = false;
    reset_safety_state();
    m_enabled       = true;
    m_session_state = SessionState::SESSION_ACTIVE;
    return Result<void>::ok();
}

Result<void> InputRouter::pause_session(const std::string& session_id) {
    std::lock_guard<std::mutex> lock(m_mutex);

    if (!session_id.empty() && !m_active_session_id.empty() && session_id != m_active_session_id) {
        return Result<void>::fail("Session ID mismatch on pause", ResultStatus::INVALID_SESSION);
    }

    auto rel = release_all_locked();
    m_is_dragging = false;
    m_enabled     = false;
    reset_safety_state();

    if (m_session_state == SessionState::SESSION_ACTIVE) {
        m_session_state = SessionState::SESSION_READY_PAUSED;
    }
    return rel;
}

Result<void> InputRouter::on_disconnect(const std::string& session_id) {
    std::lock_guard<std::mutex> lock(m_mutex);

    if (!session_id.empty()) {
        m_invalidated_sessions.insert(session_id);
    }
    if (!m_active_session_id.empty()) {
        m_invalidated_sessions.insert(m_active_session_id);
        m_active_session_id.clear();
    }

    auto rel = release_all_locked();
    m_is_dragging = false;
    m_enabled     = false;
    reset_safety_state();
    m_command_timestamps.clear();

    if (!m_emergency_stopped && m_session_state != SessionState::STOPPED) {
        m_session_state = SessionState::DISCONNECTED;
    }
    return rel;
}

Result<void> InputRouter::on_watchdog_timeout(const std::string& session_id) {
    std::lock_guard<std::mutex> lock(m_mutex);

    if (!session_id.empty()) {
        m_invalidated_sessions.insert(session_id);
    }
    if (!m_active_session_id.empty()) {
        m_invalidated_sessions.insert(m_active_session_id);
        m_active_session_id.clear();
    }

    auto rel = release_all_locked();
    m_is_dragging = false;
    m_enabled     = false;
    reset_safety_state();
    m_command_timestamps.clear();

    if (!m_emergency_stopped && m_session_state != SessionState::STOPPED) {
        m_session_state = SessionState::WATCHDOG_TRIGGERED;
    }
    return rel;
}

Result<void> InputRouter::emergency_stop(const std::string& reason) {
    std::lock_guard<std::mutex> lock(m_mutex);

    if (!m_active_session_id.empty()) {
        m_invalidated_sessions.insert(m_active_session_id);
        m_active_session_id.clear();
    }
    m_emergency_stopped     = true;
    m_emergency_stop_reason = reason.empty() ? "Emergency stop triggered" : reason;
    m_enabled               = false;
    m_is_dragging           = false;
    m_session_state         = SessionState::STOPPED;
    m_command_timestamps.clear();
    reset_safety_state();
    std::cerr << "[InputRouter] EMERGENCY STOP: " << m_emergency_stop_reason << "\n";
    return release_all_locked();
}

std::string InputRouter::emergency_stop_reason() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_emergency_stop_reason;
}

void InputRouter::set_pause_hotkey_registered(bool registered) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_pause_hotkey_registered = registered;
}

EmergencyHotkeyAction InputRouter::poll_emergency_hotkey() {
    EmergencyHotkeyAction act = EmergencyHotkeyAction::None;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        if (!m_backend) return EmergencyHotkeyAction::None;
        act = m_backend->poll_emergency_hotkey();
        // Both the IPC thread and the main loop poll. A single physical
        // chord must never pause here and immediately resume via WM_HOTKEY.
        if (m_pause_hotkey_registered && act == EmergencyHotkeyAction::TogglePause) {
            return EmergencyHotkeyAction::None;
        }
    }
    if (act == EmergencyHotkeyAction::EmergencyStop) {
        emergency_stop("Native hardware emergency hotkey (Ctrl+Shift+Q)");
    } else if (act == EmergencyHotkeyAction::TogglePause) {
        if (session_state() == SessionState::SESSION_ACTIVE) {
            pause_session();
        } else if (session_state() == SessionState::SESSION_READY_PAUSED) {
            resume_session();
        }
    }
    return act;
}

Result<void> InputRouter::shutdown() {
    std::lock_guard<std::mutex> lock(m_mutex);

    if (!m_active_session_id.empty()) {
        m_invalidated_sessions.insert(m_active_session_id);
        m_active_session_id.clear();
    }
    m_enabled       = false;
    m_is_dragging   = false;
    m_session_state = SessionState::STOPPED;
    reset_safety_state();

    auto rel = release_all_locked();
    if (m_backend) {
        auto sh = m_backend->shutdown();
        if (sh.is_error() && rel.is_ok()) {
            return sh;
        }
    }
    return rel;
}

Result<void> InputRouter::release_all() {
    std::lock_guard<std::mutex> lock(m_mutex);
    return release_all_locked();
}

Result<void> InputRouter::release_all_locked() noexcept {
    if (!m_backend) {
        m_held_buttons.clear();
        m_held_keys.clear();
        m_is_dragging = false;
        return Result<void>::ok();
    }

    // Delegate release of all held buttons and keys to the authoritative backend
    // and only clear router-level tracking if the backend confirms release succeeded (§4).
    auto rel = m_backend->release_all();
    if (rel.is_ok()) {
        m_held_buttons.clear();
        m_held_keys.clear();
        m_is_dragging = false;
    }
    return rel;
}

// ─────────────────────────────────────────────────────────────────────────────
// Common Native Validation Boundary (§6)
// ─────────────────────────────────────────────────────────────────────────────

bool InputRouter::is_valid_display_locked(const std::string& display_id) {
    if (display_id == "primary" || display_id == "virtual") {
        return true;
    }
    if (display_id.empty() || !m_backend) {
        return false;
    }
    auto disp = m_backend->displays();
    if (disp.is_error()) {
        return false;
    }
    for (const auto& d : disp.value()) {
        if (d.id == display_id) {
            return true;
        }
    }
    return false;
}

Result<void> InputRouter::validate_common_locked(
    const std::string& session_id,
    BackendCapability required_cap,
    bool count_rate_limit
) {
    if (m_emergency_stopped || m_session_state == SessionState::STOPPED) {
        return Result<void>::fail("Engine is stopped", ResultStatus::EMERGENCY_STOPPED);
    }

    if (!session_id.empty()) {
        if (m_invalidated_sessions.count(session_id) > 0) {
            return Result<void>::fail("Session ID has been invalidated", ResultStatus::INVALID_SESSION);
        }
        if (m_active_session_id.empty() || session_id != m_active_session_id) {
            return Result<void>::fail("Session ID does not match active session", ResultStatus::INVALID_SESSION);
        }
    } else if (m_session_state == SessionState::DISCONNECTED ||
               m_session_state == SessionState::WATCHDOG_TRIGGERED) {
        return Result<void>::fail("Session is disconnected or timed out", ResultStatus::INVALID_SESSION);
    }

    if (!m_enabled || m_session_state != SessionState::SESSION_ACTIVE) {
        return Result<void>::fail(
            std::string("Input is paused (state=") + session_state_str(m_session_state) + ")",
            ResultStatus::PAUSED
        );
    }

    if (!m_backend) {
        return Result<void>::fail("No input backend available", ResultStatus::PERMISSION_DENIED);
    }

    auto caps = m_backend->capabilities();
    if (caps.empty()) {
        return Result<void>::fail("Backend has no granted capabilities (permission denied)", ResultStatus::PERMISSION_DENIED);
    }

    bool has_cap = false;
    for (BackendCapability c : caps) {
        if (c == required_cap) {
            has_cap = true;
            break;
        }
    }
    if (!has_cap) {
        return Result<void>::fail(
            std::string("Unsupported capability: ") + capability_name(required_cap),
            ResultStatus::UNSUPPORTED_CAPABILITY
        );
    }

    if (count_rate_limit && m_max_events_per_sec > 0) {
        const int64_t now = current_time_ms();
        while (!m_command_timestamps.empty() && (now - m_command_timestamps.front()) >= 1000) {
            m_command_timestamps.pop_front();
        }
        if (m_command_timestamps.size() >= m_max_events_per_sec) {
            return Result<void>::fail("Input command rate limit exceeded", ResultStatus::RATE_LIMITED);
        }
        m_command_timestamps.push_back(now);
    }

    return Result<void>::ok();
}

// ─────────────────────────────────────────────────────────────────────────────
// Versioned IPC Routing (§5, §6)
// ─────────────────────────────────────────────────────────────────────────────

Result<void> InputRouter::route_move(const PointerTarget& target, const std::string& session_id) {
    std::lock_guard<std::mutex> lock(m_mutex);

    auto valid = validate_common_locked(session_id, BackendCapability::PointerMove);
    if (valid.is_error()) return valid;

    if (!std::isfinite(target.normalized_x) || !std::isfinite(target.normalized_y) ||
        target.normalized_x < 0.0 || target.normalized_x > 1.0 ||
        target.normalized_y < 0.0 || target.normalized_y > 1.0) {
        return Result<void>::fail(
            "Pointer coordinates must be finite numbers in [0.0, 1.0]",
            ResultStatus::INVALID_REQUEST
        );
    }

    const std::string disp_id = target.display_id.empty() ? "primary" : target.display_id;
    if (!is_valid_display_locked(disp_id)) {
        return Result<void>::fail(
            "Unknown display_id '" + disp_id + "'",
            ResultStatus::INVALID_REQUEST
        );
    }

    auto res = m_backend->move_to({disp_id, target.normalized_x, target.normalized_y});
    if (res.is_error()) {
        return Result<void>::fail(res.error().message, res.status());
    }
    return Result<void>::ok();
}

Result<void> InputRouter::route_move_by(double dx, double dy, const std::string& session_id) {
    std::lock_guard<std::mutex> lock(m_mutex);

    auto valid = validate_common_locked(session_id, BackendCapability::PointerMove);
    if (valid.is_error()) return valid;

    if (!std::isfinite(dx) || !std::isfinite(dy)) {
        return Result<void>::fail("Relative movement deltas must be finite", ResultStatus::INVALID_REQUEST);
    }

    auto res = m_backend->move_by(dx, dy);
    if (res.is_error()) {
        return Result<void>::fail(res.error().message, res.status());
    }
    return Result<void>::ok();
}

Result<void> InputRouter::route_button(MouseButton btn, bool down, const std::string& session_id) {
    std::lock_guard<std::mutex> lock(m_mutex);

    BackendCapability cap = BackendCapability::LeftButton;
    switch (btn) {
        case MouseButton::Left:   cap = BackendCapability::LeftButton;   break;
        case MouseButton::Right:  cap = BackendCapability::RightButton;  break;
        case MouseButton::Middle: cap = BackendCapability::MiddleButton; break;
        default:
            return Result<void>::fail("Unsupported mouse button", ResultStatus::INVALID_REQUEST);
    }

    auto valid = validate_common_locked(session_id, cap);
    if (valid.is_error()) return valid;

    auto res = m_backend->set_button(btn, down);
    if (res.is_error()) {
        return Result<void>::fail(res.error().message, res.status());
    }

    auto it = std::find(m_held_buttons.begin(), m_held_buttons.end(), btn);
    if (down) {
        if (it == m_held_buttons.end()) {
            m_held_buttons.push_back(btn);
        }
    } else {
        if (it != m_held_buttons.end()) {
            m_held_buttons.erase(it);
        }
    }
    return Result<void>::ok();
}

Result<void> InputRouter::route_scroll(double horizontal, double vertical, const std::string& session_id) {
    std::lock_guard<std::mutex> lock(m_mutex);

    if (!std::isfinite(horizontal) || !std::isfinite(vertical)) {
        return Result<void>::fail("Scroll values must be finite numbers", ResultStatus::INVALID_REQUEST);
    }
    if (std::abs(horizontal) > MAX_SCROLL_MAGNITUDE || std::abs(vertical) > MAX_SCROLL_MAGNITUDE) {
        return Result<void>::fail("Scroll magnitude exceeds [-10.0, 10.0] bounds", ResultStatus::INVALID_REQUEST);
    }

    BackendCapability cap = (horizontal != 0.0 && vertical == 0.0)
        ? BackendCapability::HorizontalScroll
        : BackendCapability::VerticalScroll;

    auto valid = validate_common_locked(session_id, cap);
    if (valid.is_error()) return valid;

    if (horizontal != 0.0 && !m_backend->has(BackendCapability::HorizontalScroll)) {
        return Result<void>::fail("HorizontalScroll capability not supported", ResultStatus::UNSUPPORTED_CAPABILITY);
    }
    if (vertical != 0.0 && !m_backend->has(BackendCapability::VerticalScroll)) {
        return Result<void>::fail("VerticalScroll capability not supported", ResultStatus::UNSUPPORTED_CAPABILITY);
    }

    auto res = m_backend->scroll(horizontal, vertical);
    if (res.is_error()) {
        return Result<void>::fail(res.error().message, res.status());
    }
    return Result<void>::ok();
}

Result<void> InputRouter::route_key(const KeyAction& action, const std::string& session_id) {
    std::lock_guard<std::mutex> lock(m_mutex);

    auto valid = validate_common_locked(session_id, BackendCapability::KeyboardInput);
    if (valid.is_error()) return valid;

    if (!is_valid_semantic_key(action.key)) {
        return Result<void>::fail("Invalid semantic key", ResultStatus::INVALID_REQUEST);
    }

    std::unordered_set<uint16_t> seen_mods;
    for (SemanticKey mod : action.modifiers) {
        if (!is_modifier_key(mod)) {
            return Result<void>::fail("Non-modifier key inside modifiers list", ResultStatus::INVALID_REQUEST);
        }
        if (!seen_mods.insert(static_cast<uint16_t>(mod)).second) {
            return Result<void>::fail("Duplicate modifier key in chord", ResultStatus::INVALID_REQUEST);
        }
    }

    auto res = m_backend->key_action(action);
    if (res.is_error()) {
        return Result<void>::fail(res.error().message, res.status());
    }

    if (!action.atomic_chord) {
        auto track_key = [&](SemanticKey k, bool is_down) {
            auto it = std::find(m_held_keys.begin(), m_held_keys.end(), k);
            if (is_down) {
                if (it == m_held_keys.end()) m_held_keys.push_back(k);
            } else {
                if (it != m_held_keys.end()) m_held_keys.erase(it);
            }
        };
        for (SemanticKey mod : action.modifiers) {
            track_key(mod, action.down);
        }
        track_key(action.key, action.down);
    }

    return Result<void>::ok();
}

Result<void> InputRouter::route_release_all(const std::string& session_id) {
    std::lock_guard<std::mutex> lock(m_mutex);

    if (!session_id.empty() && !m_active_session_id.empty() && session_id != m_active_session_id) {
        return Result<void>::fail("Session ID mismatch on release_all", ResultStatus::INVALID_SESSION);
    }

    return release_all_locked();
}

// ─────────────────────────────────────────────────────────────────────────────
// Queries & Telemetry
// ─────────────────────────────────────────────────────────────────────────────

bool InputRouter::backend_ready() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_backend) return false;
    return m_backend->has(BackendCapability::PointerMove);
}

std::string InputRouter::backend_name() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_backend_name;
}

std::string InputRouter::backend_reason() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_backend_reason;
}

BackendCapabilities InputRouter::capabilities() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_backend) return {};
    return m_backend->capabilities();
}

Result<std::vector<DisplayInfo>> InputRouter::displays() {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_backend) {
        return Result<std::vector<DisplayInfo>>::fail("No input backend", ResultStatus::PERMISSION_DENIED);
    }
    return m_backend->displays();
}

Result<CursorTelemetry> InputRouter::query_cursor() {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_backend) {
        return Result<CursorTelemetry>::fail("No input backend", ResultStatus::PERMISSION_DENIED);
    }
    return m_backend->query_cursor_telemetry();
}

std::size_t InputRouter::held_buttons_count() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_held_buttons.size();
}

std::size_t InputRouter::held_keys_count() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_held_keys.size();
}

// ─────────────────────────────────────────────────────────────────────────────
// Legacy / Direct Enable Interface
// ─────────────────────────────────────────────────────────────────────────────


bool InputRouter::is_enabled() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_enabled && m_session_state == SessionState::SESSION_ACTIVE;
}

RouterState InputRouter::get_state() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_state;
}

void InputRouter::set_sensitivity(float sensitivity) {
    if (!std::isfinite(sensitivity)) return;
    std::lock_guard<std::mutex> lock(m_mutex);
    m_sensitivity = std::clamp(sensitivity, 0.1f, 5.0f);
}

void InputRouter::set_rate_limit(std::size_t max_events_per_second) {
    std::lock_guard<std::mutex> lock(m_mutex);
    m_max_events_per_sec = max_events_per_second;
}

void InputRouter::set_enabled(bool enabled) {
    std::lock_guard<std::mutex> lock(m_mutex);

    if (!m_backend) {
        m_enabled = false;
        return;
    }

    if (enabled) {
        if (m_emergency_stopped || m_session_state == SessionState::STOPPED ||
            m_session_state == SessionState::DISCONNECTED ||
            m_session_state == SessionState::WATCHDOG_TRIGGERED) {
            std::cerr << "[InputRouter] Refusing set_enabled(true) in state "
                      << session_state_str(m_session_state) << "\n";
            m_enabled = false;
            return;
        }
        if (!m_backend->has(BackendCapability::PointerMove)) {
            m_enabled = false;
            return;
        }
        auto r1 = release_all_locked();
        if (r1.is_error()) {
            std::cerr << "[InputRouter] Cannot resume: " << r1.error().message << "\n";
            m_enabled = false;
            return;
        }
        m_is_dragging   = false;
        reset_safety_state();
        m_enabled       = true;
        m_session_state = SessionState::SESSION_ACTIVE;
        return;
    }

    release_all_locked();
    m_is_dragging = false;
    m_enabled     = false;
    if (m_session_state == SessionState::SESSION_ACTIVE) {
        m_session_state = SessionState::SESSION_READY_PAUSED;
    }
    reset_safety_state();
}

void InputRouter::reset_safety_state() {
    m_state                = RouterState::INACTIVE;
    m_is_tracking          = false;
    m_baseline_hand_x      = 0.0;
    m_baseline_hand_y      = 0.0;
    m_baseline_cursor_nx   = 0.0;
    m_baseline_cursor_ny   = 0.0;
    m_dwell                = DwellState{};
    m_last_non_none        = GestureType::NONE;
    m_hysteresis_gate_open = true;
    m_last_y               = -1.0f;
    m_last_x               = 0.0f;
    m_peace_hold_start     = 0;
    m_peace_rearm_required = false;
    m_session_start_ms     = 0;
    m_session_warned       = false;
    m_smoother->reset();
}

void InputRouter::set_custom_gesture_handler(
    std::function<void(const gesture::GestureEvent&)> handler)
{
    std::lock_guard<std::mutex> lock(m_mutex);
    m_custom_handler = std::move(handler);
}

// ─────────────────────────────────────────────────────────────────────────────
// Legacy GestureEvent Route
// ─────────────────────────────────────────────────────────────────────────────

void InputRouter::route(const GestureEvent& event) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_enabled || m_session_state != SessionState::SESSION_ACTIVE || !m_backend) return;

    if (m_state != RouterState::INACTIVE) {
        if (m_session_start_ms == 0) {
            m_session_start_ms = current_time_ms();
        } else if (!m_session_warned
                   && current_time_ms() - m_session_start_ms >= SESSION_WARN_MS) {
            m_session_warned = true;
            std::cout << "[InputRouter] WARNING: 10 minutes of active use. "
                      << "Consider resting your arm.\n";
        }
    }

    GestureType after_confidence = apply_confidence_guard(event);
    if (!std::isfinite(event.cursor_x) || !std::isfinite(event.cursor_y)
        || event.cursor_x < 0.0f || event.cursor_x > 1.0f
        || event.cursor_y < 0.0f || event.cursor_y > 1.0f
        || event.timestamp_ms <= 0) {
        after_confidence = GestureType::NONE;
    }

    const GestureType after_dwell = apply_dwell(after_confidence);
    const GestureType stable      = apply_hysteresis(after_dwell);
    if (stable != GestureType::PEACE_SIGN) {
        m_peace_hold_start     = 0;
        m_peace_rearm_required = false;
    }
    process_state_machine(stable, event);
}

// ─────────────────────────────────────────────────────────────────────────────
// Safety Engine — Layer 1: Confidence Guard
// ─────────────────────────────────────────────────────────────────────────────

GestureType InputRouter::apply_confidence_guard(const GestureEvent& event) {
    const float confidence = event.confidence;
    if (!std::isfinite(confidence)
        || confidence < CONFIDENCE_THRESHOLD
        || confidence > 1.0f) {
        return GestureType::NONE;
    }

    switch (event.type) {
        case GestureType::NONE:
        case GestureType::POINT:
        case GestureType::PINCH:
        case GestureType::OPEN_PALM:
        case GestureType::INDEX_CLICK:
        case GestureType::MIDDLE_CLICK:
        case GestureType::TWO_FINGER_TAP:
        case GestureType::TWO_FINGER_SWIPE:
        case GestureType::THREE_FINGER_SWIPE:
        case GestureType::FIST:
        case GestureType::PEACE_SIGN:
        case GestureType::THUMBS_UP:
        case GestureType::THUMBS_DOWN:
        case GestureType::CUSTOM_1:
        case GestureType::CUSTOM_2:
        case GestureType::CUSTOM_3:
            return event.type;
        default:
            return GestureType::NONE;
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Safety Engine — Layer 2: Dwell Timer
// ─────────────────────────────────────────────────────────────────────────────

GestureType InputRouter::apply_dwell(GestureType incoming) {
    if (incoming == m_dwell.current_gesture) {
        if (m_dwell.consecutive_count < DwellState::REQUIRED_FRAMES) {
            ++m_dwell.consecutive_count;
        }
    } else {
        m_dwell.current_gesture   = incoming;
        m_dwell.consecutive_count = 1;
    }
    return (m_dwell.consecutive_count >= DwellState::REQUIRED_FRAMES)
        ? m_dwell.current_gesture
        : GestureType::NONE;
}

// ─────────────────────────────────────────────────────────────────────────────
// Safety Engine — Layer 3: Hysteresis
// ─────────────────────────────────────────────────────────────────────────────

GestureType InputRouter::apply_hysteresis(GestureType incoming) {
    if (incoming == GestureType::NONE) {
        m_hysteresis_gate_open = true;
        m_last_non_none        = GestureType::NONE;
        return GestureType::NONE;
    }

    if (incoming != m_last_non_none) {
        if (!m_hysteresis_gate_open) return GestureType::NONE;
        m_last_non_none        = incoming;
        m_hysteresis_gate_open = false;
    }
    return incoming;
}

// ─────────────────────────────────────────────────────────────────────────────
// Safety Engine — Layer 4: Click Cooldown
// ─────────────────────────────────────────────────────────────────────────────

bool InputRouter::can_click_now() {
    const int64_t now = current_time_ms();
    if (m_has_clicked && now - m_last_click_time < CLICK_COOLDOWN_MS) return false;
    m_last_click_time = now;
    m_has_clicked     = true;
    return true;
}

// ─────────────────────────────────────────────────────────────────────────────
// State Machine Dispatch
// ─────────────────────────────────────────────────────────────────────────────

void InputRouter::process_state_machine(GestureType stable, const GestureEvent& raw) {
    switch (m_state) {

    case RouterState::INACTIVE:
        if (stable == GestureType::PEACE_SIGN) {
            handle_peace_sign(raw);
        } else {
            m_peace_hold_start = 0;
        }
        break;

    case RouterState::ACTIVE:
        if (stable == GestureType::PEACE_SIGN) {
            handle_peace_sign(raw);
        } else if (stable == GestureType::POINT || stable == GestureType::PINCH) {
            m_is_tracking = false;
            m_smoother->reset();
            m_state = RouterState::TRACKING;
            handle_cursor_move(raw);
        } else if (stable == GestureType::FIST) {
            m_state = RouterState::CLUTCH_RELEASED;
            std::cout << "[InputRouter] State: CLUTCH_RELEASED\n";
        } else if (stable == GestureType::NONE) {
            m_session_start_ms = 0;
        }
        break;

    case RouterState::TRACKING:
        if (stable == GestureType::PEACE_SIGN) {
            handle_peace_sign(raw);
        } else if (stable == GestureType::POINT) {
            handle_cursor_move(raw);
        } else if (stable == GestureType::PINCH) {
            handle_cursor_move(raw);
            if (!m_is_dragging && can_click_now()) {
                auto r = m_backend->set_button(MouseButton::Left, true);
                if (r.is_ok()) {
                    if (std::find(m_held_buttons.begin(), m_held_buttons.end(), MouseButton::Left) == m_held_buttons.end()) {
                        m_held_buttons.push_back(MouseButton::Left);
                    }
                    m_is_dragging = true;
                    m_state       = RouterState::CLICKING;
                    std::cout << "[InputRouter] State: CLICKING (drag start)\n";
                }
            } else if (m_is_dragging) {
                m_state = RouterState::CLICKING;
            }
        } else if (stable == GestureType::INDEX_CLICK) {
            if (can_click_now()) {
                m_backend->set_button(MouseButton::Left, true);
                m_backend->set_button(MouseButton::Left, false);
            }
        } else if (stable == GestureType::MIDDLE_CLICK) {
            if (can_click_now()) {
                m_backend->set_button(MouseButton::Middle, true);
                m_backend->set_button(MouseButton::Middle, false);
            }
        } else if (stable == GestureType::TWO_FINGER_TAP) {
            if (can_click_now()) {
                m_backend->set_button(MouseButton::Right, true);
                m_backend->set_button(MouseButton::Right, false);
            }
        } else if (stable == GestureType::TWO_FINGER_SWIPE) {
            m_last_y = -1.0f;
            m_state  = RouterState::SCROLLING;
            handle_scroll(raw);
        } else if (stable == GestureType::FIST) {
            handle_fist();
            m_state = RouterState::CLUTCH_RELEASED;
        } else if (stable == GestureType::THUMBS_UP) {
            if (can_click_now())
                m_backend->key_action({SemanticKey::VolumeUp, {}, true, true});
        } else if (stable == GestureType::THUMBS_DOWN) {
            if (can_click_now())
                m_backend->key_action({SemanticKey::VolumeDown, {}, true, true});
        } else if (stable == GestureType::THREE_FINGER_SWIPE) {
            if (can_click_now()) {
                SemanticKey action = (raw.cursor_x > 0.5f)
                    ? SemanticKey::VirtualDesktopNext
                    : SemanticKey::VirtualDesktopPrev;
                m_backend->key_action({action, {}, true, true});
            }
        } else if (stable == GestureType::NONE) {
            m_is_tracking = false;
            m_smoother->reset();
            m_state = RouterState::ACTIVE;
            std::cout << "[InputRouter] State: ACTIVE (hand lost)\n";
        }
        break;

    case RouterState::CLICKING:
        if (stable == GestureType::PEACE_SIGN) {
            if (m_is_dragging) {
                auto r = m_backend->set_button(MouseButton::Left, false);
                if (r.is_error()) break;
                m_held_buttons.erase(std::remove(m_held_buttons.begin(), m_held_buttons.end(), MouseButton::Left), m_held_buttons.end());
                m_is_dragging = false;
            }
            handle_peace_sign(raw);
        } else if (stable == GestureType::PINCH) {
            handle_cursor_move(raw);
        } else if (stable == GestureType::OPEN_PALM || stable == GestureType::NONE) {
            if (m_is_dragging) {
                auto r = m_backend->set_button(MouseButton::Left, false);
                if (r.is_error()) break;
                m_held_buttons.erase(std::remove(m_held_buttons.begin(), m_held_buttons.end(), MouseButton::Left), m_held_buttons.end());
                m_is_dragging = false;
                std::cout << "[InputRouter] Drag released.\n";
            }
            m_is_tracking = false;
            m_smoother->reset();
            m_state = RouterState::TRACKING;
            std::cout << "[InputRouter] State: TRACKING (drag end)\n";
        } else if (stable == GestureType::FIST) {
            if (m_is_dragging) {
                auto r = m_backend->set_button(MouseButton::Left, false);
                if (r.is_error()) break;
                m_held_buttons.erase(std::remove(m_held_buttons.begin(), m_held_buttons.end(), MouseButton::Left), m_held_buttons.end());
                m_is_dragging = false;
            }
            handle_fist();
            m_state = RouterState::CLUTCH_RELEASED;
        }
        break;

    case RouterState::SCROLLING:
        if (stable == GestureType::TWO_FINGER_SWIPE) {
            handle_scroll(raw);
        } else if (stable != GestureType::NONE) {
            m_last_y = -1.0f;
            m_state  = RouterState::TRACKING;
            std::cout << "[InputRouter] State: TRACKING (scroll end)\n";
            process_state_machine(stable, raw);
        } else {
            m_last_y = -1.0f;
            m_state  = RouterState::ACTIVE;
        }
        break;

    case RouterState::CLUTCH_RELEASED:
        if (stable == GestureType::PEACE_SIGN) {
            handle_peace_sign(raw);
        } else if (stable == GestureType::POINT || stable == GestureType::PINCH) {
            m_is_tracking = false;
            m_smoother->reset();
            m_state = RouterState::TRACKING;
            std::cout << "[InputRouter] State: TRACKING (clutch re-engaged)\n";
            handle_cursor_move(raw);
        } else if (stable == GestureType::NONE) {
            m_state = RouterState::ACTIVE;
            std::cout << "[InputRouter] State: ACTIVE (clutch, hand lost)\n";
        }
        break;
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Action Handlers
// ─────────────────────────────────────────────────────────────────────────────

void InputRouter::handle_cursor_move(const GestureEvent& event) {
    double smooth_x, smooth_y;
    m_smoother->filter(event.cursor_x, event.cursor_y,
                       smooth_x, smooth_y, event.timestamp_ms);

    if (!m_is_tracking) {
        m_baseline_hand_x = smooth_x;
        m_baseline_hand_y = smooth_y;

        auto cur = m_backend->get_cursor_position();
        if (cur.is_error()) {
            return;
        }
        m_baseline_cursor_nx = cur.value().normalized_x;
        m_baseline_cursor_ny = cur.value().normalized_y;

        auto disp = m_backend->displays();
        if (disp.is_ok() && !disp.value().empty()) {
            m_screen_w = disp.value().front().width;
            m_screen_h = disp.value().front().height;
        }

        m_is_tracking = true;
        return;
    }

    double delta_x = smooth_x - m_baseline_hand_x;
    double delta_y = smooth_y - m_baseline_hand_y;

    double target_nx = m_baseline_cursor_nx + delta_x * m_sensitivity * 2.0;
    double target_ny = m_baseline_cursor_ny + delta_y * m_sensitivity * 2.0;

    target_nx = std::clamp(target_nx, 0.0, 1.0);
    target_ny = std::clamp(target_ny, 0.0, 1.0);

    m_backend->move_to({"primary", target_nx, target_ny});
}

void InputRouter::handle_scroll(const GestureEvent& event) {
    if (m_last_y < 0.0f) {
        m_last_x = event.cursor_x;
        m_last_y = event.cursor_y;
        return;
    }

    float dy = event.cursor_y - m_last_y;
    if (std::fabs(dy) > 0.005f) {
        double scroll_v = std::clamp(-static_cast<double>(dy) * 10.0, -3.0, 3.0);
        if (scroll_v != 0.0) m_backend->scroll(0.0, scroll_v);
    }

    m_last_x = event.cursor_x;
    m_last_y = event.cursor_y;
}

void InputRouter::handle_peace_sign(const GestureEvent& event) {
    if (m_peace_rearm_required) return;

    if (m_peace_hold_start == 0 || event.timestamp_ms <= m_peace_hold_start) {
        m_peace_hold_start = event.timestamp_ms;
        return;
    }

    const int64_t held_ms = event.timestamp_ms - m_peace_hold_start;

    if (m_state == RouterState::INACTIVE && held_ms >= ACTIVATE_HOLD_MS) {
        m_state                = RouterState::ACTIVE;
        m_peace_hold_start     = 0;
        m_peace_rearm_required = true;
        m_session_start_ms     = current_time_ms();
        m_session_warned       = false;
        std::cout << "[InputRouter] State: ACTIVE (PEACE_SIGN activated after "
                  << held_ms << "ms hold)\n";

    } else if (m_state != RouterState::INACTIVE && held_ms >= DEACTIVATE_HOLD_MS) {
        if (m_is_dragging) {
            auto r = m_backend->set_button(MouseButton::Left, false);
            if (r.is_error()) return;
            m_held_buttons.erase(std::remove(m_held_buttons.begin(), m_held_buttons.end(), MouseButton::Left), m_held_buttons.end());
            m_is_dragging = false;
        }
        m_state                = RouterState::INACTIVE;
        m_peace_hold_start     = 0;
        m_peace_rearm_required = true;
        m_is_tracking          = false;
        m_smoother->reset();
        m_session_start_ms     = 0;
        m_session_warned       = false;
        std::cout << "[InputRouter] State: INACTIVE (PEACE_SIGN deactivated)\n";
    }
}

void InputRouter::handle_fist() {
    if (m_is_dragging) {
        auto r = m_backend->set_button(MouseButton::Left, false);
        if (r.is_error()) return;
        m_held_buttons.erase(std::remove(m_held_buttons.begin(), m_held_buttons.end(), MouseButton::Left), m_held_buttons.end());
        m_is_dragging = false;
    }
    m_is_tracking = false;
    m_smoother->reset();
    std::cout << "[InputRouter] State: CLUTCH_RELEASED (FIST)\n";
}

// ─────────────────────────────────────────────────────────────────────────────
// Helpers
// ─────────────────────────────────────────────────────────────────────────────

int64_t InputRouter::current_time_ms() const {
    using namespace std::chrono;
    return duration_cast<milliseconds>(
        steady_clock::now().time_since_epoch()
    ).count();
}

} // namespace pipeline
} // namespace gestureflow
