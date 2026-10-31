/**
 * @file InputRouter.cpp
 * @brief Routes gesture events to OS actions with full safety engine.
 *
 * Implements Phase 5 (Air Mouse Clutch Model) and Phase 6 (Safety Engine):
 *
 *  Safety Pipeline (executed in order for every event):
 *    1. CONFIDENCE GUARD  — drop if confidence < 0.70
 *    2. DWELL TIMER       — require ≥3 consecutive frames of same gesture
 *    3. HYSTERESIS        — A→B requires A→NONE→B
 *    4. STATE MACHINE     — dispatch based on current RouterState
 *    5. CLICK COOLDOWN    — suppress click for 400ms after last click
 *
 *  State Machine:
 *    INACTIVE        — PEACE_SIGN (1s hold) → ACTIVE
 *    ACTIVE          — POINT → TRACKING | FIST → CLUTCH_RELEASED
 *    TRACKING        — PINCH → CLICKING | TWO_FINGER_SWIPE → SCROLLING | FIST → CLUTCH_RELEASED
 *    CLICKING        — OPEN_PALM → TRACKING (mouse_up)
 *    SCROLLING       — other gesture → TRACKING
 *    CLUTCH_RELEASED — POINT → TRACKING (new baseline) | NONE → ACTIVE
 *
 *  Clutch Model (Phase 5):
 *    FIST  → freeze cursor, allow free hand repositioning
 *    POINT → re-engage: set new baseline, track delta from that point
 *    PINCH → drag (mouse_down held, cursor follows delta)
 */

#include "pipeline/InputRouter.hpp"
#include <algorithm>
#include <iostream>
#include <utility>
#include <chrono>
#include <cmath>

namespace gestureflow {
namespace pipeline {

using GestureType  = gesture::GestureType;
using GestureEvent = gesture::GestureEvent;

// ─────────────────────────────────────────────────────────────────────────────
// Constructor
// ─────────────────────────────────────────────────────────────────────────────

InputRouter::InputRouter()
    : m_mouse    (std::make_unique<input::MouseController>())
    , m_keyboard (std::make_unique<input::KeyboardController>())
    , m_smoother (std::make_unique<utils::SmoothingFilter>(30.0, 1.0, 0.007))
{}

// ─────────────────────────────────────────────────────────────────────────────
// Public Interface
// ─────────────────────────────────────────────────────────────────────────────

void InputRouter::route(const GestureEvent& event) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_enabled) return;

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
    const GestureType stable = apply_hysteresis(after_dwell);
    if (stable != GestureType::PEACE_SIGN) {
        m_peace_hold_start = 0;
        m_peace_rearm_required = false;
    }
    process_state_machine(stable, event);
}

InputRouter::~InputRouter() {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_mouse) m_mouse->release_all();
}

bool InputRouter::is_enabled() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    return m_enabled;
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

void InputRouter::set_enabled(bool enabled) {
    std::lock_guard<std::mutex> lock(m_mutex);

    if (enabled) {
        if (!m_mouse->release_all() || !m_keyboard->release_all()) {
            std::cerr << "[InputRouter] Cannot resume: an injected input is still held.\n";
            m_enabled = false;
            return;
        }
        m_is_dragging = false;
        reset_safety_state();
        m_enabled = true;
        return;
    }

    const bool left_released = m_mouse->release(input::MouseButton::LEFT);
    m_mouse->release_all();
    m_keyboard->release_all();
    if (left_released) m_is_dragging = false;
    m_enabled = false;
    reset_safety_state();
}

void InputRouter::reset_safety_state() {
    m_state = RouterState::INACTIVE;
    m_is_tracking = false;
    m_baseline_hand_x = 0.0;
    m_baseline_hand_y = 0.0;
    m_baseline_cursor_x = 0;
    m_baseline_cursor_y = 0;
    m_dwell = DwellState{};
    m_last_non_none = GestureType::NONE;
    m_hysteresis_gate_open = true;
    m_last_y = -1.0f;
    m_last_x = 0.0f;
    m_peace_hold_start = 0;
    m_peace_rearm_required = false;
    m_session_start_ms = 0;
    m_session_warned = false;
    m_smoother->reset();
}

