/**
 * @file platform/windows/Win32Backend.cpp
 * @brief Win32 implementation of IInputBackend.
 *
 * Implements:
 *   - Physical monitor enumeration via EnumDisplayMonitors + GetMonitorInfoW
 *   - Negative monitor origin and multi-monitor coordinate mapping to SendInput [0, 65535]
 *   - Atomic keyboard chords with modifier error rollback + persistent key tracking
 *   - Per-monitor normalized cursor read-back via GetCursorPos
 */

#ifdef _WIN32

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include "platform/windows/Win32Backend.hpp"
#include <algorithm>
#include <cmath>
#include <iostream>
#include <string>
#include <vector>

namespace gestureflow {
namespace platform {
namespace windows {

namespace {

struct MonitorEnumContext {
    std::vector<DisplayInfo> monitors;
    int index = 0;
};

BOOL CALLBACK monitor_enum_proc(HMONITOR hMon, HDC /*hdc*/, LPRECT /*rc*/, LPARAM data) {
    auto* ctx = reinterpret_cast<MonitorEnumContext*>(data);
    MONITORINFOEXA mi{};
    mi.cbSize = sizeof(MONITORINFOEXA);
    if (!GetMonitorInfoA(hMon, &mi)) {
        return TRUE;
    }

    const bool is_primary = (mi.dwFlags & MONITORINFOF_PRIMARY) != 0;
    const double ox = static_cast<double>(mi.rcMonitor.left);
    const double oy = static_cast<double>(mi.rcMonitor.top);
    const double w  = static_cast<double>(std::max<LONG>(1, mi.rcMonitor.right  - mi.rcMonitor.left));
    const double h  = static_cast<double>(std::max<LONG>(1, mi.rcMonitor.bottom - mi.rcMonitor.top));

    // Query logical vs physical DPI scale if shcore is loaded
    double scale = 1.0;
    HDC screen_dc = GetDC(nullptr);
    if (screen_dc) {
        int dpi_x = GetDeviceCaps(screen_dc, LOGPIXELSX);
        if (dpi_x > 0) {
            scale = static_cast<double>(dpi_x) / 96.0;
        }
        ReleaseDC(nullptr, screen_dc);
    }

    DisplayInfo info;
    info.id           = is_primary ? "primary" : ("display_" + std::to_string(ctx->index));
    info.origin_x     = ox;
    info.origin_y     = oy;
    info.width        = w;
    info.height       = h;
    info.scale_factor = scale;
    info.primary      = is_primary;
    ctx->monitors.push_back(std::move(info));
    ++ctx->index;
    return TRUE;
}

} // anonymous namespace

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
    std::lock_guard<std::mutex> lock(m_mutex);
    refresh_metrics_locked();
}

Win32Backend::~Win32Backend() {
    shutdown();
}

void Win32Backend::refresh_metrics_locked() {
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

    MonitorEnumContext ctx;
    EnumDisplayMonitors(nullptr, nullptr, monitor_enum_proc, reinterpret_cast<LPARAM>(&ctx));

    // Place primary display first for deterministic ordering
    std::sort(ctx.monitors.begin(), ctx.monitors.end(), [](const DisplayInfo& a, const DisplayInfo& b) {
        if (a.primary != b.primary) return a.primary > b.primary;
        return a.id < b.id;
    });

    if (ctx.monitors.empty()) {
        DisplayInfo fallback;
        fallback.id           = "primary";
        fallback.origin_x     = static_cast<double>(m_screen_ox);
        fallback.origin_y     = static_cast<double>(m_screen_oy);
        fallback.width        = static_cast<double>(m_screen_w);
        fallback.height       = static_cast<double>(m_screen_h);
        fallback.scale_factor = 1.0;
        fallback.primary      = true;
        ctx.monitors.push_back(std::move(fallback));
    }
    m_displays = std::move(ctx.monitors);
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
        BackendCapability::CursorPositionReadback,
        BackendCapability::EmergencyHotkey,
        BackendCapability::MultiDisplayGeometry,
    };
}

// ─────────────────────────────────────────────────────────────────────────────
// Displays
// ─────────────────────────────────────────────────────────────────────────────

Result<std::vector<DisplayInfo>> Win32Backend::displays() {
    std::lock_guard<std::mutex> lock(m_mutex);
    refresh_metrics_locked();
    return Result<std::vector<DisplayInfo>>::ok(m_displays);
}

// ─────────────────────────────────────────────────────────────────────────────
// Pointer movement
// ─────────────────────────────────────────────────────────────────────────────

Result<void> Win32Backend::send_mouse_input(uint32_t flags, int32_t dx, int32_t dy, uint32_t data) {
    INPUT input{};
    input.type         = INPUT_MOUSE;
    input.mi.dx        = static_cast<LONG>(dx);
    input.mi.dy        = static_cast<LONG>(dy);
    input.mi.dwFlags   = static_cast<DWORD>(flags);
    input.mi.mouseData = static_cast<DWORD>(data);

    const UINT sent = SendInput(1, &input, sizeof(INPUT));
    if (sent != 1) {
        return Result<void>::fail(
            "[Win32Backend] SendInput failed. GetLastError=" + std::to_string(GetLastError()),
            ResultStatus::BACKEND_FAILURE
        );
    }
    return Result<void>::ok();
}

Result<void> Win32Backend::move_to(const PointerTarget& target) {
    std::lock_guard<std::mutex> lock(m_mutex);
    refresh_metrics_locked();

    if (!std::isfinite(target.normalized_x) || !std::isfinite(target.normalized_y) ||
        target.normalized_x < 0.0 || target.normalized_x > 1.0 ||
        target.normalized_y < 0.0 || target.normalized_y > 1.0) {
        return Result<void>::fail("[Win32Backend] Coordinates out of [0,1] bounds", ResultStatus::INVALID_REQUEST);
    }

    const double nx = std::clamp(target.normalized_x, 0.0, 1.0);
    const double ny = std::clamp(target.normalized_y, 0.0, 1.0);

    double disp_ox = static_cast<double>(m_screen_ox);
    double disp_oy = static_cast<double>(m_screen_oy);
    double disp_w  = static_cast<double>(m_screen_w);
    double disp_h  = static_cast<double>(m_screen_h);

    const std::string req_id = target.display_id.empty() ? "primary" : target.display_id;
    if (req_id != "virtual") {
        bool found = false;
        for (const auto& d : m_displays) {
            if (d.id == req_id || (req_id == "primary" && d.primary)) {
                disp_ox = d.origin_x;
                disp_oy = d.origin_y;
                disp_w  = d.width;
                disp_h  = d.height;
                found   = true;
                break;
            }
        }
        if (!found) {
            return Result<void>::fail(
                "[Win32Backend] Unknown display_id: " + req_id,
                ResultStatus::INVALID_REQUEST
            );
        }
    }

    // Target physical pixel in virtual desktop space (supports negative monitor origins)
    const double target_px = disp_ox + nx * std::max(0.0, disp_w - 1.0);
    const double target_py = disp_oy + ny * std::max(0.0, disp_h - 1.0);

    const double v_denom_x = std::max(1.0, static_cast<double>(m_screen_w - 1));
    const double v_denom_y = std::max(1.0, static_cast<double>(m_screen_h - 1));

    const double rel_vx = std::clamp((target_px - static_cast<double>(m_screen_ox)) / v_denom_x, 0.0, 1.0);
    const double rel_vy = std::clamp((target_py - static_cast<double>(m_screen_oy)) / v_denom_y, 0.0, 1.0);

    const int32_t si_x = static_cast<int32_t>(std::llround(rel_vx * 65535.0));
    const int32_t si_y = static_cast<int32_t>(std::llround(rel_vy * 65535.0));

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
            return Result<void>::fail("[Win32Backend] Unknown mouse button", ResultStatus::INVALID_REQUEST);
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

    if (vertical != 0.0) {
        const int32_t data = static_cast<int32_t>(vertical * 120.0);
        auto res = send_mouse_input(MOUSEEVENTF_WHEEL, 0, 0, static_cast<uint32_t>(data));
        if (res.is_error()) return res;
    }
    if (horizontal != 0.0) {
        const int32_t data = static_cast<int32_t>(horizontal * 120.0);
        auto res = send_mouse_input(MOUSEEVENTF_HWHEEL, 0, 0, static_cast<uint32_t>(data));
        if (res.is_error()) return res;
    }
    return Result<void>::ok();
}

// ─────────────────────────────────────────────────────────────────────────────
// Keyboard
// ─────────────────────────────────────────────────────────────────────────────

Result<void> Win32Backend::send_key_input(uint16_t vk, bool key_up) {
    if (vk == 0) return Result<void>::fail("[Win32Backend] Unknown VK code", ResultStatus::INVALID_REQUEST);

    INPUT input{};
    input.type       = INPUT_KEYBOARD;
    input.ki.wVk     = static_cast<WORD>(vk);
    input.ki.dwFlags = key_up ? KEYEVENTF_KEYUP : 0;

    const UINT sent = SendInput(1, &input, sizeof(INPUT));
    if (sent != 1) {
        return Result<void>::fail(
            "[Win32Backend] SendInput (key) failed. GetLastError=" + std::to_string(GetLastError()),
            ResultStatus::BACKEND_FAILURE
        );
    }
    return Result<void>::ok();
}

Result<void> Win32Backend::key_action(const KeyAction& action) {
    std::lock_guard<std::mutex> lock(m_mutex);

    auto run_vk_chord = [&](std::initializer_list<uint16_t> mod_vks, uint16_t key_vk) -> Result<void> {
        std::vector<uint16_t> pressed;
        for (uint16_t mv : mod_vks) {
            auto r = send_key_input(mv, false);
            if (r.is_error()) {
                for (auto it = pressed.rbegin(); it != pressed.rend(); ++it) {
                    send_key_input(*it, true);
                    m_keys_down.erase(*it);
                }
                return r;
            }
            m_keys_down.insert(mv);
            pressed.push_back(mv);
        }
        auto r_down = send_key_input(key_vk, false);
        if (r_down.is_error()) {
            for (auto it = pressed.rbegin(); it != pressed.rend(); ++it) {
                send_key_input(*it, true);
                m_keys_down.erase(*it);
            }
            return r_down;
        }
        m_keys_down.insert(key_vk);
        auto r_up = send_key_input(key_vk, true);
        m_keys_down.erase(key_vk);
        for (auto it = pressed.rbegin(); it != pressed.rend(); ++it) {
            send_key_input(*it, true);
            m_keys_down.erase(*it);
        }
        return r_up;
    };

    switch (action.key) {
        case SemanticKey::VirtualDesktopNext:
            return run_vk_chord({VK_LCONTROL, VK_LWIN}, VK_RIGHT);
        case SemanticKey::VirtualDesktopPrev:
            return run_vk_chord({VK_LCONTROL, VK_LWIN}, VK_LEFT);
        case SemanticKey::WindowSwitcher:
            return run_vk_chord({VK_LMENU}, VK_TAB);
        case SemanticKey::ShowDesktop:
            return run_vk_chord({VK_LWIN}, 'D');
        case SemanticKey::TaskView:
            return run_vk_chord({VK_LWIN}, VK_TAB);
        case SemanticKey::WindowClose:
            return run_vk_chord({VK_LMENU}, VK_F4);
        case SemanticKey::Screenshot:
            return run_vk_chord({VK_LWIN, VK_LSHIFT}, 'S');
        default: break;
    }

    // Validate main key and every modifier upfront
    uint16_t main_vk = semantic_to_vk(action.key);
    if (main_vk == 0) {
        return Result<void>::fail("[Win32Backend] Unknown SemanticKey", ResultStatus::INVALID_REQUEST);
    }

    std::vector<uint16_t> mod_vks;
    std::unordered_set<uint16_t> seen_mods;
    for (SemanticKey mod : action.modifiers) {
        if (!is_modifier_key(mod)) {
            return Result<void>::fail("[Win32Backend] Non-modifier in modifiers", ResultStatus::INVALID_REQUEST);
        }
        uint16_t mvk = semantic_to_vk(mod);
        if (mvk == 0) {
            return Result<void>::fail("[Win32Backend] Unknown modifier key", ResultStatus::INVALID_REQUEST);
        }
        if (!seen_mods.insert(mvk).second) {
            return Result<void>::fail("[Win32Backend] Duplicate modifier key", ResultStatus::INVALID_REQUEST);
        }
        mod_vks.push_back(mvk);
    }

    if (action.atomic_chord) {
        std::vector<uint16_t> pressed_mods;
        for (uint16_t mvk : mod_vks) {
            auto r = send_key_input(mvk, false);
            if (r.is_error()) {
                for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
                    send_key_input(*it, true);
                    m_keys_down.erase(*it);
                }
                return r;
            }
            m_keys_down.insert(mvk);
            pressed_mods.push_back(mvk);
        }

        auto r_down = send_key_input(main_vk, false);
        if (r_down.is_error()) {
            for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
                send_key_input(*it, true);
                m_keys_down.erase(*it);
            }
            return r_down;
        }
        m_keys_down.insert(main_vk);

