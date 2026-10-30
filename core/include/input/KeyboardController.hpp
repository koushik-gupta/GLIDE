/**
 * @file KeyboardController.hpp
 * @brief Win32 keyboard input simulation.
 *
 * Wraps SendInput() for keyboard events. Supports sending virtual key codes,
 * text strings, and modifier key combinations (Ctrl, Alt, Shift, Win).
 */

#pragma once

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <string>
#include <vector>

namespace gestureflow {
namespace input {

/**
 * @class KeyboardController
 * @brief Sends keyboard events to the OS via SendInput().
 */
class KeyboardController {
public:
    KeyboardController()  = default;
    ~KeyboardController() = default;

    /**
     * @brief Send a single virtual key press + release.
     * @param vk Windows Virtual Key code (e.g., VK_RETURN, 'A', VK_VOLUME_UP)
     */
    void press_key(WORD vk);

    /**
     * @brief Hold a key down (without releasing).
     */
    void key_down(WORD vk);

    /**
     * @brief Release a held key.
     */
    void key_up(WORD vk);

    /**
     * @brief Send a keyboard shortcut (e.g., Ctrl+C, Alt+F4).
     * @param modifiers List of modifier VK codes to hold while pressing key.
     * @param key The main key VK code.
     */
    void shortcut(const std::vector<WORD>& modifiers, WORD key);

    /**
     * @brief Type a Unicode text string character by character.
     */
    void type_text(const std::wstring& text);

    // ── Convenience shortcuts ──────────────────────────────────────────────
    void volume_up();
    void volume_down();
    void volume_mute();
    void media_play_pause();
    void media_next();
    void media_prev();
    void show_desktop();         ///< Win+D
    void task_view();            ///< Win+Tab
    void switch_window();        ///< Alt+Tab
    void close_window();         ///< Alt+F4
    void screenshot();           ///< Win+Shift+S (snip)
};

} // namespace input
} // namespace gestureflow
