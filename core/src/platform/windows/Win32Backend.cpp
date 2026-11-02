/**
 * @file platform/windows/Win32Backend.cpp
 * @brief Win32 implementation of IInputBackend.
 *
 * Implements (Phase 2.2 §7):
 *   - Early Per-Monitor DPI Awareness V2 initialization with graceful fallbacks
 *     (SetProcessDpiAwarenessContext -> SetProcessDpiAwareness -> SetProcessDPIAware)
 *     and ERROR_ACCESS_DENIED handling when already configured.
 *   - Per-monitor DPI querying via Shcore.dll!GetDpiForMonitor (MDT_EFFECTIVE_DPI)
 *     rather than global primary-monitor GetDeviceCaps.
 *   - Physical monitor enumeration via EnumDisplayMonitors + GetMonitorInfoA.
 *   - Coherent coordinate mapping via DisplayMath.hpp supporting mixed-DPI
 *     monitors and negative secondary-monitor origins without double scaling.
 */

#ifdef _WIN32

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include "platform/DisplayMath.hpp"
#include "platform/windows/Win32Backend.hpp"
#include <algorithm>
#include <atomic>
#include <cmath>
#include <iostream>
#include <string>
#include <vector>

namespace gestureflow {
namespace platform {
namespace windows {

#if defined(GESTUREFLOW_TESTING)
namespace {
std::atomic<bool> g_test_emulate_sendinput{false};
std::atomic<int> g_test_fail_key_ups{0};
std::atomic<int> g_test_fail_mouse_ups{0};
std::atomic<int> g_test_key_up_attempts{0};
std::atomic<int> g_test_mouse_up_attempts{0};

bool consume_test_failure(std::atomic<int>& remaining) noexcept {
    int current = remaining.load(std::memory_order_relaxed);
    while (current > 0) {
        if (remaining.compare_exchange_weak(
                current, current - 1,
                std::memory_order_relaxed,
                std::memory_order_relaxed)) {
            return true;
        }
    }
    return false;
}
} // namespace

void configure_test_sendinput(
    bool emulate_success,
    int fail_next_key_ups,
    int fail_next_mouse_ups
) noexcept {
    g_test_fail_key_ups.store(std::max(0, fail_next_key_ups), std::memory_order_relaxed);
    g_test_fail_mouse_ups.store(std::max(0, fail_next_mouse_ups), std::memory_order_relaxed);
    g_test_key_up_attempts.store(0, std::memory_order_relaxed);
    g_test_mouse_up_attempts.store(0, std::memory_order_relaxed);
    g_test_emulate_sendinput.store(emulate_success, std::memory_order_relaxed);
}

int test_key_up_attempts() noexcept {
    return g_test_key_up_attempts.load(std::memory_order_relaxed);
}

int test_mouse_up_attempts() noexcept {
    return g_test_mouse_up_attempts.load(std::memory_order_relaxed);
}
#endif

DpiAwarenessLevel establish_dpi_awareness() noexcept {
    // 1. Try Windows 10 1703+ SetProcessDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
    if (HMODULE user32 = GetModuleHandleW(L"user32.dll")) {
        using SetDpiContextFn = BOOL(WINAPI*)(HANDLE);
        auto fn = reinterpret_cast<SetDpiContextFn>(
            GetProcAddress(user32, "SetProcessDpiAwarenessContext")
        );
        if (fn != nullptr) {
            // DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 is ((HANDLE)-4)
            const HANDLE pm_v2 = reinterpret_cast<HANDLE>(static_cast<intptr_t>(-4));
            if (fn(pm_v2)) {
                return DpiAwarenessLevel::PerMonitorV2;
            }
            if (GetLastError() == ERROR_ACCESS_DENIED) {
                return DpiAwarenessLevel::AlreadyConfigured;
            }
            // Fallback to DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE ((HANDLE)-3)
            const HANDLE pm_v1 = reinterpret_cast<HANDLE>(static_cast<intptr_t>(-3));
            if (fn(pm_v1)) {
                return DpiAwarenessLevel::PerMonitorV1;
            }
        }
    }

    // 2. Fallback to Windows 8.1+ Shcore.dll!SetProcessDpiAwareness(PROCESS_PER_MONITOR_DPI_AWARE = 2)
    if (HMODULE shcore = LoadLibraryW(L"shcore.dll")) {
        using SetProcDpiAwarenessFn = HRESULT(WINAPI*)(int);
        auto fn = reinterpret_cast<SetProcDpiAwarenessFn>(
            GetProcAddress(shcore, "SetProcessDpiAwareness")
        );
        if (fn != nullptr) {
            HRESULT hr = fn(2); // PROCESS_PER_MONITOR_DPI_AWARE
            if (SUCCEEDED(hr)) {
                return DpiAwarenessLevel::PerMonitorV1;
            }
            if (hr == E_ACCESSDENIED) {
                return DpiAwarenessLevel::AlreadyConfigured;
            }
        }
    }

    // 3. Fallback to Vista+ SetProcessDPIAware()
    if (SetProcessDPIAware()) {
        return DpiAwarenessLevel::SystemDpiAware;
    }
    return DpiAwarenessLevel::Unsupported;
}

namespace {

// Query monitor-specific effective DPI via Shcore.dll!GetDpiForMonitor (MDT_EFFECTIVE_DPI = 0).
double query_monitor_scale_factor(HMONITOR hMon) noexcept {
    static HMODULE shcore = LoadLibraryW(L"shcore.dll");
    if (shcore != nullptr) {
        using GetDpiForMonitorFn = HRESULT(WINAPI*)(HMONITOR, int, UINT*, UINT*);
        static auto get_dpi_fn = reinterpret_cast<GetDpiForMonitorFn>(
            GetProcAddress(shcore, "GetDpiForMonitor")
        );
        if (get_dpi_fn != nullptr) {
            UINT dpi_x = 96;
            UINT dpi_y = 96;
            // MDT_EFFECTIVE_DPI = 0
            if (SUCCEEDED(get_dpi_fn(hMon, 0, &dpi_x, &dpi_y)) && dpi_x > 0) {
                return static_cast<double>(dpi_x) / 96.0;
            }
        }
    }

    // Fallback if Shcore.dll is unavailable
    double scale = 1.0;
    if (HDC screen_dc = GetDC(nullptr)) {
        int dpi_x = GetDeviceCaps(screen_dc, LOGPIXELSX);
        if (dpi_x > 0) {
            scale = static_cast<double>(dpi_x) / 96.0;
        }
        ReleaseDC(nullptr, screen_dc);
    }
    return scale;
}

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
    const double scale = query_monitor_scale_factor(hMon);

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
    // Establish Per-Monitor DPI Awareness V2 BEFORE querying any display metrics (§7)
    establish_dpi_awareness();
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
#if defined(GESTUREFLOW_TESTING)
    const bool is_release = (flags & (MOUSEEVENTF_LEFTUP | MOUSEEVENTF_RIGHTUP | MOUSEEVENTF_MIDDLEUP)) != 0;
    if (is_release) {
        g_test_mouse_up_attempts.fetch_add(1, std::memory_order_relaxed);
        if (consume_test_failure(g_test_fail_mouse_ups)) {
            return Result<void>::fail(
                "[Win32Backend test] Simulated mouse-button release failure",
                ResultStatus::BACKEND_FAILURE
            );
        }
        if (g_test_emulate_sendinput.load(std::memory_order_relaxed)) {
            return Result<void>::ok();
        }
    } else if (g_test_emulate_sendinput.load(std::memory_order_relaxed)) {
        return Result<void>::ok();
    }
#endif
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

