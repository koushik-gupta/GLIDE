/**
 * @file KeyboardController.cpp
 * @brief Checked Win32 keyboard input simulation implementation.
 */

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include "input/KeyboardController.hpp"

#include <iostream>
#include <vector>

namespace gestureflow {
namespace input {

UINT KeyboardController::send_input(INPUT* inputs, UINT count) {
    const UINT sent = SendInput(count, inputs, sizeof(INPUT));
    if (sent != count) {
        std::cerr << "[KeyboardController] SendInput failed or was blocked (sent "
                  << sent << " of " << count << "). GetLastError="
                  << GetLastError() << "\n";
    }
    return sent;
}

KeyboardController::~KeyboardController() {
    release_all();
}

bool KeyboardController::press_key(WORD vk) {
    if (!key_down(vk)) return false;
    if (key_up(vk)) return true;

    // A transient API failure must not leave a key logically held forever.
    return key_up(vk);
}

bool KeyboardController::key_down(WORD vk) {
    if (m_pressed_keys.find(vk) != m_pressed_keys.end()) return true;

    INPUT input{};
    input.type = INPUT_KEYBOARD;
    input.ki.wVk = vk;
    if (send_input(&input, 1) != 1) return false;

    m_pressed_keys.insert(vk);
    return true;
}

bool KeyboardController::key_up(WORD vk) {
    const auto held = m_pressed_keys.find(vk);
    if (held == m_pressed_keys.end()) return true;

    INPUT input{};
    input.type = INPUT_KEYBOARD;
    input.ki.wVk = vk;
    input.ki.dwFlags = KEYEVENTF_KEYUP;
    if (send_input(&input, 1) != 1) return false;

    m_pressed_keys.erase(held);
    return true;
}

bool KeyboardController::release_all() {
    std::vector<WORD> held(m_pressed_keys.begin(), m_pressed_keys.end());
    bool released_all = true;
    for (auto it = held.rbegin(); it != held.rend(); ++it) {
        // Retry once on a failed key-up. The key remains tracked if both fail.
        if (!key_up(*it) && !key_up(*it)) {
            released_all = false;
        }
    }
    return released_all;
}

bool KeyboardController::shortcut(const std::vector<WORD>& modifiers, WORD key) {
    std::vector<WORD> pressed;
    pressed.reserve(modifiers.size());

    for (const WORD modifier : modifiers) {
        if (!key_down(modifier)) {
            for (auto it = pressed.rbegin(); it != pressed.rend(); ++it) {
                key_up(*it);
            }
            release_all();
            return false;
        }
        pressed.push_back(modifier);
    }

    bool success = press_key(key);
    for (auto it = pressed.rbegin(); it != pressed.rend(); ++it) {
        if (!key_up(*it)) success = false;
    }

    // A partial key-up must never leave a modifier logically held when the
    // next gesture arrives. Retry tracked keys immediately.
    if (!success) {
        success = release_all() && success;
    }
    return success;
}

bool KeyboardController::type_text(const std::wstring& text) {
    for (const wchar_t ch : text) {
        INPUT inputs[2]{};
        inputs[0].type = INPUT_KEYBOARD;
        inputs[0].ki.wScan = static_cast<WORD>(ch);
        inputs[0].ki.dwFlags = KEYEVENTF_UNICODE;
        inputs[1].type = INPUT_KEYBOARD;
        inputs[1].ki.wScan = static_cast<WORD>(ch);
        inputs[1].ki.dwFlags = KEYEVENTF_UNICODE | KEYEVENTF_KEYUP;

        const UINT sent = send_input(inputs, 2);
        if (sent == 1) {
            send_input(&inputs[1], 1);
            return false;
        }
        if (sent != 2) return false;
    }
    return true;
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
