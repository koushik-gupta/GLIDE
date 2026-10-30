/**
 * @file MouseController.hpp
 * @brief Direct Win32 mouse input simulation.
 *
 * Wraps SendInput() with a clean interface for moving the cursor,
 * clicking, scrolling, and dragging. All coordinates are in screen pixels.
 */

#pragma once

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <cstdint>

namespace gestureflow {
namespace input {

/**
 * @enum MouseButton
 */
enum class MouseButton : uint8_t {
    LEFT   = 0,
    RIGHT  = 1,
    MIDDLE = 2,
};

/**
 * @class MouseController
 * @brief Sends mouse input events to the Windows OS via SendInput().
 */
class MouseController {
public:
    MouseController();
    ~MouseController() = default;

    /**
     * @brief Move cursor to an absolute screen position.
     * @param x Screen pixel X (0 = left edge)
     * @param y Screen pixel Y (0 = top edge)
     */
    void move_to(int x, int y);

    /**
     * @brief Move cursor by a relative delta.
     * @param dx Delta pixels horizontally
     * @param dy Delta pixels vertically
     */
    void move_by(int dx, int dy);

    /**
     * @brief Simulate a mouse button click (press + release).
     */
    void click(MouseButton button = MouseButton::LEFT);

    /**
     * @brief Simulate a mouse button press (hold down).
     */
    void press(MouseButton button = MouseButton::LEFT);

    /**
     * @brief Simulate a mouse button release.
     */
    void release(MouseButton button = MouseButton::LEFT);

    /**
     * @brief Simulate mouse wheel scroll.
     * @param delta Positive = scroll up, Negative = scroll down. One "notch" = 120.
     */
    void scroll(int delta);

    /**
     * @brief Simulate horizontal scroll.
     */
    void scroll_horizontal(int delta);

    /**
     * @brief Get current cursor position.
     */
    POINT get_position() const;

    /**
     * @brief Get screen dimensions.
     */
    int screen_width()  const noexcept { return m_screen_w; }
    int screen_height() const noexcept { return m_screen_h; }

    /**
     * @brief Convert normalized [0,1] coords to screen pixel coords.
     */
    POINT normalized_to_screen(float nx, float ny) const;

private:
    // BUG-002 FIX: virtual desktop dimensions and origin.
    // SM_CXVIRTUALSCREEN / SM_CYVIRTUALSCREEN span ALL monitors.
    // SM_XVIRTUALSCREEN / SM_YVIRTUALSCREEN is the top-left corner of the
    // virtual desktop, which may be negative on some multi-monitor configs.
    int m_screen_w  = 0;   // Total virtual desktop width (all monitors)
    int m_screen_h  = 0;   // Total virtual desktop height (all monitors)
    int m_screen_ox = 0;   // Virtual desktop left edge (SM_XVIRTUALSCREEN)
    int m_screen_oy = 0;   // Virtual desktop top edge  (SM_YVIRTUALSCREEN)
};

} // namespace input
} // namespace gestureflow
