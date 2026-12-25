/**
 * @file InputRouter.hpp
 * @brief Routes gesture events and versioned IPC commands to the native OS backend.
 *
 * Owns the authoritative native input safety state machine (SessionState),
 * central held-button/key tracking, common validation boundary, rate limiting,
 * and structured backend error propagation.
 */

#pragma once

#include "gesture/GestureEvent.hpp"
#include "platform/IInputBackend.hpp"
#include "utils/SmoothingFilter.hpp"

#include <chrono>
#include <cstdint>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_set>
#include <vector>

namespace gestureflow {
namespace pipeline {

enum class RouterState : uint8_t {
    INACTIVE,
    ACTIVE,
    TRACKING,
    CLICKING,
    SCROLLING,
    CLUTCH_RELEASED,
};

/// Authoritative native session & safety state machine (Phase 2.1 §3)
enum class SessionState : uint8_t {
    STOPPED = 0,
    WAITING_FOR_SESSION,
    SESSION_READY_PAUSED,
    SESSION_ACTIVE,
    DISCONNECTED,
    WATCHDOG_TRIGGERED,
    ERROR,
};

inline const char* session_state_str(SessionState s) noexcept {
    switch (s) {
        case SessionState::STOPPED:              return "STOPPED";
        case SessionState::WAITING_FOR_SESSION:  return "WAITING_FOR_SESSION";
        case SessionState::SESSION_READY_PAUSED: return "SESSION_READY_PAUSED";
        case SessionState::SESSION_ACTIVE:       return "SESSION_ACTIVE";
        case SessionState::DISCONNECTED:         return "DISCONNECTED";
        case SessionState::WATCHDOG_TRIGGERED:   return "WATCHDOG_TRIGGERED";
        case SessionState::ERROR:                return "ERROR";
        default:                                 return "ERROR";
    }
}

struct DwellState {
    gesture::GestureType current_gesture = gesture::GestureType::NONE;
    int consecutive_count = 0;
    static constexpr int REQUIRED_FRAMES = 3;
};

class InputRouter {
public:
    /// Construct with an externally-owned backend (used in tests with FakeBackend).
    explicit InputRouter(
        std::unique_ptr<platform::IInputBackend> backend,
        std::string backend_name = "Custom",
        std::string backend_reason = ""
    );

    /// Convenience constructor: creates the platform backend via BackendFactory.
    InputRouter();

    ~InputRouter();

    InputRouter(const InputRouter&)            = delete;
    InputRouter& operator=(const InputRouter&) = delete;
    InputRouter(InputRouter&&)                 = delete;
    InputRouter& operator=(InputRouter&&)      = delete;

    // ─── Legacy flat GestureEvent routing ─────────────────────────────────
    void route(const gesture::GestureEvent& event);

    // ─── Session & Safety State Machine (§3) ──────────────────────────────
    SessionState session_state() const;
    std::string  active_session_id() const;

    /// Establish a new session after handshake. Releases any old held state and
    /// leaves the session in SESSION_READY_PAUSED (non-injecting).
    platform::Result<void> begin_session(const std::string& session_id);

    /// Explicitly activate input for an established session.
    platform::Result<void> resume_session(const std::string& session_id = "");

    /// Explicitly pause input and release all held state.
    platform::Result<void> pause_session(const std::string& session_id = "");

    /// Handle client disconnect: disable input, release all held buttons/keys,
    /// invalidate session, and transition to DISCONNECTED.
    platform::Result<void> on_disconnect(const std::string& session_id = "");

    /// Handle heartbeat watchdog timeout: disable input, release all held buttons/keys,
    /// invalidate session, and transition to WATCHDOG_TRIGGERED.
    platform::Result<void> on_watchdog_timeout(const std::string& session_id = "");

    /// Trigger emergency stop: release all held input, record reason, and transition to STOPPED (D4).
    platform::Result<void> emergency_stop(const std::string& reason = "Emergency stop triggered");
    std::string emergency_stop_reason() const;

    /// A registered window hotkey owns pause. Polling remains the fallback.
    void set_pause_hotkey_registered(bool registered);

    /// Poll backend for native hardware emergency hotkey (Ctrl+Shift+Q / Ctrl+Shift+G) (D4).
    platform::EmergencyHotkeyAction poll_emergency_hotkey();

    /// Orderly shutdown: release all held input, shut down backend, transition to STOPPED.
    platform::Result<void> shutdown();

    /// Idempotent release of all held buttons and keys without re-enabling input.
    platform::Result<void> release_all();