void InputRouter::set_custom_gesture_handler(
    std::function<void(const gesture::GestureEvent&)> handler)
{
    std::lock_guard<std::mutex> lock(m_mutex);
    m_custom_handler = std::move(handler);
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
    if (m_dwell.consecutive_count >= DwellState::REQUIRED_FRAMES) {
        return m_dwell.current_gesture;
    }
    return GestureType::NONE;
}

// ─────────────────────────────────────────────────────────────────────────────
// Safety Engine — Layer 3: Hysteresis
// ─────────────────────────────────────────────────────────────────────────────

GestureType InputRouter::apply_hysteresis(GestureType incoming) {
    if (incoming == GestureType::NONE) {
        // NONE opens the gate for the next transition
        m_hysteresis_gate_open = true;
        m_last_non_none        = GestureType::NONE;
        return GestureType::NONE;
    }

    if (incoming != m_last_non_none) {
        // New gesture — only allow if gate is open (we saw a NONE since last gesture)
        if (!m_hysteresis_gate_open) {
            return GestureType::NONE;  // Gate closed, suppress
        }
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
    if (m_has_clicked && now - m_last_click_time < CLICK_COOLDOWN_MS) {
        return false;
    }
    m_last_click_time = now;
    m_has_clicked = true;
    return true;
}

// ─────────────────────────────────────────────────────────────────────────────
// State Machine Dispatch
// ─────────────────────────────────────────────────────────────────────────────

void InputRouter::process_state_machine(GestureType stable, const GestureEvent& raw) {
    switch (m_state) {

    // ── INACTIVE — waiting for activation ────────────────────────────────────
    case RouterState::INACTIVE:
        if (stable == GestureType::PEACE_SIGN) {
            handle_peace_sign(raw);
        } else {
            // Reset peace timer on any other gesture
            m_peace_hold_start = 0;
        }
        break;

    // ── ACTIVE — ready, waiting for cursor control gesture ───────────────────
    case RouterState::ACTIVE:
        if (stable == GestureType::PEACE_SIGN) {
            handle_peace_sign(raw);  // Deactivate on 2s hold
        } else if (stable == GestureType::POINT || stable == GestureType::PINCH) {
            // Start tracking: new baseline
            m_is_tracking = false;  // Force baseline reset on next cursor move
            m_smoother->reset();
            m_state = RouterState::TRACKING;
            handle_cursor_move(raw);  // Immediately process first frame
        } else if (stable == GestureType::FIST) {
            m_state = RouterState::CLUTCH_RELEASED;
            std::cout << "[InputRouter] State: CLUTCH_RELEASED\n";
        } else if (stable == GestureType::NONE) {
            m_session_start_ms = 0;  // Reset session on hand loss
        }
        break;

    // ── TRACKING — cursor follows hand delta ─────────────────────────────────
    case RouterState::TRACKING:
        if (stable == GestureType::PEACE_SIGN) {
            handle_peace_sign(raw);
        } else if (stable == GestureType::POINT) {
            handle_cursor_move(raw);
        } else if (stable == GestureType::PINCH) {
            // Transition to CLICKING: hold left button
            handle_cursor_move(raw);  // Also move cursor during drag
            if (!m_is_dragging && can_click_now()) {
                if (m_mouse->press(input::MouseButton::LEFT)) {
                    m_is_dragging = true;
                    m_state = RouterState::CLICKING;
                    std::cout << "[InputRouter] State: CLICKING (drag start)\n";
                }
            } else if (m_is_dragging) {
                m_state = RouterState::CLICKING;
            }
        } else if (stable == GestureType::INDEX_CLICK) {
            if (can_click_now()) m_mouse->click(input::MouseButton::LEFT);
        } else if (stable == GestureType::MIDDLE_CLICK) {
            if (can_click_now()) m_mouse->click(input::MouseButton::MIDDLE);
        } else if (stable == GestureType::TWO_FINGER_TAP) {
            if (can_click_now()) m_mouse->click(input::MouseButton::RIGHT);
        } else if (stable == GestureType::TWO_FINGER_SWIPE) {
            m_last_y = -1.0f;  // Reset scroll sentinel
            m_state  = RouterState::SCROLLING;
            handle_scroll(raw);
        } else if (stable == GestureType::FIST) {
            handle_fist();
            m_state = RouterState::CLUTCH_RELEASED;
        } else if (stable == GestureType::THUMBS_UP) {
            if (can_click_now()) m_keyboard->volume_up();
        } else if (stable == GestureType::THUMBS_DOWN) {
            if (can_click_now()) m_keyboard->volume_down();
        } else if (stable == GestureType::THREE_FINGER_SWIPE) {
            if (can_click_now()) {
                if (raw.cursor_x > 0.5f) {
                    m_keyboard->shortcut({VK_LCONTROL, VK_LWIN}, VK_RIGHT);
                } else {
                    m_keyboard->shortcut({VK_LCONTROL, VK_LWIN}, VK_LEFT);
                }
            }
        } else if (stable == GestureType::NONE) {
            // Hand lost → back to ACTIVE
            m_is_tracking = false;
            m_smoother->reset();
            m_state = RouterState::ACTIVE;
            std::cout << "[InputRouter] State: ACTIVE (hand lost)\n";
        }
        break;

    // ── CLICKING — left button held for drag ─────────────────────────────────
    case RouterState::CLICKING:
        if (stable == GestureType::PEACE_SIGN) {
            // Release an active drag as soon as the deactivation gesture is
            // recognised; do not hold the OS button during the hold timer.
            if (m_is_dragging) {
                if (!m_mouse->release(input::MouseButton::LEFT)) break;
                m_is_dragging = false;
            }
            handle_peace_sign(raw);
        } else if (stable == GestureType::PINCH) {
            handle_cursor_move(raw);  // Move cursor during drag
        } else if (stable == GestureType::OPEN_PALM || stable == GestureType::NONE) {
            // Release mouse button
            if (m_is_dragging) {
                if (!m_mouse->release(input::MouseButton::LEFT)) break;
                m_is_dragging = false;
                std::cout << "[InputRouter] Drag released.\n";
            }
            m_is_tracking = false;
            m_smoother->reset();
            m_state = RouterState::TRACKING;
            std::cout << "[InputRouter] State: TRACKING (drag end)\n";
        } else if (stable == GestureType::FIST) {
            if (m_is_dragging) {
                if (!m_mouse->release(input::MouseButton::LEFT)) break;
                m_is_dragging = false;
            }
            handle_fist();
            m_state = RouterState::CLUTCH_RELEASED;
        }
        break;

    // ── SCROLLING — vertical scroll active ───────────────────────────────────
    case RouterState::SCROLLING:
        if (stable == GestureType::TWO_FINGER_SWIPE) {
            handle_scroll(raw);
        } else if (stable != GestureType::NONE) {
            // Any non-NONE gesture stops scrolling
            m_last_y = -1.0f;
            m_state  = RouterState::TRACKING;
            std::cout << "[InputRouter] State: TRACKING (scroll end)\n";
            // Re-process as TRACKING state
            process_state_machine(stable, raw);
        } else {
            // Hand lost during scroll
            m_last_y = -1.0f;
            m_state  = RouterState::ACTIVE;
        }
        break;

    // ── CLUTCH_RELEASED — cursor frozen, hand can reposition ─────────────────
    case RouterState::CLUTCH_RELEASED:
        if (stable == GestureType::PEACE_SIGN) {
            handle_peace_sign(raw);
        } else if (stable == GestureType::POINT || stable == GestureType::PINCH) {
            // Re-engage: set new baseline at current hand position
            m_is_tracking = false;  // Force new baseline on next cursor move
            m_smoother->reset();
            m_state = RouterState::TRACKING;
            std::cout << "[InputRouter] State: TRACKING (clutch re-engaged)\n";
            handle_cursor_move(raw);
        } else if (stable == GestureType::NONE) {
            // Hand fully lost → back to ACTIVE
            m_state = RouterState::ACTIVE;
            std::cout << "[InputRouter] State: ACTIVE (clutch, hand lost)\n";
        }
        // FIST stays in CLUTCH_RELEASED (re-entry via POINT)
        break;
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Action Handlers
// ─────────────────────────────────────────────────────────────────────────────

void InputRouter::handle_cursor_move(const GestureEvent& event) {
    double smooth_x, smooth_y;
    m_smoother->filter(event.cursor_x, event.cursor_y,
                       smooth_x, smooth_y,
                       event.timestamp_ms);

    if (!m_is_tracking) {
        // Clutch engaged: record baseline hand position and current cursor position
        m_baseline_hand_x  = smooth_x;
        m_baseline_hand_y  = smooth_y;
        POINT current_pos{};
        if (!m_mouse->get_position(current_pos)) {
            // Do not establish a baseline at (0,0) when the OS cursor query
            // fails; retry the baseline on the next valid tracking frame.
            return;
        }
        m_baseline_cursor_x = current_pos.x;
        m_baseline_cursor_y = current_pos.y;
        m_is_tracking       = true;
        return;  // Skip first frame to avoid micro-jump
    }

    // Clutch model: relative delta from re-entry baseline
    double delta_x = smooth_x - m_baseline_hand_x;
    double delta_y = smooth_y - m_baseline_hand_y;

    // BUG-002 FIX: Use SM_CXVIRTUALSCREEN / SM_CYVIRTUALSCREEN for multi-monitor
    const int screen_w = m_mouse->screen_width();
    const int screen_h = m_mouse->screen_height();

    int target_x = m_baseline_cursor_x
                   + static_cast<int>(delta_x * screen_w * m_sensitivity * 2.0);
    int target_y = m_baseline_cursor_y
                   + static_cast<int>(delta_y * screen_h * m_sensitivity * 2.0);

    m_mouse->move_to(target_x, target_y);
}

void InputRouter::handle_scroll(const GestureEvent& event) {
    // BUG-001 FIX: Sentinel -1.0f means no previous scroll frame.
    if (m_last_y < 0.0f) {
        m_last_x = event.cursor_x;
        m_last_y = event.cursor_y;
        return;
    }

    float dy = event.cursor_y - m_last_y;

    // Dead zone: ignore sub-threshold jitter
    if (std::fabs(dy) > 0.005f) {
        // Velocity-based scrolling: larger delta → bigger scroll
        const int scroll_amount = static_cast<int>(
            std::clamp(-dy * 1200.0f, -120.0f, 120.0f)
        );
        if (scroll_amount != 0) m_mouse->scroll(scroll_amount);
    }

    m_last_x = event.cursor_x;
    m_last_y = event.cursor_y;
}

void InputRouter::handle_peace_sign(const GestureEvent& event) {
    // A completed activation/deactivation needs a release before the same
    // continuous pose may trigger another toggle.
    if (m_peace_rearm_required) return;

    if (m_peace_hold_start == 0 || event.timestamp_ms <= m_peace_hold_start) {
        m_peace_hold_start = event.timestamp_ms;
        return;
    }

    const int64_t held_ms = event.timestamp_ms - m_peace_hold_start;

    if (m_state == RouterState::INACTIVE && held_ms >= ACTIVATE_HOLD_MS) {
        m_state            = RouterState::ACTIVE;
        m_peace_hold_start = 0;
        m_peace_rearm_required = true;
        m_session_start_ms = current_time_ms();
        m_session_warned   = false;
        std::cout << "[InputRouter] State: ACTIVE (PEACE_SIGN activated after "
                  << held_ms << "ms hold)\n";

    } else if (m_state != RouterState::INACTIVE && held_ms >= DEACTIVATE_HOLD_MS) {
        // Deactivate: safely release everything
        if (m_is_dragging) {
            if (!m_mouse->release(input::MouseButton::LEFT)) return;
            m_is_dragging = false;
        }
        m_state            = RouterState::INACTIVE;
        m_peace_hold_start = 0;
        m_peace_rearm_required = true;
        m_is_tracking      = false;
        m_smoother->reset();
        m_session_start_ms = 0;
        m_session_warned   = false;
        std::cout << "[InputRouter] State: INACTIVE (PEACE_SIGN deactivated)\n";
    }
}

void InputRouter::handle_fist() {
    // Clutch release: freeze cursor at current position, reset tracking baseline
    if (m_is_dragging) {
        if (!m_mouse->release(input::MouseButton::LEFT)) return;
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
