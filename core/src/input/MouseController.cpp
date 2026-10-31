/**
 * @file MouseController.cpp
 * @brief Checked Win32 mouse input simulation implementation.
 */

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include "input/MouseController.hpp"

#include <algorithm>
#include <cstdint>
#include <iostream>
#include <limits>

namespace gestureflow {
namespace input {

MouseController::MouseController() {
    refresh_metrics();
}

MouseController::~MouseController() {
    release_all();
}

void MouseController::refresh_metrics() {
    m_screen_w = GetSystemMetrics(SM_CXVIRTUALSCREEN);
    m_screen_h = GetSystemMetrics(SM_CYVIRTUALSCREEN);
    m_screen_ox = GetSystemMetrics(SM_XVIRTUALSCREEN);
    m_screen_oy = GetSystemMetrics(SM_YVIRTUALSCREEN);

    // Defensive fallback for unusual display-driver states. Keep dimensions
    // non-zero so absolute coordinate conversion can never divide by zero.
    if (m_screen_w <= 0 || m_screen_h <= 0) {
        m_screen_ox = 0;
        m_screen_oy = 0;
        m_screen_w = std::max(1, GetSystemMetrics(SM_CXSCREEN));
        m_screen_h = std::max(1, GetSystemMetrics(SM_CYSCREEN));
    }
}

bool MouseController::send_input(INPUT& input, UINT count) {
    const UINT sent = SendInput(count, &input, sizeof(INPUT));
    if (sent != count) {
        std::cerr << "[MouseController] SendInput failed or was blocked (sent "
                  << sent << " of " << count << "). GetLastError="
                  << GetLastError() << "\n";
        return false;
    }
    return true;
}

void MouseController::move_to(int x, int y) {
    const int64_t min_x = m_screen_ox;
    const int64_t min_y = m_screen_oy;
    const int64_t max_x = min_x + static_cast<int64_t>(m_screen_w) - 1;
    const int64_t max_y = min_y + static_cast<int64_t>(m_screen_h) - 1;

    const int64_t clamped_x = std::clamp<int64_t>(x, min_x, max_x);
    const int64_t clamped_y = std::clamp<int64_t>(y, min_y, max_y);
    const int64_t denom_x = std::max<int64_t>(1, static_cast<int64_t>(m_screen_w) - 1);
    const int64_t denom_y = std::max<int64_t>(1, static_cast<int64_t>(m_screen_h) - 1);

    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dx = static_cast<LONG>(((clamped_x - min_x) * 65535LL + denom_x / 2) / denom_x);
    input.mi.dy = static_cast<LONG>(((clamped_y - min_y) * 65535LL + denom_y / 2) / denom_y);
    input.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK;
    send_input(input);
}

void MouseController::move_by(int dx, int dy) {
    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dx = static_cast<LONG>(dx);
    input.mi.dy = static_cast<LONG>(dy);
    input.mi.dwFlags = MOUSEEVENTF_MOVE;
    send_input(input);
}

void MouseController::click(MouseButton button) {
    press(button);
    release(button);
}

void MouseController::press(MouseButton button) {
    DWORD flag = 0;
    bool* state = nullptr;
    switch (button) {
        case MouseButton::LEFT:   flag = MOUSEEVENTF_LEFTDOWN;   state = &m_left_down; break;
        case MouseButton::RIGHT:  flag = MOUSEEVENTF_RIGHTDOWN;  state = &m_right_down; break;
        case MouseButton::MIDDLE: flag = MOUSEEVENTF_MIDDLEDOWN; state = &m_middle_down; break;
        default: return;
    }

    if (*state) return;
    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dwFlags = flag;
    if (send_input(input)) *state = true;
}

void MouseController::release(MouseButton button) {
    DWORD flag = 0;
    bool* state = nullptr;
    switch (button) {
        case MouseButton::LEFT:   flag = MOUSEEVENTF_LEFTUP;   state = &m_left_down; break;
        case MouseButton::RIGHT:  flag = MOUSEEVENTF_RIGHTUP;  state = &m_right_down; break;
        case MouseButton::MIDDLE: flag = MOUSEEVENTF_MIDDLEUP; state = &m_middle_down; break;
        default: return;
    }

    if (!*state) return;
    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dwFlags = flag;
    if (send_input(input)) *state = false;
}

void MouseController::release_all() {
    // Retry only buttons this instance successfully pressed; never interfere
    // with unrelated physical mouse-button state.
    release(MouseButton::LEFT);
    release(MouseButton::RIGHT);
    release(MouseButton::MIDDLE);
}

void MouseController::scroll(int delta) {
    if (delta == 0) return;
    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dwFlags = MOUSEEVENTF_WHEEL;
    input.mi.mouseData = static_cast<DWORD>(delta);
    send_input(input);
}

void MouseController::scroll_horizontal(int delta) {
    if (delta == 0) return;
    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dwFlags = MOUSEEVENTF_HWHEEL;
    input.mi.mouseData = static_cast<DWORD>(delta);
    send_input(input);
}

POINT MouseController::get_position() const {
    POINT point{};
    if (!GetCursorPos(&point)) {
        std::cerr << "[MouseController] GetCursorPos failed. GetLastError="
                  << GetLastError() << "\n";
    }
    return point;
}

POINT MouseController::normalized_to_screen(float nx, float ny) const {
    const float safe_x = std::clamp(nx, 0.0f, 1.0f);
    const float safe_y = std::clamp(ny, 0.0f, 1.0f);
    return {
        static_cast<LONG>(m_screen_ox + safe_x * static_cast<float>(m_screen_w - 1)),
        static_cast<LONG>(m_screen_oy + safe_y * static_cast<float>(m_screen_h - 1))
    };
}

} // namespace input
} // namespace gestureflow
