/**
 * @file KeyboardController.cpp
 * @brief Checked Win32 keyboard input simulation implementation.
 */

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include "input/KeyboardController.hpp"

#include <iostream>

namespace gestureflow {
namespace input {

bool KeyboardController::send_input(INPUT* inputs, UINT count) {
    const UINT sent = SendInput(count, inputs, sizeof(INPUT));
    if (sent != count) {
        std::cerr << "[KeyboardController] SendInput failed or was blocked (sent "
                  << sent << " of " << count << "). GetLastError="
                  << GetLastError() << "\n";
        return false;
    }
    return true;
}

void KeyboardController::press_key(WORD vk) {
    INPUT inputs[2]{};
    inputs[0].type = INPUT_KEYBOARD;
    inputs[0].ki.wVk = vk;
    inputs[1].type = INPUT_KEYBOARD;
    inputs[1].ki.wVk = vk;
    inputs[1].ki.dwFlags = KEYEVENTF_KEYUP;

    // SendInput preserves order; a partial send is reported by the helper.
    send_input(inputs, 2);
}

void KeyboardController::key_down(WORD vk) {
    INPUT input{};
    input.type = INPUT_KEYBOARD;
    input.ki.wVk = vk;
    send_input(&input, 1);
}

void KeyboardController::key_up(WORD vk) {
    INPUT input{};
    input.type = INPUT_KEYBOARD;
    input.ki.wVk = vk;
    input.ki.dwFlags = KEYEVENTF_KEYUP;
    send_input(&input, 1);
}

void KeyboardController::shortcut(const std::vector<WORD>& modifiers, WORD key) {
    std::vector<WORD> pressed;
    pressed.reserve(modifiers.size());

    for (const WORD modifier : modifiers) {
        INPUT input{};
        input.type = INPUT_KEYBOARD;
        input.ki.wVk = modifier;
        if (!send_input(&input, 1)) {
            break;
        }
        pressed.push_back(modifier);
    }

    if (pressed.size() == modifiers.size()) {
        press_key(key);
    }

    // Always release every modifier that this shortcut successfully pressed.
    for (auto it = pressed.rbegin(); it != pressed.rend(); ++it) {
        key_up(*it);
    }
}

void KeyboardController::type_text(const std::wstring& text) {
    for (const wchar_t ch : text) {
        INPUT inputs[2]{};
        inputs[0].type = INPUT_KEYBOARD;
        inputs[0].ki.wScan = static_cast<WORD>(ch);
        inputs[0].ki.dwFlags = KEYEVENTF_UNICODE;
        inputs[1].type = INPUT_KEYBOARD;
        inputs[1].ki.wScan = static_cast<WORD>(ch);
        inputs[1].ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP;
        if (!send_input(inputs, 2)) {
            break;
        }
    }
}

void KeyboardController::volume_up()        { press_key(VK_VOLUME_UP); }
void KeyboardController::volume_down()      { press_key(VK_VOLUME_DOWN); }
void KeyboardController::volume_mute()      { press_key(VK_VOLUME_MUTE); }
void KeyboardController::media_play_pause() { press_key(VK_MEDIA_PLAY_PAUSE); }
void KeyboardController::media_next()       { press_key(VK_MEDIA_NEXT_TRACK); }
void KeyboardController::media_prev()       { press_key(VK_MEDIA_PREV_TRACK); }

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
