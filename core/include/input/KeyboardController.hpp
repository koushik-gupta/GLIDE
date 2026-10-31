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

namespace gestureflow {
namespace input {

class KeyboardController {
public:
    void press_key(WORD vk);
    void key_down(WORD vk);
    void key_up(WORD vk);
    void shortcut(const std::vector<WORD>& modifiers, WORD key);
    void type_text(const std::wstring& text);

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
    bool send_input(INPUT* inputs, UINT count);
};

} // namespace input
} // namespace gestureflow
