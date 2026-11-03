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

namespace {

using SetProcessDpiAwarenessContextFn = BOOL(WINAPI*)(DPI_AWARENESS_CONTEXT);
using SetThreadDpiAwarenessContextFn = DPI_AWARENESS_CONTEXT(WINAPI*)(DPI_AWARENESS_CONTEXT);
using GetThreadDpiAwarenessContextFn = DPI_AWARENESS_CONTEXT(WINAPI*)();
using GetAwarenessFromDpiAwarenessContextFn = DPI_AWARENESS(WINAPI*)(DPI_AWARENESS_CONTEXT);
using AreDpiAwarenessContextsEqualFn = BOOL(WINAPI*)(DPI_AWARENESS_CONTEXT, DPI_AWARENESS_CONTEXT);
using GetDpiForWindowFn = UINT(WINAPI*)(HWND);
using GetDpiForSystemFn = UINT(WINAPI*)();
using GetDpiForMonitorFn = HRESULT(WINAPI*)(HMONITOR, int, UINT*, UINT*);

HMODULE user32_module() noexcept {
    return GetModuleHandleW(L"user32.dll");
}

template <typename Fn>
Fn user32_function(const char* name) noexcept {
    HMODULE module = user32_module();
    return module ? reinterpret_cast<Fn>(GetProcAddress(module, name)) : nullptr;
}

DPI_AWARENESS_CONTEXT dpi_context_value(intptr_t value) noexcept {
    return reinterpret_cast<DPI_AWARENESS_CONTEXT>(value);
}

const DPI_AWARENESS_CONTEXT kDpiSystemAware = dpi_context_value(-2);
const DPI_AWARENESS_CONTEXT kDpiPerMonitorV1 = dpi_context_value(-3);
const DPI_AWARENESS_CONTEXT kDpiPerMonitorV2 = dpi_context_value(-4);

class ScopedThreadDpiContext {
public:
    ScopedThreadDpiContext() noexcept
        : m_set(user32_function<SetThreadDpiAwarenessContextFn>("SetThreadDpiAwarenessContext")) {}

    ScopedThreadDpiContext(const ScopedThreadDpiContext&) = delete;
    ScopedThreadDpiContext& operator=(const ScopedThreadDpiContext&) = delete;

    ~ScopedThreadDpiContext() {
        restore();
    }

    bool set(DPI_AWARENESS_CONTEXT requested) noexcept {
        restore();
        if (!m_set) return false;
        SetLastError(ERROR_SUCCESS);
        m_previous = m_set(requested);
        m_active = (m_previous != nullptr);
        return m_active;
    }