    // ─── Versioned IPC validated routing (§5, §6) ─────────────────────────
    platform::Result<void> route_move(
        const platform::PointerTarget& target,
        const std::string& session_id = ""
    );
    platform::Result<void> route_move_by(
        double dx,
        double dy,
        const std::string& session_id = ""
    );
    platform::Result<void> route_button(
        platform::MouseButton btn,
        bool down,
        const std::string& session_id = ""
    );
    platform::Result<void> route_scroll(
        double horizontal,
        double vertical,
        const std::string& session_id = ""
    );
    platform::Result<void> route_key(
        const platform::KeyAction& action,
        const std::string& session_id = ""
    );
    platform::Result<void> route_release_all(const std::string& session_id = "");

    // ─── Queries & Telemetry (§5, §11, §12) ───────────────────────────────
    bool backend_ready() const;
    std::string backend_name() const;
    std::string backend_reason() const;
    platform::BackendCapabilities capabilities() const;
    platform::Result<std::vector<platform::DisplayInfo>> displays();
    platform::Result<platform::CursorTelemetry> query_cursor();

    std::size_t held_buttons_count() const;
    std::size_t held_keys_count() const;

    // ─── Configuration & legacy enable helpers ────────────────────────────
    void set_sensitivity(float sensitivity);
    void set_rate_limit(std::size_t max_events_per_second);
    void set_enabled(bool enabled);
    bool is_enabled() const;
    RouterState get_state() const;

    void set_custom_gesture_handler(
        std::function<void(const gesture::GestureEvent&)> handler
    );

private:
    platform::Result<void> validate_common_locked(
        const std::string& session_id,
        platform::BackendCapability required_cap,
        bool count_rate_limit = true
    );
    platform::Result<void> release_all_locked() noexcept;
    bool is_valid_display_locked(const std::string& display_id);
    void reset_safety_state();

    gesture::GestureType apply_confidence_guard(const gesture::GestureEvent& event);
    gesture::GestureType apply_dwell(gesture::GestureType incoming);
    gesture::GestureType apply_hysteresis(gesture::GestureType incoming);
    bool can_click_now();

    void handle_cursor_move(const gesture::GestureEvent& event);
    void handle_scroll(const gesture::GestureEvent& event);
    void handle_peace_sign(const gesture::GestureEvent& event);
    void handle_fist();
    void process_state_machine(gesture::GestureType stable, const gesture::GestureEvent& raw);
    int64_t current_time_ms() const;

    mutable std::mutex                        m_mutex;
    std::unique_ptr<platform::IInputBackend>  m_backend;
    std::string                               m_backend_name   = "Unknown";
    std::string                               m_backend_reason;
    std::unique_ptr<utils::SmoothingFilter>   m_smoother;
    std::function<void(const gesture::GestureEvent&)> m_custom_handler;

    float        m_sensitivity       = 1.0f;
    bool         m_pause_hotkey_registered = false;
    bool         m_enabled           = false;  // Starts paused/disabled (§3)
    bool         m_emergency_stopped = false;
    std::string  m_emergency_stop_reason;
    SessionState m_session_state     = SessionState::WAITING_FOR_SESSION;
    std::string  m_active_session_id;
    std::unordered_set<std::string> m_invalidated_sessions;

    // Central tracking of held inputs for deterministic release_all
    std::vector<platform::MouseButton> m_held_buttons;
    std::vector<platform::SemanticKey> m_held_keys;

    // Rate limiting window (timestamps in ms)
    std::deque<int64_t> m_command_timestamps;
    std::size_t         m_max_events_per_sec = 2000;

    RouterState m_state = RouterState::INACTIVE;

    static constexpr float   CONFIDENCE_THRESHOLD = 0.70f;
    static constexpr int64_t CLICK_COOLDOWN_MS    = 400;
    static constexpr double  MAX_SCROLL_MAGNITUDE = 10.0;
    DwellState m_dwell;
    int64_t    m_last_click_time = 0;
    bool       m_has_clicked     = false;

    gesture::GestureType m_last_non_none        = gesture::GestureType::NONE;
    bool                 m_hysteresis_gate_open = true;

    bool   m_is_tracking        = false;
    double m_baseline_hand_x    = 0.0;
    double m_baseline_hand_y    = 0.0;
    double m_baseline_cursor_nx = 0.0;
    double m_baseline_cursor_ny = 0.0;
    double m_screen_w           = 1920.0;
    double m_screen_h           = 1080.0;

    bool  m_is_dragging = false;
    float m_last_x      = 0.0f;
    float m_last_y      = -1.0f;

    static constexpr int64_t ACTIVATE_HOLD_MS   = 1000;
    static constexpr int64_t DEACTIVATE_HOLD_MS = 2000;
    int64_t m_peace_hold_start     = 0;
    bool    m_peace_rearm_required = false;

    static constexpr int64_t SESSION_WARN_MS = 600000;
    int64_t m_session_start_ms = 0;
    bool    m_session_warned   = false;
};

} // namespace pipeline
} // namespace gestureflow
