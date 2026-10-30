/**
 * @file KeyboardController.cpp
 * @brief Win32 keyboard input simulation implementation.
 */

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include "input/KeyboardController.hpp"

namespace gestureflow {
namespace input {

void KeyboardController::press_key(WORD vk) {
    key_down(vk);
    key_up(vk);
}

void KeyboardController::key_down(WORD vk) {
    INPUT input = {};
    input.type       = INPUT_KEYBOARD;
    input.ki.wVk     = vk;
    input.ki.dwFlags = 0;
    SendInput(1, &input, sizeof(INPUT));
}

void KeyboardController::key_up(WORD vk) {
    INPUT input = {};
    input.type       = INPUT_KEYBOARD;
    input.ki.wVk     = vk;
    input.ki.dwFlags = KEYEVENTF_KEYUP;
    SendInput(1, &input, sizeof(INPUT));
}

void KeyboardController::shortcut(const std::vector<WORD>& modifiers, WORD key) {
    // Press all modifiers
    for (WORD mod : modifiers) key_down(mod);
    // Press and release the main key
    press_key(key);
    // Release modifiers in reverse order
    for (auto it = modifiers.rbegin(); it != modifiers.rend(); ++it) key_up(*it);
}

void KeyboardController::type_text(const std::wstring& text) {
    for (wchar_t ch : text) {
        INPUT input[2] = {};
        // Key down
        input[0].type        = INPUT_KEYBOARD;
        input[0].ki.wVk      = 0;
        input[0].ki.wScan    = static_cast<WORD>(ch);
        input[0].ki.dwFlags  = KEYEVENTF_UNICODE;
        // Key up
        input[1].type        = INPUT_KEYBOARD;
        input[1].ki.wVk      = 0;
        input[1].ki.wScan    = static_cast<WORD>(ch);
        input[1].ki.dwFlags  = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP;
        SendInput(2, input, sizeof(INPUT));
    }
}

// ── Media & System Shortcuts ─────────────────────────────────────────────────

void KeyboardController::volume_up()       { press_key(VK_VOLUME_UP);    }
void KeyboardController::volume_down()     { press_key(VK_VOLUME_DOWN);  }
void KeyboardController::volume_mute()     { press_key(VK_VOLUME_MUTE);  }
void KeyboardController::media_play_pause(){ press_key(VK_MEDIA_PLAY_PAUSE); }
void KeyboardController::media_next()      { press_key(VK_MEDIA_NEXT_TRACK); }
void KeyboardController::media_prev()      { press_key(VK_MEDIA_PREV_TRACK); }

void KeyboardController::show_desktop() {
    shortcut({VK_LWIN}, 'D');
}

void KeyboardController::task_view() {
    shortcut({VK_LWIN}, VK_TAB);
}

void KeyboardController::switch_window() {
    shortcut({VK_MENU}, VK_TAB);
}

void KeyboardController::close_window() {
    shortcut({VK_MENU}, VK_F4);
}

void KeyboardController::screenshot() {
    shortcut({VK_LWIN, VK_SHIFT}, 'S');
}

} // namespace input
} // namespace gestureflow
