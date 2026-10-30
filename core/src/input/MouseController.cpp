/**
 * @file MouseController.cpp
 * @brief Win32 mouse input simulation implementation.
 *
 * Uses SendInput() which is the correct, modern Win32 API for injecting input.
 * It is NOT blocked by UAC (unlike older mouse_event() API) and works with
 * most applications including games (DirectX, etc.).
 */

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include "input/MouseController.hpp"
#include <stdexcept>

namespace gestureflow {
namespace input {

MouseController::MouseController() {
    // BUG-002 FIX: SM_CXSCREEN/SM_CYSCREEN only returns the PRIMARY monitor size.
    // SM_CXVIRTUALSCREEN/SM_CYVIRTUALSCREEN spans ALL monitors on the virtual desktop.
    // SM_XVIRTUALSCREEN/SM_YVIRTUALSCREEN is the virtual desktop origin (may not be 0,0
    // when a monitor is positioned to the left or above the primary monitor).
    m_screen_w    = GetSystemMetrics(SM_CXVIRTUALSCREEN);
    m_screen_h    = GetSystemMetrics(SM_CYVIRTUALSCREEN);
    m_screen_ox   = GetSystemMetrics(SM_XVIRTUALSCREEN);   // Virtual desktop left edge
    m_screen_oy   = GetSystemMetrics(SM_YVIRTUALSCREEN);   // Virtual desktop top edge
}

void MouseController::move_to(int x, int y) {
    // SendInput MOUSEEVENTF_ABSOLUTE uses a coordinate system of [0, 65535]
    // mapped across the VIRTUAL desktop (all monitors combined).
    // We normalise our pixel coords into that range.
    INPUT input = {};
    input.type       = INPUT_MOUSE;
    input.mi.dx      = static_cast<LONG>(((x - m_screen_ox) * 65535L) / m_screen_w);
    input.mi.dy      = static_cast<LONG>(((y - m_screen_oy) * 65535L) / m_screen_h);
    input.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK;
    SendInput(1, &input, sizeof(INPUT));
}

void MouseController::move_by(int dx, int dy) {
    INPUT input = {};
    input.type       = INPUT_MOUSE;
    input.mi.dx      = static_cast<LONG>(dx);
    input.mi.dy      = static_cast<LONG>(dy);
    input.mi.dwFlags = MOUSEEVENTF_MOVE;
    SendInput(1, &input, sizeof(INPUT));
}

void MouseController::click(MouseButton button) {
    press(button);
    release(button);
}

void MouseController::press(MouseButton button) {
    INPUT input = {};
    input.type = INPUT_MOUSE;
    switch (button) {
        case MouseButton::LEFT:   input.mi.dwFlags = MOUSEEVENTF_LEFTDOWN;   break;
        case MouseButton::RIGHT:  input.mi.dwFlags = MOUSEEVENTF_RIGHTDOWN;  break;
        case MouseButton::MIDDLE: input.mi.dwFlags = MOUSEEVENTF_MIDDLEDOWN; break;
    }
    SendInput(1, &input, sizeof(INPUT));
}

void MouseController::release(MouseButton button) {
    INPUT input = {};
    input.type = INPUT_MOUSE;
    switch (button) {
        case MouseButton::LEFT:   input.mi.dwFlags = MOUSEEVENTF_LEFTUP;   break;
        case MouseButton::RIGHT:  input.mi.dwFlags = MOUSEEVENTF_RIGHTUP;  break;
        case MouseButton::MIDDLE: input.mi.dwFlags = MOUSEEVENTF_MIDDLEUP; break;
    }
    SendInput(1, &input, sizeof(INPUT));
}

void MouseController::scroll(int delta) {
    INPUT input = {};
    input.type           = INPUT_MOUSE;
    input.mi.dwFlags     = MOUSEEVENTF_WHEEL;
    input.mi.mouseData   = static_cast<DWORD>(delta);
    SendInput(1, &input, sizeof(INPUT));
}

void MouseController::scroll_horizontal(int delta) {
    INPUT input = {};
    input.type           = INPUT_MOUSE;
    input.mi.dwFlags     = MOUSEEVENTF_HWHEEL;
    input.mi.mouseData   = static_cast<DWORD>(delta);
    SendInput(1, &input, sizeof(INPUT));
}

POINT MouseController::get_position() const {
    POINT p;
    GetCursorPos(&p);
    return p;
}

POINT MouseController::normalized_to_screen(float nx, float ny) const {
    // Map normalised [0,1] coordinates to virtual desktop pixel space.
    // Offset by virtual desktop origin (m_screen_ox, m_screen_oy) so the result
    // is correct even when the virtual desktop does not start at (0,0).
    return {
        static_cast<LONG>(m_screen_ox + nx * m_screen_w),
        static_cast<LONG>(m_screen_oy + ny * m_screen_h)
    };
}

} // namespace input
} // namespace gestureflow
