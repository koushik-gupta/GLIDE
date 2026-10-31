/**
 * @file KeyboardController.hpp
 * @brief Checked Win32 keyboard input simulation.
 */

#pragma once

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>
#include <string>
#include <vector>
#include <unordered_set>

namespace gestureflow {
namespace input {

class KeyboardController {
public:
    KeyboardController() = default;
    ~KeyboardController();

    KeyboardController(const KeyboardController&) = delete;
    KeyboardController& operator=(const KeyboardController&) = delete;

    bool press_key(WORD vk);
    bool key_down(WORD vk);
    bool key_up(WORD vk);
    bool shortcut(const std::vector<WORD>& modifiers, WORD key);
    bool type_text(const std::wstring& text);
    bool release_all();

    void volume_up();
    void volume_down();
    void volume_mute();
    void media_play_pause();
    void media_next();
    void media_prev();
    void show_desktop();
    void task_view();
    void switch_window();
    void close_window();
    void screenshot();

private:
    UINT send_input(INPUT* inputs, UINT count);
    std::unordered_set<WORD> m_pressed_keys;
};

} // namespace input
} // namespace gestureflow