    void restore() noexcept {
        if (m_active && m_set && m_previous) {
            m_set(m_previous);
        }
        m_previous = nullptr;
        m_active = false;
    }

private:
    SetThreadDpiAwarenessContextFn m_set = nullptr;
    DPI_AWARENESS_CONTEXT m_previous = nullptr;
    bool m_active = false;
};

DpiContextMode current_thread_dpi_mode() noexcept {
    const auto get_context =
        user32_function<GetThreadDpiAwarenessContextFn>("GetThreadDpiAwarenessContext");
    const auto get_awareness =
        user32_function<GetAwarenessFromDpiAwarenessContextFn>("GetAwarenessFromDpiAwarenessContext");
    if (!get_context || !get_awareness) return DpiContextMode::Unknown;

    const DPI_AWARENESS_CONTEXT current = get_context();
    if (!current) return DpiContextMode::Unknown;

    const auto are_equal =
        user32_function<AreDpiAwarenessContextsEqualFn>("AreDpiAwarenessContextsEqual");
    if (are_equal && are_equal(current, kDpiPerMonitorV2)) {
        return DpiContextMode::PerMonitorV2;
    }

    switch (get_awareness(current)) {
        case DPI_AWARENESS_PER_MONITOR_AWARE:
            return DpiContextMode::PerMonitorV1;
        case DPI_AWARENESS_SYSTEM_AWARE:
            return DpiContextMode::SystemAware;
        case DPI_AWARENESS_UNAWARE:
            return DpiContextMode::Unaware;
        default:
            return DpiContextMode::Unknown;
    }
}

bool can_temporarily_promote_thread_to_pmv2() noexcept {
    ScopedThreadDpiContext scoped;
    return scoped.set(kDpiPerMonitorV2);
}

UINT query_system_dpi() noexcept {
    const auto get_dpi_for_system = user32_function<GetDpiForSystemFn>("GetDpiForSystem");
    return get_dpi_for_system ? get_dpi_for_system() : 0u;
}

UINT query_gdi_dpi() noexcept {
    HDC dc = GetDC(nullptr);
    if (!dc) return 0u;
    const int dpi = GetDeviceCaps(dc, LOGPIXELSX);
    ReleaseDC(nullptr, dc);
    return dpi > 0 ? static_cast<UINT>(dpi) : 0u;
}

GetDpiForMonitorFn shcore_get_dpi_for_monitor() noexcept {
    static HMODULE shcore = LoadLibraryW(L"shcore.dll");
    static const auto get_dpi_for_monitor = shcore
        ? reinterpret_cast<GetDpiForMonitorFn>(GetProcAddress(shcore, "GetDpiForMonitor"))
        : nullptr;
    return get_dpi_for_monitor;
}

MonitorDpiResolution query_monitor_dpi(HWND probe, HMONITOR monitor) noexcept {
    UINT window_dpi = 0;
    const auto get_dpi_for_window =
        user32_function<GetDpiForWindowFn>("GetDpiForWindow");
    if (probe && get_dpi_for_window &&
        MonitorFromWindow(probe, MONITOR_DEFAULTTONULL) == monitor) {
        // GetDpiForWindow returns the DPI for the monitor occupied by a
        // per-monitor-aware HWND. Verify the probe actually reached this monitor.
        window_dpi = get_dpi_for_window(probe);
    }

    UINT monitor_dpi = 0;
    if (window_dpi == 0) {
        const auto get_dpi_for_monitor = shcore_get_dpi_for_monitor();
        if (get_dpi_for_monitor) {
            // GetDpiForMonitor must not be called from a per-monitor-aware thread.
            // Prefer a temporary system-aware override; if unavailable, use it
            // only when the current context is known to be non-per-monitor-aware.
            ScopedThreadDpiContext system_aware;
            const bool switched = system_aware.set(kDpiSystemAware);
            const DpiContextMode current_mode = current_thread_dpi_mode();
            const bool safe_to_call = switched ||
                current_mode == DpiContextMode::SystemAware ||
                current_mode == DpiContextMode::Unaware;
            if (safe_to_call) {
                UINT dpi_x = 0;
                UINT dpi_y = 0;
                if (SUCCEEDED(get_dpi_for_monitor(monitor, 0 /* MDT_EFFECTIVE_DPI */, &dpi_x, &dpi_y))) {
                    monitor_dpi = dpi_x;
                }
            }
        }
    }

    return resolve_monitor_dpi(
        window_dpi,
        monitor_dpi,
        query_system_dpi(),
        query_gdi_dpi()
    );
}

} // namespace

DpiAwarenessLevel establish_dpi_awareness(DpiContextResolution* out_resolution) noexcept {
    bool set_pmv2 = false;
    bool access_denied = false;
    bool set_pmv1 = false;
    bool set_system = false;
    bool promoted_thread_pmv2 = false;
    DpiContextMode existing_mode = DpiContextMode::Unknown;

    const auto set_process_context =
        user32_function<SetProcessDpiAwarenessContextFn>("SetProcessDpiAwarenessContext");

    if (set_process_context) {
        SetLastError(ERROR_SUCCESS);
        if (set_process_context(kDpiPerMonitorV2)) {
            set_pmv2 = true;
        } else {
            access_denied = (GetLastError() == ERROR_ACCESS_DENIED);
        }
    }

    if (!set_pmv2 && access_denied) {
        existing_mode = current_thread_dpi_mode();
        promoted_thread_pmv2 = can_temporarily_promote_thread_to_pmv2();
    }

    if (!set_pmv2 && !access_denied) {
        HMODULE shcore = LoadLibraryW(L"shcore.dll");
        if (shcore) {
            using SetProcessDpiAwarenessFn = HRESULT(WINAPI*)(int);
            const auto set_process_awareness =
                reinterpret_cast<SetProcessDpiAwarenessFn>(
                    GetProcAddress(shcore, "SetProcessDpiAwareness")
                );
            if (set_process_awareness) {
                const HRESULT result = set_process_awareness(2 /* PROCESS_PER_MONITOR_DPI_AWARE */);
                set_pmv1 = SUCCEEDED(result);
                access_denied = (result == E_ACCESSDENIED);
            }
        }

        if (!set_pmv1 && access_denied) {
            existing_mode = current_thread_dpi_mode();
            promoted_thread_pmv2 = can_temporarily_promote_thread_to_pmv2();
        }
    }

    if (!set_pmv2 && !set_pmv1 && !access_denied) {
        SetLastError(ERROR_SUCCESS);
        set_system = (SetProcessDPIAware() != FALSE);
        if (!set_system && GetLastError() == ERROR_ACCESS_DENIED) {
            access_denied = true;
            existing_mode = current_thread_dpi_mode();
            promoted_thread_pmv2 = can_temporarily_promote_thread_to_pmv2();
        }
    }

    if (!set_pmv2 && !set_pmv1 && !set_system && !access_denied) {
        promoted_thread_pmv2 = can_temporarily_promote_thread_to_pmv2();
        existing_mode = current_thread_dpi_mode();
    }

    const DpiContextResolution resolution = resolve_dpi_context_after_set_attempt(
        set_pmv2,
        access_denied,
        existing_mode,
        promoted_thread_pmv2,
        set_pmv1,
        set_system
    );
    if (out_resolution) {
        *out_resolution = resolution;
    }

    if (set_pmv2 || (resolution.promoted_thread_context &&
                     resolution.effective_mode == DpiContextMode::PerMonitorV2)) {
        return DpiAwarenessLevel::PerMonitorV2;
    }
    if (set_pmv1) return DpiAwarenessLevel::PerMonitorV1;
    if (set_system) return DpiAwarenessLevel::SystemDpiAware;
    if (access_denied) return DpiAwarenessLevel::AlreadyConfigured;
    return DpiAwarenessLevel::Unsupported;
}

