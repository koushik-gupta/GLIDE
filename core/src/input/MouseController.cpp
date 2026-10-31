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
#include <cmath>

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

bool MouseController::move_to(int x, int y) {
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
    return send_input(input);
}

bool MouseController::move_by(int dx, int dy) {
    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dx = static_cast<LONG>(dx);
    input.mi.dy = static_cast<LONG>(dy);
    input.mi.dwFlags = MOUSEEVENTF_MOVE;
    return send_input(input);
}

bool MouseController::click(MouseButton button) {
    if (!press(button)) return false;
    return release(button);
}

bool MouseController::press(MouseButton button) {
    DWORD flag = 0;
    bool* state = nullptr;
    switch (button) {
        case MouseButton::LEFT:   flag = MOUSEEVENTF_LEFTDOWN;   state = &m_left_down; break;
        case MouseButton::RIGHT:  flag = MOUSEEVENTF_RIGHTDOWN;  state = &m_right_down; break;
        case MouseButton::MIDDLE: flag = MOUSEEVENTF_MIDDLEDOWN; state = &m_middle_down; break;
        default: return false;
    }

    if (*state) return true;
    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dwFlags = flag;
    if (!send_input(input)) return false;
    *state = true;
    return true;
}

bool MouseController::release(MouseButton button) {
    DWORD flag = 0;
    bool* state = nullptr;
    switch (button) {
        case MouseButton::LEFT:   flag = MOUSEEVENTF_LEFTUP;   state = &m_left_down; break;
        case MouseButton::RIGHT:  flag = MOUSEEVENTF_RIGHTUP;  state = &m_right_down; break;
        case MouseButton::MIDDLE: flag = MOUSEEVENTF_MIDDLEUP; state = &m_middle_down; break;
        default: return false;
    }

    if (!*state) return true;
    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dwFlags = flag;
    if (!send_input(input)) return false;
    *state = false;
    return true;
}

bool MouseController::release_all() {
    const bool left_ok = release(MouseButton::LEFT);
    const bool right_ok = release(MouseButton::RIGHT);
    const bool middle_ok = release(MouseButton::MIDDLE);
    return left_ok && right_ok && middle_ok;
}

bool MouseController::scroll(int delta) {
    if (delta == 0) return true;
    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dwFlags = MOUSEEVENTF_WHEEL;
    input.mi.mouseData = static_cast<DWORD>(delta);
    return send_input(input);
}

bool MouseController::scroll_horizontal(int delta) {
    if (delta == 0) return true;
    INPUT input{};
    input.type = INPUT_MOUSE;
    input.mi.dwFlags = MOUSEEVENTF_HWHEEL;
    input.mi.mouseData = static_cast<DWORD>(delta);
    return send_input(input);
}

bool MouseController::get_position(POINT& position) const {
    POINT current{};
    if (!GetCursorPos(&current)) {
        std::cerr << "[MouseController] GetCursorPos failed. GetLastError="
                  << GetLastError() << "\n";
        return false;
    }
    position = current;
    return true;
}

POINT MouseController::normalized_to_screen(float nx, float ny) const {
    const float safe_x = std::isfinite(nx) ? std::clamp(nx, 0.0f, 1.0f) : 0.0f;
    const float safe_y = std::isfinite(ny) ? std::clamp(ny, 0.0f, 1.0f) : 0.0f;
    return {
        static_cast<LONG>(m_screen_ox + safe_x * static_cast<float>(m_screen_w - 1)),
        static_cast<LONG>(m_screen_oy + safe_y * static_cast<float>(m_screen_h - 1))
    };
}

} // namespace input
} // namespace gestureflow
