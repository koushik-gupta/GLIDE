/**
 * @file InputRouter.hpp
 * @brief Routes detected gesture events to the appropriate OS-level input action.
 *
 * Implements:
 *   - Phase 5: Air Mouse + Clutch model (FIST=release, POINT=engage)
 *   - Phase 6: Safety engine (confidence guard, dwell timer, hysteresis, cooldown)
 *   - Phase 6: Formal interaction state machine (INACTIVE/ACTIVE/TRACKING/CLICKING/SCROLLING/CLUTCH_RELEASED)
 *   - Phase 6: PEACE_SIGN hold timer (1s activate, 2s deactivate)
 *   - Phase 6: Session timer (log warning after 10min)
 */

#pragma once

#include "gesture/GestureEvent.hpp"
#include "input/MouseController.hpp"
#include "input/KeyboardController.hpp"
#include "utils/SmoothingFilter.hpp"
#include <memory>
#include <functional>
#include <cstdint>
#include <chrono>

namespace gestureflow {
namespace pipeline {

// ── Interaction State Machine States ─────────────────────────────────────────

enum class RouterState : uint8_t {
    INACTIVE,         ///< System idle. PEACE_SIGN (1s) → ACTIVE
    ACTIVE,           ///< Ready. POINT → TRACKING, FIST → CLUTCH_RELEASED
    TRACKING,         ///< Cursor follows hand delta. PINCH → CLICKING, FIST → CLUTCH_RELEASED
    CLICKING,         ///< Left button held. OPEN_PALM → TRACKING (mouse_up)
    SCROLLING,        ///< Scroll active. Other gesture → TRACKING
    CLUTCH_RELEASED,  ///< Cursor frozen. POINT → TRACKING (new baseline), NONE → ACTIVE
};

// ── Safety Engine Dwell State ─────────────────────────────────────────────────

struct DwellState {
    gesture::GestureType current_gesture = gesture::GestureType::NONE;
    int consecutive_count = 0;
    static constexpr int REQUIRED_FRAMES = 3;  ///< ~100ms at 30fps
};

/**
 * @class InputRouter
 * @brief Maps GestureEvents to OS input actions with full safety engine.
 *
 * Phase 5 + Phase 6 implementation.
 *
 * Usage:
 * @code
 *   InputRouter router;
 *   router.route(gesture_event);  // call every frame
 * @endcode
 */
class InputRouter {
public:
    InputRouter();
    ~InputRouter() = default;

    // Non-copyable, moveable
    InputRouter(const InputRouter&) = delete;
    InputRouter& operator=(const InputRouter&) = delete;
    InputRouter(InputRouter&&) = default;

    /**
     * @brief Process a single gesture event and dispatch OS input.
     *        Runs through the full safety engine pipeline.
     * @param event The gesture event received from the AI layer.
     */
    void route(const gesture::GestureEvent& event);

    /** @brief Set sensitivity multiplier [0.1, 5.0]. Default 1.0. */
    void set_sensitivity(float sensitivity);

    /** @brief Enable/disable the router (kill switch). */
    void set_enabled(bool enabled);

    bool is_enabled() const noexcept { return m_enabled; }

    /** @brief Get current state machine state (for status reporting). */
    RouterState get_state() const noexcept { return m_state; }

    /** @brief Register callback for unhandled/custom gestures. */
    void set_custom_gesture_handler(
        std::function<void(const gesture::GestureEvent&)> handler
    );

private:
    // ── Safety Engine Layers ──────────────────────────────────────────────────

    /** Layer 1: Drop events below confidence threshold. */
    gesture::GestureType apply_confidence_guard(const gesture::GestureEvent& event);

    /** Layer 2: Require ≥3 consecutive frames of same gesture. */
    gesture::GestureType apply_dwell(gesture::GestureType incoming);

    /** Layer 3: A→B requires A→NONE→B (prevents oscillation). */
    gesture::GestureType apply_hysteresis(gesture::GestureType incoming);

    /** Layer 4: Suppress click for 400ms after trigger. */
    bool can_click_now();

    // ── Action Handlers ───────────────────────────────────────────────────────

    /** Handle cursor movement via the clutch/relative model. */
    void handle_cursor_move(const gesture::GestureEvent& event);

    /** Handle scroll via Y-delta between frames. */
    void handle_scroll(const gesture::GestureEvent& event);

    /** Handle PEACE_SIGN hold timer: 1s=activate, 2s=deactivate. */
    void handle_peace_sign(const gesture::GestureEvent& event);

    /** Handle FIST: clutch release (freeze cursor). */
    void handle_fist();

    /** Handle state transitions based on stabilised gesture. */
    void process_state_machine(gesture::GestureType stable, const gesture::GestureEvent& raw);

    // ── Helpers ───────────────────────────────────────────────────────────────

    int64_t current_time_ms() const;

    // ── Components ───────────────────────────────────────────────────────────

    std::unique_ptr<input::MouseController>    m_mouse;
    std::unique_ptr<input::KeyboardController> m_keyboard;
    std::unique_ptr<utils::SmoothingFilter>    m_smoother;

    std::function<void(const gesture::GestureEvent&)> m_custom_handler;

    // ── Global flags ──────────────────────────────────────────────────────────

    float m_sensitivity = 1.0f;
    bool  m_enabled     = true;

    // ── State Machine ─────────────────────────────────────────────────────────

    RouterState m_state = RouterState::INACTIVE;

    // ── Safety Engine State ───────────────────────────────────────────────────

    static constexpr float   CONFIDENCE_THRESHOLD = 0.70f;
    static constexpr int64_t CLICK_COOLDOWN_MS    = 400;

    DwellState m_dwell;
    int64_t    m_last_click_time     = 0;

    // Hysteresis
    gesture::GestureType m_last_non_none = gesture::GestureType::NONE;
    bool                 m_hysteresis_gate_open = true;

    // ── Clutch Model State ────────────────────────────────────────────────────

    bool   m_is_tracking     = false;
    double m_baseline_hand_x = 0.0;
    double m_baseline_hand_y = 0.0;
    int    m_baseline_cursor_x = 0;
    int    m_baseline_cursor_y = 0;

    // ── Drag State ────────────────────────────────────────────────────────────

    bool  m_is_dragging = false;

    // ── Scroll State ─────────────────────────────────────────────────────────

    // BUG-001 FIX: -1.0f sentinel = no previous scroll frame
    float m_last_x = 0.0f;
    float m_last_y = -1.0f;

    // ── PEACE_SIGN Hold Timer ─────────────────────────────────────────────────

    static constexpr int64_t ACTIVATE_HOLD_MS   = 1000;
    static constexpr int64_t DEACTIVATE_HOLD_MS = 2000;

    int64_t m_peace_hold_start = 0;

    // ── Session Timer (Phase 6) ───────────────────────────────────────────────

    static constexpr int64_t SESSION_WARN_MS = 600000; // 10 minutes
    int64_t m_session_start_ms = 0;
    bool    m_session_warned   = false;
};

} // namespace pipeline
} // namespace gestureflow