        auto r_up = send_key_input(main_vk, true);
        m_keys_down.erase(main_vk);

        for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
            send_key_input(*it, true);
            m_keys_down.erase(*it);
        }
        return r_up;
    }

    // Persistent key press or release
    if (action.down) {
        std::vector<uint16_t> pressed_mods;
        for (uint16_t mvk : mod_vks) {
            auto r = send_key_input(mvk, false);
            if (r.is_error()) {
                for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
                    send_key_input(*it, true);
                    m_keys_down.erase(*it);
                }
                return r;
            }
            m_keys_down.insert(mvk);
            pressed_mods.push_back(mvk);
        }
        auto r = send_key_input(main_vk, false);
        if (r.is_error()) {
            for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
                send_key_input(*it, true);
                m_keys_down.erase(*it);
            }
            return r;
        }
        m_keys_down.insert(main_vk);
        return Result<void>::ok();
    } else {
        auto r = send_key_input(main_vk, true);
        m_keys_down.erase(main_vk);
        for (auto it = mod_vks.rbegin(); it != mod_vks.rend(); ++it) {
            send_key_input(*it, true);
            m_keys_down.erase(*it);
        }
        return r;
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Safety
// ─────────────────────────────────────────────────────────────────────────────

Result<void> Win32Backend::release_all() noexcept {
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
        input.type       = INPUT_MOUSE;
        input.mi.dwFlags = static_cast<DWORD>(flag);
        if (SendInput(1, &input, sizeof(INPUT)) != 1) all_ok = false;
    }

    for (uint16_t vk : keys) {
        INPUT input{};
        input.type       = INPUT_KEYBOARD;
        input.ki.wVk     = static_cast<WORD>(vk);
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
        : Result<void>::fail("[Win32Backend] release_all: one or more releases failed", ResultStatus::BACKEND_FAILURE);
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
            "[Win32Backend] GetCursorPos failed. GetLastError=" + std::to_string(GetLastError()),
            ResultStatus::BACKEND_FAILURE
        );
    }

    std::lock_guard<std::mutex> lock(m_mutex);
    refresh_metrics_locked();

    const double px = static_cast<double>(pt.x);
    const double py = static_cast<double>(pt.y);

    for (const auto& d : m_displays) {
        if (px >= d.origin_x && px < d.origin_x + d.width &&
            py >= d.origin_y && py < d.origin_y + d.height) {
            const double nx = (px - d.origin_x) / std::max(1.0, d.width - 1.0);
            const double ny = (py - d.origin_y) / std::max(1.0, d.height - 1.0);
            return Result<PointerTarget>::ok({
                d.id,
                std::clamp(nx, 0.0, 1.0),
                std::clamp(ny, 0.0, 1.0)
            });
        }
    }

    const double nx = (px - static_cast<double>(m_screen_ox))
                      / static_cast<double>(std::max(1, m_screen_w - 1));
    const double ny = (py - static_cast<double>(m_screen_oy))
                      / static_cast<double>(std::max(1, m_screen_h - 1));

    return Result<PointerTarget>::ok({"primary",
        std::clamp(nx, 0.0, 1.0),
        std::clamp(ny, 0.0, 1.0)});
}

} // namespace windows
} // namespace platform
} // namespace gestureflow

#endif // _WIN32
