/**
 * @file platform/windows/Win32Backend.cpp
 * @brief Win32 implementation of IInputBackend.
 *
 * All Win32 headers and types are confined to this file.
 * The shared InputRouter includes only IInputBackend.hpp.
 */

#ifdef _WIN32

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include "platform/windows/Win32Backend.hpp"
#include <algorithm>
#include <cmath>
#include <iostream>

namespace gestureflow {
namespace platform {
namespace windows {

// ─────────────────────────────────────────────────────────────────────────────
// SemanticKey → Win32 VK code mapping
// ─────────────────────────────────────────────────────────────────────────────

uint16_t Win32Backend::semantic_to_vk(SemanticKey key) const {
    switch (key) {
        case SemanticKey::Left:               return VK_LEFT;
        case SemanticKey::Right:              return VK_RIGHT;
        case SemanticKey::Up:                 return VK_UP;
        case SemanticKey::Down:               return VK_DOWN;
        case SemanticKey::Tab:                return VK_TAB;
        case SemanticKey::Enter:              return VK_RETURN;
        case SemanticKey::Escape:             return VK_ESCAPE;
        case SemanticKey::Space:              return VK_SPACE;
        case SemanticKey::Delete:             return VK_DELETE;
        case SemanticKey::Backspace:          return VK_BACK;
        case SemanticKey::LeftControl:        return VK_LCONTROL;
        case SemanticKey::RightControl:       return VK_RCONTROL;
        case SemanticKey::LeftShift:          return VK_LSHIFT;
        case SemanticKey::RightShift:         return VK_RSHIFT;
        case SemanticKey::LeftAlt:            return VK_LMENU;
        case SemanticKey::RightAlt:           return VK_RMENU;
        case SemanticKey::LeftMeta:           return VK_LWIN;
        case SemanticKey::RightMeta:          return VK_RWIN;
        case SemanticKey::F1:                 return VK_F1;
        case SemanticKey::F2:                 return VK_F2;
        case SemanticKey::F3:                 return VK_F3;
        case SemanticKey::F4:                 return VK_F4;
        case SemanticKey::F5:                 return VK_F5;
        case SemanticKey::F6:                 return VK_F6;
        case SemanticKey::F7:                 return VK_F7;
        case SemanticKey::F8:                 return VK_F8;
        case SemanticKey::F9:                 return VK_F9;
        case SemanticKey::F10:                return VK_F10;
        case SemanticKey::F11:                return VK_F11;
        case SemanticKey::F12:                return VK_F12;
        case SemanticKey::VolumeUp:           return VK_VOLUME_UP;
        case SemanticKey::VolumeDown:         return VK_VOLUME_DOWN;
        case SemanticKey::VolumeMute:         return VK_VOLUME_MUTE;
        case SemanticKey::MediaPlayPause:     return VK_MEDIA_PLAY_PAUSE;
        case SemanticKey::MediaNext:          return VK_MEDIA_NEXT_TRACK;
        case SemanticKey::MediaPrev:          return VK_MEDIA_PREV_TRACK;
        default:                              return 0;
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Constructor / Destructor
// ─────────────────────────────────────────────────────────────────────────────

Win32Backend::Win32Backend() {
    refresh_metrics();
}

Win32Backend::~Win32Backend() {
    shutdown();
}

void Win32Backend::refresh_metrics() {
    m_screen_w  = GetSystemMetrics(SM_CXVIRTUALSCREEN);
    m_screen_h  = GetSystemMetrics(SM_CYVIRTUALSCREEN);
    m_screen_ox = GetSystemMetrics(SM_XVIRTUALSCREEN);
    m_screen_oy = GetSystemMetrics(SM_YVIRTUALSCREEN);

    if (m_screen_w <= 0 || m_screen_h <= 0) {
        m_screen_ox = 0;
        m_screen_oy = 0;
        m_screen_w  = std::max(1, GetSystemMetrics(SM_CXSCREEN));
        m_screen_h  = std::max(1, GetSystemMetrics(SM_CYSCREEN));
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Capabilities
// ─────────────────────────────────────────────────────────────────────────────

BackendCapabilities Win32Backend::capabilities() const {
    return {
        BackendCapability::PointerMove,
        BackendCapability::LeftButton,
        BackendCapability::RightButton,
        BackendCapability::MiddleButton,
        BackendCapability::VerticalScroll,
        BackendCapability::HorizontalScroll,
        BackendCapability::KeyboardInput,
        BackendCapability::GlobalPhysicalInputMonitor,
        BackendCapability::EmergencyHotkey,
        BackendCapability::MultiDisplayGeometry,
    };
}

// ─────────────────────────────────────────────────────────────────────────────
// Displays
// ─────────────────────────────────────────────────────────────────────────────

Result<std::vector<DisplayInfo>> Win32Backend::displays() {
    std::lock_guard<std::mutex> lock(m_mutex);
    refresh_metrics();

    std::vector<DisplayInfo> result;
    DisplayInfo primary;
    primary.id           = "primary";
    primary.origin_x     = static_cast<double>(m_screen_ox);
    primary.origin_y     = static_cast<double>(m_screen_oy);
    primary.width        = static_cast<double>(m_screen_w);
    primary.height       = static_cast<double>(m_screen_h);
    primary.scale_factor = 1.0; // DPI-aware — physical pixel space
    primary.primary      = true;
    result.push_back(primary);
    return Result<std::vector<DisplayInfo>>::ok(std::move(result));
}

// ─────────────────────────────────────────────────────────────────────────────
// Pointer movement
// ─────────────────────────────────────────────────────────────────────────────

Result<void> Win32Backend::send_mouse_input(uint32_t flags, int32_t dx, int32_t dy, uint32_t data) {
    INPUT input{};
    input.type       = INPUT_MOUSE;
    input.mi.dx      = static_cast<LONG>(dx);
    input.mi.dy      = static_cast<LONG>(dy);
    input.mi.dwFlags = static_cast<DWORD>(flags);
    input.mi.mouseData = static_cast<DWORD>(data);

    const UINT sent = SendInput(1, &input, sizeof(INPUT));
    if (sent != 1) {
        return Result<void>::fail(
            "[Win32Backend] SendInput failed. GetLastError=" + std::to_string(GetLastError())
        );
    }
    return Result<void>::ok();
}

Result<void> Win32Backend::move_to(const PointerTarget& target) {
    std::lock_guard<std::mutex> lock(m_mutex);

    const double nx = std::clamp(target.normalized_x, 0.0, 1.0);
    const double ny = std::clamp(target.normalized_y, 0.0, 1.0);

    // Convert normalized → virtual-desktop pixel → SendInput normalized (0–65535)
    const int64_t min_x  = m_screen_ox;
    const int64_t min_y  = m_screen_oy;
    const int64_t denom_x = std::max<int64_t>(1, static_cast<int64_t>(m_screen_w) - 1);
    const int64_t denom_y = std::max<int64_t>(1, static_cast<int64_t>(m_screen_h) - 1);

    // normalized [0,1] → pixel → SendInput space [0, 65535]
    const int64_t pixel_x = static_cast<int64_t>(nx * static_cast<double>(m_screen_w - 1));
    const int64_t pixel_y = static_cast<int64_t>(ny * static_cast<double>(m_screen_h - 1));

    const int32_t si_x = static_cast<int32_t>((pixel_x * 65535LL + denom_x / 2) / denom_x);
    const int32_t si_y = static_cast<int32_t>((pixel_y * 65535LL + denom_y / 2) / denom_y);

    return send_mouse_input(
        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
        si_x, si_y
    );
}

Result<void> Win32Backend::move_by(double dx, double dy) {
    std::lock_guard<std::mutex> lock(m_mutex);
    return send_mouse_input(MOUSEEVENTF_MOVE,
        static_cast<int32_t>(dx),
        static_cast<int32_t>(dy));
}

// ─────────────────────────────────────────────────────────────────────────────
// Mouse buttons
// ─────────────────────────────────────────────────────────────────────────────

Result<void> Win32Backend::set_button(MouseButton button, bool down) {
    std::lock_guard<std::mutex> lock(m_mutex);

    auto key = static_cast<uint8_t>(button);
    bool already_in_state = down
        ? (m_buttons_down.count(key) > 0)
        : (m_buttons_down.count(key) == 0);
    if (already_in_state) return Result<void>::ok();

    uint32_t flag = 0;
    switch (button) {
        case MouseButton::Left:
            flag = down ? MOUSEEVENTF_LEFTDOWN   : MOUSEEVENTF_LEFTUP;   break;
        case MouseButton::Right:
            flag = down ? MOUSEEVENTF_RIGHTDOWN  : MOUSEEVENTF_RIGHTUP;  break;
        case MouseButton::Middle:
            flag = down ? MOUSEEVENTF_MIDDLEDOWN : MOUSEEVENTF_MIDDLEUP; break;
        default:
            return Result<void>::fail("[Win32Backend] Unknown mouse button");
    }

    auto res = send_mouse_input(flag);
    if (res.is_error()) return res;

    if (down) {
        m_buttons_down.insert(key);
    } else {
        m_buttons_down.erase(key);
    }
    return Result<void>::ok();
}

// ─────────────────────────────────────────────────────────────────────────────
// Scroll
// ─────────────────────────────────────────────────────────────────────────────

Result<void> Win32Backend::scroll(double horizontal, double vertical) {
    std::lock_guard<std::mutex> lock(m_mutex);

    Result<void> last = Result<void>::ok();

    if (vertical != 0.0) {
        // WHEEL_DELTA = 120; positive = scroll up
        const int32_t data = static_cast<int32_t>(vertical * 120.0);
        last = send_mouse_input(MOUSEEVENTF_WHEEL, 0, 0, static_cast<uint32_t>(data));
    }
    if (horizontal != 0.0) {
        const int32_t data = static_cast<int32_t>(horizontal * 120.0);
        auto res = send_mouse_input(MOUSEEVENTF_HWHEEL, 0, 0, static_cast<uint32_t>(data));
        if (res.is_error()) last = res;
    }
    return last;
}

// ─────────────────────────────────────────────────────────────────────────────
// Keyboard
// ─────────────────────────────────────────────────────────────────────────────

Result<void> Win32Backend::send_key_input(uint16_t vk, bool key_up) {
    if (vk == 0) return Result<void>::fail("[Win32Backend] Unknown VK code");

    INPUT input{};
    input.type     = INPUT_KEYBOARD;
    input.ki.wVk   = static_cast<WORD>(vk);
    input.ki.dwFlags = key_up ? KEYEVENTF_KEYUP : 0;

    const UINT sent = SendInput(1, &input, sizeof(INPUT));
    if (sent != 1) {
        return Result<void>::fail(
            "[Win32Backend] SendInput (key) failed. GetLastError=" + std::to_string(GetLastError())
        );
    }
    return Result<void>::ok();
}

Result<void> Win32Backend::key_action(const KeyAction& action) {
    std::lock_guard<std::mutex> lock(m_mutex);

    // Helper: press mods (by VK), press+release key (by VK), release mods in reverse.
    // This bypasses semantic_to_vk for composite Win32-specific letter keys.
    auto run_vk_chord = [&](std::initializer_list<uint16_t> mod_vks, uint16_t key_vk) -> Result<void> {
        std::vector<uint16_t> pressed;
        for (uint16_t mv : mod_vks) {
            auto r = send_key_input(mv, false);
            (void)r; // best-effort
            pressed.push_back(mv);
        }
        auto r = send_key_input(key_vk, false);
        if (r.is_error()) {
            for (auto it = pressed.rbegin(); it != pressed.rend(); ++it) send_key_input(*it, true);
            return r;
        }
        send_key_input(key_vk, true);
        for (auto it = pressed.rbegin(); it != pressed.rend(); ++it) send_key_input(*it, true);
        return Result<void>::ok();
    };

    // Composite system actions — use VK codes directly to avoid adding letter
    // keys to the SemanticKey enum (which is meant for semantic actions only).
    switch (action.key) {
        case SemanticKey::VirtualDesktopNext:
            // Ctrl+Win+Right
            return run_vk_chord({VK_LCONTROL, VK_LWIN}, VK_RIGHT);
        case SemanticKey::VirtualDesktopPrev:
            // Ctrl+Win+Left
            return run_vk_chord({VK_LCONTROL, VK_LWIN}, VK_LEFT);
        case SemanticKey::WindowSwitcher:
            // Alt+Tab
            return run_vk_chord({VK_LMENU}, VK_TAB);
        case SemanticKey::ShowDesktop:
            // Win+D
            return run_vk_chord({VK_LWIN}, 'D');
        case SemanticKey::TaskView:
            // Win+Tab
            return run_vk_chord({VK_LWIN}, VK_TAB);
        case SemanticKey::WindowClose:
            // Alt+F4
            return run_vk_chord({VK_LMENU}, VK_F4);
        case SemanticKey::Screenshot:
            // Win+Shift+S
            return run_vk_chord({VK_LWIN, VK_LSHIFT}, 'S');
        default: break;
    }

    // Press modifiers
    for (const SemanticKey& mod : action.modifiers) {
        uint16_t vk = semantic_to_vk(mod);
        if (vk == 0) continue;
        send_key_input(vk, false);
        m_keys_down.insert(vk);
    }

    // Main key
    uint16_t vk = semantic_to_vk(action.key);
    if (vk == 0) return Result<void>::fail("[Win32Backend] Unknown SemanticKey");

    auto r = send_key_input(vk, !action.down);
    if (action.down) {
        m_keys_down.insert(vk);
    } else {
        m_keys_down.erase(vk);
    }

    // Release modifiers in reverse
    for (auto it = action.modifiers.rbegin(); it != action.modifiers.rend(); ++it) {
        uint16_t mvk = semantic_to_vk(*it);
        if (mvk) {
            send_key_input(mvk, true);
            m_keys_down.erase(mvk);
        }
    }

    return r;
}

// ─────────────────────────────────────────────────────────────────────────────
// Safety
// ─────────────────────────────────────────────────────────────────────────────

Result<void> Win32Backend::release_all() noexcept {
    // Called without holding the lock to avoid deadlock in destructor scenarios.
    // We copy tracked state, then clear.
    std::vector<uint8_t>  btns;
    std::vector<uint16_t> keys;
    {
        std::lock_guard<std::mutex> lock(m_mutex);
        btns = std::vector<uint8_t>(m_buttons_down.begin(), m_buttons_down.end());
        keys = std::vector<uint16_t>(m_keys_down.begin(), m_keys_down.end());
    }

    bool all_ok = true;

    for (uint8_t b : btns) {
        uint32_t flag = 0;
        switch (static_cast<MouseButton>(b)) {
            case MouseButton::Left:   flag = MOUSEEVENTF_LEFTUP;   break;
            case MouseButton::Right:  flag = MOUSEEVENTF_RIGHTUP;  break;
            case MouseButton::Middle: flag = MOUSEEVENTF_MIDDLEUP; break;
            default: continue;
        }
        INPUT input{};
        input.type = INPUT_MOUSE;
        input.mi.dwFlags = static_cast<DWORD>(flag);
        if (SendInput(1, &input, sizeof(INPUT)) != 1) all_ok = false;
    }

    for (uint16_t vk : keys) {
        INPUT input{};
        input.type    = INPUT_KEYBOARD;
        input.ki.wVk  = static_cast<WORD>(vk);
        input.ki.dwFlags = KEYEVENTF_KEYUP;
        if (SendInput(1, &input, sizeof(INPUT)) != 1) all_ok = false;
    }

    {
        std::lock_guard<std::mutex> lock(m_mutex);
        m_buttons_down.clear();
        m_keys_down.clear();
    }

    return all_ok
        ? Result<void>::ok()
        : Result<void>::fail("[Win32Backend] release_all: one or more releases failed");
}

Result<void> Win32Backend::shutdown() noexcept {
    return release_all();
}

// ─────────────────────────────────────────────────────────────────────────────
// Cursor position query
// ─────────────────────────────────────────────────────────────────────────────

Result<PointerTarget> Win32Backend::get_cursor_position() {
    POINT pt{};
    if (!GetCursorPos(&pt)) {
        return Result<PointerTarget>::fail(
            "[Win32Backend] GetCursorPos failed. GetLastError=" + std::to_string(GetLastError())
        );
    }

    std::lock_guard<std::mutex> lock(m_mutex);
    const double nx = static_cast<double>(pt.x - m_screen_ox)
                      / static_cast<double>(std::max(1, m_screen_w - 1));
    const double ny = static_cast<double>(pt.y - m_screen_oy)
                      / static_cast<double>(std::max(1, m_screen_h - 1));

    return Result<PointerTarget>::ok({"primary",
        std::clamp(nx, 0.0, 1.0),
        std::clamp(ny, 0.0, 1.0)});
}

} // namespace windows
} // namespace platform
} // namespace gestureflow

#endif // _WIN32
