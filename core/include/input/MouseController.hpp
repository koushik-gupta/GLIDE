/**
 * @file MouseController.hpp
 * @brief Win32 mouse input simulation with virtual-desktop coordinate mapping.
 */

#pragma once

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <cstdint>

namespace gestureflow {
namespace input {

enum class MouseButton : uint8_t {
    LEFT = 0,
    RIGHT = 1,
    MIDDLE = 2,
};

class MouseController {
public:
    MouseController();
    ~MouseController();

    MouseController(const MouseController&) = delete;
    MouseController& operator=(const MouseController&) = delete;

    bool move_to(int x, int y);
    bool move_by(int dx, int dy);
    bool click(MouseButton button = MouseButton::LEFT);
    bool press(MouseButton button = MouseButton::LEFT);
    bool release(MouseButton button = MouseButton::LEFT);
    bool release_all();
    bool scroll(int delta);
    bool scroll_horizontal(int delta);

    bool get_position(POINT& position) const;
    int screen_width() const noexcept { return m_screen_w; }
    int screen_height() const noexcept { return m_screen_h; }

    POINT normalized_to_screen(float nx, float ny) const;

private:
    bool send_input(INPUT& input, UINT count = 1);
    void refresh_metrics();

    int m_screen_w = 1;
    int m_screen_h = 1;
    int m_screen_ox = 0;
    int m_screen_oy = 0;

    bool m_left_down = false;
    bool m_right_down = false;
    bool m_middle_down = false;
};

} // namespace input
} // namespace gestureflow