    const VirtualDesktopBounds vdesk{
        static_cast<int64_t>(m_screen_ox),
        static_cast<int64_t>(m_screen_oy),
        std::max<int64_t>(1, static_cast<int64_t>(m_screen_w)),
        std::max<int64_t>(1, static_cast<int64_t>(m_screen_h))
    };

    auto mapped = map_target_to_sendinput(target, m_displays, vdesk);
    if (mapped.is_error()) {
        return Result<void>::fail(mapped.error().message, mapped.status());
    }

    return send_mouse_input(
        MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK,
        mapped.value().sendinput_x,
        mapped.value().sendinput_y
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

#if defined(GESTUREFLOW_TESTING)
    if (key_up) {
        g_test_key_up_attempts.fetch_add(1, std::memory_order_relaxed);
        if (consume_test_failure(g_test_fail_key_ups)) {
            return Result<void>::fail(
                "[Win32Backend test] Simulated key release failure",
                ResultStatus::BACKEND_FAILURE
            );
        }
        if (g_test_emulate_sendinput.load(std::memory_order_relaxed)) {
            return Result<void>::ok();
        }
    } else if (g_test_emulate_sendinput.load(std::memory_order_relaxed)) {
        return Result<void>::ok();
    }
#endif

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

    // Only forget a key after Windows confirms its KEYUP was injected. If release
    // fails, retain it in m_keys_down so release_all() can retry during cleanup.
    auto release_tracked_key = [&](uint16_t vk) -> bool {
        auto released = send_key_input(vk, true);
        if (released.is_error()) {
            return false;
        }
        m_keys_down.erase(vk);
        return true;
    };

    auto run_vk_chord = [&](std::initializer_list<uint16_t> mod_vks, uint16_t key_vk) -> Result<void> {
        std::vector<uint16_t> pressed;
        for (uint16_t mv : mod_vks) {
            auto r = send_key_input(mv, false);
            if (r.is_error()) {
                for (auto it = pressed.rbegin(); it != pressed.rend(); ++it) {
                    (void)release_tracked_key(*it);
                }
                return r;
            }
            m_keys_down.insert(mv);
            pressed.push_back(mv);
        }
        auto r_down = send_key_input(key_vk, false);
        if (r_down.is_error()) {
            for (auto it = pressed.rbegin(); it != pressed.rend(); ++it) {
                (void)release_tracked_key(*it);
            }
            return r_down;
        }
        m_keys_down.insert(key_vk);

        bool releases_ok = release_tracked_key(key_vk);
        for (auto it = pressed.rbegin(); it != pressed.rend(); ++it) {
            releases_ok = release_tracked_key(*it) && releases_ok;
        }
        return releases_ok
            ? Result<void>::ok()
            : Result<void>::fail(
                "[Win32Backend] One or more keys in semantic chord could not be released; retained for retry",
                ResultStatus::BACKEND_FAILURE
            );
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
                    // A failed rollback KEYUP must remain tracked for release_all().
                    (void)release_tracked_key(*it);
                }
                return r;
            }
            m_keys_down.insert(mvk);
            pressed_mods.push_back(mvk);
        }

