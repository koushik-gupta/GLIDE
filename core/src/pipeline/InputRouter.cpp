/**
 * @file InputRouter.cpp
 * @brief Routes gesture events to OS actions with full safety engine.
 *
 * Now uses IInputBackend for all native input — no OS-specific code here.
 *
 * The 5-layer safety pipeline is preserved:
 *    1. CONFIDENCE GUARD  — drop if confidence < 0.70
 *    2. DWELL TIMER       — require ≥3 consecutive frames of same gesture
 *    3. HYSTERESIS        — A→B requires A→NONE→B
 *    4. STATE MACHINE     — dispatch based on current RouterState
 *    5. CLICK COOLDOWN    — suppress click for 400ms after last click
 *
 * Coordinate system: the router now works in normalized [0.0, 1.0] space.
 * Platform pixels are only used inside the backend implementations.
 * The baseline cursor is stored as normalized coordinates; delta is applied
 * in normalized space and sent to the backend as a PointerTarget.
 */

#include "pipeline/InputRouter.hpp"
#include "platform/BackendFactory.hpp"

#include <algorithm>
#include <cmath>
#include <chrono>
#include <iostream>
#include <utility>

namespace gestureflow {
namespace pipeline {

using GestureType  = gesture::GestureType;
using GestureEvent = gesture::GestureEvent;
using namespace platform;

// ─────────────────────────────────────────────────────────────────────────────
// Constructors
// ─────────────────────────────────────────────────────────────────────────────

InputRouter::InputRouter(std::unique_ptr<IInputBackend> backend)
    : m_backend(std::move(backend))
    , m_smoother(std::make_unique<utils::SmoothingFilter>(30.0, 1.0, 0.007))
{
    if (m_backend) {
        // Fetch initial screen dimensions from the backend
        auto disp = m_backend->displays();
        if (disp.is_ok() && !disp.value().empty()) {
            m_screen_w = disp.value().front().width;
            m_screen_h = disp.value().front().height;
        }
    }
}

InputRouter::InputRouter()
    : InputRouter([]() -> std::unique_ptr<IInputBackend> {
        auto sel = platform::create_backend();
        return std::move(sel.backend);
    }())
{}

InputRouter::~InputRouter() {
    // NOTE: Cannot hold m_mutex here — release_all itself is mutex-free
    // since it copies state under the mutex then releases without holding it.
    if (m_backend) {
        m_backend->release_all();
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Public Interface
// ─────────────────────────────────────────────────────────────────────────────

bool InputRouter::backend_ready() const {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_backend) return false;
    return m_backend->has(BackendCapability::PointerMove);
}

void InputRouter::route(const GestureEvent& event) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_enabled || !m_backend) return;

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

// route_move / route_button / route_scroll — direct dispatch from versioned IPC
void InputRouter::route_move(const platform::PointerTarget& target) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_enabled || !m_backend) return;
    m_backend->move_to(target);
}

void InputRouter::route_button(platform::MouseButton btn, bool down) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_enabled || !m_backend) return;
    m_backend->set_button(btn, down);
}

void InputRouter::route_scroll(double horizontal, double vertical) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_enabled || !m_backend) return;
    m_backend->scroll(horizontal, vertical);
}

void InputRouter::route_key(const platform::KeyAction& action) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_enabled || !m_backend) return;
    m_backend->key_action(action);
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

    if (!m_backend) { m_enabled = false; return; }

    if (enabled) {
        auto r1 = m_backend->release_all();
        if (r1.is_error()) {
            std::cerr << "[InputRouter] Cannot resume: " << r1.error().message << "\n";
            m_enabled = false;
            return;
        }
        m_is_dragging = false;
        reset_safety_state();
        m_enabled = true;
        return;
    }

    m_backend->set_button(MouseButton::Left, false);
    m_backend->release_all();
    m_is_dragging = false;
    m_enabled     = false;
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
                m_backend->key_action({SemanticKey::VolumeUp, {}, true});
        } else if (stable == GestureType::THUMBS_DOWN) {
            if (can_click_now())
                m_backend->key_action({SemanticKey::VolumeDown, {}, true});
        } else if (stable == GestureType::THREE_FINGER_SWIPE) {
            if (can_click_now()) {
                SemanticKey action = (raw.cursor_x > 0.5f)
                    ? SemanticKey::VirtualDesktopNext
                    : SemanticKey::VirtualDesktopPrev;
                m_backend->key_action({action, {}, true});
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
                m_is_dragging = false;
            }
            handle_peace_sign(raw);
        } else if (stable == GestureType::PINCH) {
            handle_cursor_move(raw);
        } else if (stable == GestureType::OPEN_PALM || stable == GestureType::NONE) {
            if (m_is_dragging) {
                auto r = m_backend->set_button(MouseButton::Left, false);
                if (r.is_error()) break;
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
        // Clutch engaged: record baseline hand position and current cursor
        m_baseline_hand_x = smooth_x;
        m_baseline_hand_y = smooth_y;

        // Get current cursor in normalized coordinates from the backend
        auto cur = m_backend->get_cursor_position();
        if (cur.is_error()) {
            // Cannot establish baseline — retry next frame
            return;
        }
        m_baseline_cursor_nx = cur.value().normalized_x;
        m_baseline_cursor_ny = cur.value().normalized_y;

        // Refresh screen dimensions
        auto disp = m_backend->displays();
        if (disp.is_ok() && !disp.value().empty()) {
            m_screen_w = disp.value().front().width;
            m_screen_h = disp.value().front().height;
        }

        m_is_tracking = true;
        return;  // Skip first frame to avoid micro-jump
    }

    // Clutch model: relative delta from re-entry baseline
    double delta_x = smooth_x - m_baseline_hand_x;
    double delta_y = smooth_y - m_baseline_hand_y;

    // Scale delta to screen: hand moves in [0,1] normalized space,
    // sensitivity × 2 gives reasonable screen coverage.
    double target_nx = m_baseline_cursor_nx + delta_x * m_sensitivity * 2.0;
    double target_ny = m_baseline_cursor_ny + delta_y * m_sensitivity * 2.0;

    // Clamp to [0,1] — backend will also clamp, but belt-and-suspenders.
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
        // Velocity-based: larger delta → bigger scroll
        // The backend expects notch units; 1 notch = 1.0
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
