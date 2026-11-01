/**
 * @file InputRouter.hpp
 * @brief Routes detected gesture events to the appropriate OS-level input action.
 *
 * InputRouter now owns an IInputBackend rather than the Win32-specific
 * MouseController/KeyboardController. All OS-specific types have been removed.
 *
 * The 5-layer safety pipeline (confidence → dwell → hysteresis → state machine
 * → click cooldown) is preserved exactly.
 */

#pragma once

#include "gesture/GestureEvent.hpp"
#include "platform/IInputBackend.hpp"
#include "utils/SmoothingFilter.hpp"

#include <chrono>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>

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

struct DwellState {
    gesture::GestureType current_gesture = gesture::GestureType::NONE;
    int consecutive_count = 0;
    static constexpr int REQUIRED_FRAMES = 3;
};

class InputRouter {
public:
    /// Construct with an externally-owned backend (used in tests with FakeBackend).
    explicit InputRouter(std::unique_ptr<platform::IInputBackend> backend);

    /// Convenience constructor: creates the platform backend via BackendFactory.
    InputRouter();

    ~InputRouter();

    InputRouter(const InputRouter&)            = delete;
    InputRouter& operator=(const InputRouter&) = delete;
    InputRouter(InputRouter&&)                 = delete;
    InputRouter& operator=(InputRouter&&)      = delete;

    void route(const gesture::GestureEvent& event);

    // Versioned IPC direct-dispatch methods (called from main.cpp for new protocol)
    void route_move(const platform::PointerTarget& target);
    void route_button(platform::MouseButton btn, bool down);
    void route_scroll(double horizontal, double vertical);
    void route_key(const platform::KeyAction& action);

    void set_sensitivity(float sensitivity);
    void set_enabled(bool enabled);
    bool is_enabled() const;
    RouterState get_state() const;

    /// Returns true if the backend is functional (has at least PointerMove).
    bool backend_ready() const;

    void set_custom_gesture_handler(
        std::function<void(const gesture::GestureEvent&)> handler
    );

private:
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

    mutable std::mutex m_mutex;
    std::unique_ptr<platform::IInputBackend>  m_backend;
    std::unique_ptr<utils::SmoothingFilter>   m_smoother;
    std::function<void(const gesture::GestureEvent&)> m_custom_handler;

    float m_sensitivity = 1.0f;
    bool  m_enabled     = true;
    RouterState m_state = RouterState::INACTIVE;

    static constexpr float   CONFIDENCE_THRESHOLD = 0.70f;
    static constexpr int64_t CLICK_COOLDOWN_MS    = 400;
    DwellState m_dwell;
    int64_t    m_last_click_time = 0;
    bool       m_has_clicked     = false;

    gesture::GestureType m_last_non_none      = gesture::GestureType::NONE;
    bool                 m_hysteresis_gate_open = true;

    bool   m_is_tracking      = false;
    double m_baseline_hand_x  = 0.0;
    double m_baseline_hand_y  = 0.0;
    // Baseline cursor stored as normalized [0,1] coordinates (platform-neutral)
    double m_baseline_cursor_nx = 0.0;
    double m_baseline_cursor_ny = 0.0;
    // Screen dimensions in pixels (obtained from backend at baseline time)
    double m_screen_w = 1920.0;
    double m_screen_h = 1080.0;

    bool  m_is_dragging = false;
    float m_last_x      = 0.0f;
    float m_last_y      = -1.0f;

    static constexpr int64_t ACTIVATE_HOLD_MS   = 1000;
    static constexpr int64_t DEACTIVATE_HOLD_MS = 2000;
    int64_t m_peace_hold_start       = 0;
    bool    m_peace_rearm_required   = false;

    static constexpr int64_t SESSION_WARN_MS = 600000;
    int64_t m_session_start_ms  = 0;
    bool    m_session_warned    = false;
};

} // namespace pipeline
} // namespace gestureflow