        auto r_down = send_key_input(main_vk, false);
        if (r_down.is_error()) {
            for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
                // A failed rollback KEYUP must remain tracked for release_all().
                (void)release_tracked_key(*it);
            }
            return r_down;
        }
        m_keys_down.insert(main_vk);

        auto r_up = send_key_input(main_vk, true);
        if (r_up.is_ok()) {
            m_keys_down.erase(main_vk);
        }

        bool modifier_releases_ok = true;
        for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
            auto released = send_key_input(*it, true);
            if (released.is_ok()) {
                m_keys_down.erase(*it);
            } else {
                modifier_releases_ok = false;
            }
        }
        if (r_up.is_error()) {
            return r_up;
        }
        return modifier_releases_ok
            ? Result<void>::ok()
            : Result<void>::fail(
                "[Win32Backend] One or more chord modifiers could not be released; retained for retry",
                ResultStatus::BACKEND_FAILURE
            );
    }

    if (action.down) {
        std::vector<uint16_t> pressed_mods;
        for (uint16_t mvk : mod_vks) {
            auto r = send_key_input(mvk, false);
            if (r.is_error()) {
                for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
                    // A failed rollback KEYUP must remain tracked for release_all().
                    (void)release_tracked_key(*it);
                }
                return r;
            }
            m_keys_down.insert(mvk);
            pressed_mods.push_back(mvk);
        }
        auto r = send_key_input(main_vk, false);
        if (r.is_error()) {
            for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
                // A failed rollback KEYUP must remain tracked for release_all().
                (void)release_tracked_key(*it);
            }
            return r;
        }
        m_keys_down.insert(main_vk);
        return Result<void>::ok();
    } else {
        auto r = send_key_input(main_vk, true);
        if (r.is_ok()) {
            m_keys_down.erase(main_vk);
        }

        bool modifier_releases_ok = true;
        for (auto it = mod_vks.rbegin(); it != mod_vks.rend(); ++it) {
            auto released = send_key_input(*it, true);
            if (released.is_ok()) {
                m_keys_down.erase(*it);
            } else {
                modifier_releases_ok = false;
            }
        }
        if (r.is_error()) {
            return r;
        }
        return modifier_releases_ok
            ? Result<void>::ok()
            : Result<void>::fail(
                "[Win32Backend] One or more key modifiers could not be released; retained for retry",
                ResultStatus::BACKEND_FAILURE
            );
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Safety
// ─────────────────────────────────────────────────────────────────────────────

Result<void> Win32Backend::release_all() noexcept {
    // Keep the backend lock for the complete release pass so a concurrent key/button
    // down cannot be interleaved with the snapshot and then accidentally erased.
    // Failed releases remain tracked and can be retried by the next safety pass.
    std::lock_guard<std::mutex> lock(m_mutex);
    bool all_ok = true;

    for (auto it = m_buttons_down.begin(); it != m_buttons_down.end();) {
        MouseButton button = static_cast<MouseButton>(*it);
        uint32_t flag = 0;
        switch (button) {
            case MouseButton::Left:   flag = MOUSEEVENTF_LEFTUP;   break;
            case MouseButton::Right:  flag = MOUSEEVENTF_RIGHTUP;  break;
            case MouseButton::Middle: flag = MOUSEEVENTF_MIDDLEUP; break;
            default:
                it = m_buttons_down.erase(it);
                continue;
        }
        auto released = send_mouse_input(flag);
        if (released.is_ok()) {
            it = m_buttons_down.erase(it);
        } else {
            all_ok = false;
            ++it;
        }
    }

    for (auto it = m_keys_down.begin(); it != m_keys_down.end();) {
        auto released = send_key_input(*it, true);
        if (released.is_ok()) {
            it = m_keys_down.erase(it);
        } else {
            all_ok = false;
            ++it;
        }
    }

    return all_ok
        ? Result<void>::ok()
        : Result<void>::fail(
            "[Win32Backend] release_all: one or more releases failed; failed inputs remain tracked for retry",
            ResultStatus::BACKEND_FAILURE
        );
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

    const VirtualDesktopBounds vdesk{
        static_cast<int64_t>(m_screen_ox),
        static_cast<int64_t>(m_screen_oy),
        std::max<int64_t>(1, static_cast<int64_t>(m_screen_w)),
        std::max<int64_t>(1, static_cast<int64_t>(m_screen_h))
    };

    return map_cursor_pixel_to_target(
        static_cast<double>(pt.x),
        static_cast<double>(pt.y),
        m_displays,
        vdesk
    );
}

} // namespace windows
} // namespace platform
} // namespace gestureflow

#endif // _WIN32