namespace {

struct MonitorEnumContext {
    std::vector<DisplayInfo> monitors;
    HWND dpi_probe = nullptr;
    int index = 0;
    bool allocation_failed = false;
};

BOOL CALLBACK monitor_enum_proc(HMONITOR hMon, HDC /*hdc*/, LPRECT /*rc*/, LPARAM data) {
    auto* ctx = reinterpret_cast<MonitorEnumContext*>(data);
    MONITORINFOEXA mi{};
    mi.cbSize = sizeof(MONITORINFOEXA);
    if (!GetMonitorInfoA(hMon, &mi)) {
        return TRUE;
    }

    const LONG width = std::max<LONG>(1, mi.rcMonitor.right - mi.rcMonitor.left);
    const LONG height = std::max<LONG>(1, mi.rcMonitor.bottom - mi.rcMonitor.top);

    if (ctx->dpi_probe) {
        const int center_x = mi.rcMonitor.left + width / 2;
        const int center_y = mi.rcMonitor.top + height / 2;
        if (!SetWindowPos(
                ctx->dpi_probe,
                nullptr,
                center_x,
                center_y,
                1,
                1,
                SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER | SWP_NOSENDCHANGING
            )) {
            ctx->dpi_probe = nullptr;
        }
    }

    const bool is_primary = (mi.dwFlags & MONITORINFOF_PRIMARY) != 0;
    const MonitorDpiResolution dpi = query_monitor_dpi(ctx->dpi_probe, hMon);

    DisplayInfo info;
    info.id           = is_primary ? "primary" : ("display_" + std::to_string(ctx->index));
    info.origin_x     = static_cast<double>(mi.rcMonitor.left);
    info.origin_y     = static_cast<double>(mi.rcMonitor.top);
    info.width        = static_cast<double>(width);
    info.height       = static_cast<double>(height);
    info.scale_factor = dpi.scale_factor;
    info.primary      = is_primary;

    try {
        ctx->monitors.push_back(std::move(info));
        ++ctx->index;
    } catch (...) {
        ctx->allocation_failed = true;
        return FALSE;
    }
    return TRUE;
}

} // namespace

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
    // Establish process/thread DPI policy before the first display query.
    establish_dpi_awareness(&m_dpi_ctx);
    std::lock_guard<std::mutex> lock(m_mutex);
    refresh_metrics_locked();
}

Win32Backend::~Win32Backend() {
    shutdown();
}

void* Win32Backend::ensure_dpi_probe_window_locked() noexcept {
    if (m_probe_hwnd && IsWindow(reinterpret_cast<HWND>(m_probe_hwnd))) {
        return m_probe_hwnd;
    }
    m_probe_hwnd = nullptr;

    // The built-in STATIC class avoids registering a process-global custom class.
    // This hidden 1x1 top-level window is created on the current thread and is
    // used only during this locked topology/DPI refresh.
    HWND probe = CreateWindowExW(
        0,
        L"STATIC",
        L"",
        WS_POPUP,
        0,
        0,
        1,
        1,
        nullptr,
        nullptr,
        GetModuleHandleW(nullptr),
        nullptr
    );
    m_probe_hwnd = reinterpret_cast<void*>(probe);
    return m_probe_hwnd;
}

void Win32Backend::destroy_dpi_probe_window_locked() noexcept {
    if (!m_probe_hwnd) return;
    HWND probe = reinterpret_cast<HWND>(m_probe_hwnd);
    m_probe_hwnd = nullptr;
    if (IsWindow(probe)) {
        DestroyWindow(probe);
    }
}

void Win32Backend::refresh_metrics_locked() {
    // Monitor geometry and the probe HWND must be created in a per-monitor-aware
    // thread context. Restore the calling thread's prior context on exit.
    ScopedThreadDpiContext thread_dpi;
    bool per_monitor_thread = thread_dpi.set(kDpiPerMonitorV2);
    if (!per_monitor_thread) {
        per_monitor_thread = thread_dpi.set(kDpiPerMonitorV1);
    }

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
    ctx.dpi_probe = reinterpret_cast<HWND>(ensure_dpi_probe_window_locked());
    const BOOL enumerated = EnumDisplayMonitors(
        nullptr, nullptr, monitor_enum_proc, reinterpret_cast<LPARAM>(&ctx)
    );
    destroy_dpi_probe_window_locked();

    // Do not replace good cached geometry with a partial enumeration.
    if (!enumerated || ctx.allocation_failed) {
        if (!m_displays.empty()) return;
        ctx.monitors.clear();
    }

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
    m_last_injected_button_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
    ).count();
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
    m_last_injected_scroll_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
    ).count();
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
    m_last_injected_key_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
    ).count();
    m_last_injected_key_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
    ).count();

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
    Result<void> released = release_all();
    std::lock_guard<std::mutex> lock(m_mutex);
    destroy_dpi_probe_window_locked();
    return released;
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

Result<CursorTelemetry> Win32Backend::query_cursor_telemetry() {
    auto base = IInputBackend::query_cursor_telemetry();
    if (base.is_error()) return base;

    std::lock_guard<std::mutex> lock(m_mutex);
    const int64_t now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
    ).count();

    if ((now_ms - m_last_injected_button_ms) >= 60) {
        const bool phys_l = ((GetAsyncKeyState(VK_LBUTTON) & 0x8000) != 0) && (m_buttons_down.count(0) == 0);
        const bool phys_r = ((GetAsyncKeyState(VK_RBUTTON) & 0x8000) != 0) && (m_buttons_down.count(1) == 0);
        const bool phys_m = ((GetAsyncKeyState(VK_MBUTTON) & 0x8000) != 0) && (m_buttons_down.count(2) == 0);
        base.value().physical_button_down = (phys_l || phys_r || phys_m);
    }

    if ((now_ms - m_last_injected_key_ms) >= 80) {
        static constexpr uint16_t kWatchedVks[] = {
            VK_BACK, VK_TAB, VK_RETURN, VK_ESCAPE, VK_SPACE, VK_DELETE,
            VK_LEFT, VK_UP, VK_RIGHT, VK_DOWN,
            VK_LCONTROL, VK_RCONTROL, VK_LSHIFT, VK_RSHIFT, VK_LMENU, VK_RMENU, VK_LWIN, VK_RWIN,
            VK_F1, VK_F2, VK_F3, VK_F4, VK_F5, VK_F6, VK_F7, VK_F8, VK_F9, VK_F10, VK_F11, VK_F12
        };
        for (uint16_t vk : kWatchedVks) {
            if (((GetAsyncKeyState(vk) & 0x8000) != 0) && m_keys_down.count(vk) == 0) {
                base.value().physical_key_down = true;
                break;
            }
        }
        if (!base.value().physical_key_down) {
            for (uint16_t vk = 0x30; vk <= 0x5A; ++vk) {
                if (((GetAsyncKeyState(vk) & 0x8000) != 0) && m_keys_down.count(vk) == 0) {
                    base.value().physical_key_down = true;
                    break;
                }
            }
        }
    }
    return base;
}

EmergencyHotkeyAction Win32Backend::poll_emergency_hotkey() noexcept {
    std::lock_guard<std::mutex> lock(m_mutex);
    const bool ctrl_down =
        ((GetAsyncKeyState(VK_CONTROL) & 0x8000) != 0) ||
        ((GetAsyncKeyState(VK_LCONTROL) & 0x8000) != 0) ||
        ((GetAsyncKeyState(VK_RCONTROL) & 0x8000) != 0);
    const bool shift_down =
        ((GetAsyncKeyState(VK_SHIFT) & 0x8000) != 0) ||
        ((GetAsyncKeyState(VK_LSHIFT) & 0x8000) != 0) ||
        ((GetAsyncKeyState(VK_RSHIFT) & 0x8000) != 0);

    if (!ctrl_down || !shift_down) {
        m_pause_hotkey_down = false;
        return EmergencyHotkeyAction::None;
    }

    if (((GetAsyncKeyState('Q') & 0x8000) != 0) && m_keys_down.count('Q') == 0) {
        return EmergencyHotkeyAction::EmergencyStop;
    }
    if (((GetAsyncKeyState('G') & 0x8000) != 0) && m_keys_down.count('G') == 0) {
        if (!m_pause_hotkey_down) {
            m_pause_hotkey_down = true;
            return EmergencyHotkeyAction::TogglePause;
        }
    } else {
        m_pause_hotkey_down = false;
    }
    return EmergencyHotkeyAction::None;
}

} // namespace windows
} // namespace platform
} // namespace gestureflow

#endif // _WIN32
