/**
 * @file platform/BackendFactory.cpp
 * @brief Selects and constructs the appropriate IInputBackend.
 *
 * Platform-specific backend headers are conditionally included here only.
 * The rest of the engine includes only IInputBackend.hpp and BackendFactory.hpp.
 */

#include "platform/BackendFactory.hpp"
#include <iostream>

// ---- Platform-specific backend headers ------------------------------------
#if defined(_WIN32)
    #include "platform/windows/Win32Backend.hpp"
#elif defined(__APPLE__) && defined(__MACH__)
    #include "platform/macos/QuartzBackend.hpp"
#elif defined(__linux__)
    #include "platform/linux/X11Backend.hpp"
    #include "platform/linux/WaylandBackend.hpp"
    #include <cstdlib>  // getenv
    #include <string>
#endif

namespace gestureflow {
namespace platform {

const char* backend_kind_name(BackendKind kind) noexcept {
    switch (kind) {
        case BackendKind::Win32:   return "Win32";
        case BackendKind::Quartz:  return "Quartz/CoreGraphics";
        case BackendKind::X11:     return "X11/XTest";
        case BackendKind::Wayland: return "Wayland/libei";
        case BackendKind::Fake:    return "FakeBackend (test only)";
        default:                   return "Unknown";
    }
}

BackendSelection create_backend() {
    BackendSelection sel;

#if defined(_WIN32)
    // ---- Windows -------------------------------------------------------------
    auto backend = std::make_unique<windows::Win32Backend>();
    if (!backend->capabilities().empty()) {
        sel.kind    = BackendKind::Win32;
        sel.reason  = "Windows/Win32 backend ready";
        sel.backend = std::move(backend);
    } else {
        sel.kind   = BackendKind::Unknown;
        sel.reason = "Win32 backend failed to initialize (UIPI block or permission issue)";
    }

#elif defined(__APPLE__) && defined(__MACH__)
    // ---- macOS ---------------------------------------------------------------
    auto backend = std::make_unique<macos::QuartzBackend>();
    if (!backend->capabilities().empty()) {
        sel.kind    = BackendKind::Quartz;
        sel.reason  = "macOS/Quartz backend ready";
        sel.backend = std::move(backend);
    } else {
        sel.kind   = BackendKind::Unknown;
        sel.reason = "macOS/Quartz backend blocked: Accessibility permission not granted. "
                     "Open System Settings -> Privacy & Security -> Accessibility "
                     "and enable this application.";
        std::cerr << "[BackendFactory] " << sel.reason << "\n";
    }

#elif defined(__linux__)
    // ---- Linux: detect display session ----------------------------------------
    //
    // Detection order (most-authoritative first):
    //   1. XDG_SESSION_TYPE  -- set by the login manager on modern systemd systems
    //   2. WAYLAND_DISPLAY   -- set by every Wayland compositor
    //   3. DISPLAY           -- set by X11 and XWayland
    //
    // We intentionally check XDG_SESSION_TYPE BEFORE DISPLAY, because under
    // XWayland both DISPLAY and WAYLAND_DISPLAY are set, but input injected
    // via XTest through XWayland does NOT reach native Wayland applications.
    // Respecting XDG_SESSION_TYPE=wayland means we pick the Wayland backend
    // (or fail clearly) instead of silently routing through XWayland.
    const char* xdg_session_type = std::getenv("XDG_SESSION_TYPE");
    const char* wayland_display  = std::getenv("WAYLAND_DISPLAY");
    const char* x_display        = std::getenv("DISPLAY");

    bool is_wayland_session = false;
    if (xdg_session_type != nullptr && xdg_session_type[0] != '\0') {
        is_wayland_session = (std::string(xdg_session_type) == "wayland");
    } else {
        // Fallback: infer from WAYLAND_DISPLAY when XDG_SESSION_TYPE absent
        is_wayland_session = (wayland_display != nullptr && wayland_display[0] != '\0');
    }

    if (is_wayland_session) {
        // Pure Wayland session: try native Wayland backend first.
        // XTest via XWayland is deliberately NOT selected here — it silently
        // fails to reach native Wayland clients.
        auto wl_backend = std::make_unique<wayland::WaylandBackend>();
        if (wl_backend->is_available()) {
            sel.kind    = BackendKind::Wayland;
            sel.reason  = "Linux/Wayland backend ready";
            sel.backend = std::move(wl_backend);
        } else if (x_display != nullptr && x_display[0] != '\0') {
            // libei not yet available — degrade to XWayland with explicit warning
            auto x11_backend = std::make_unique<linux_x11::X11Backend>();
            if (x11_backend->is_available()) {
                sel.kind    = BackendKind::X11;
                sel.reason  = std::string(
                    "Wayland session detected but libei unavailable. "
                    "Degrading to XWayland/XTest (DISPLAY=") + x_display +
                    "). Native Wayland apps will NOT receive input. "
                    "Install libei for full Wayland support.";
                sel.backend = std::move(x11_backend);
                std::cerr << "[BackendFactory] WARNING: " << sel.reason << "\n";
            } else {
                sel.kind   = BackendKind::Unknown;
                sel.reason = "Linux Wayland backend not yet implemented (libei required). "
                             "XWayland/XTest also unavailable. "
                             "See docs/12_CROSS_PLATFORM_ARCHITECTURE.md section 5.4.";
            }
        } else {
            sel.kind   = BackendKind::Unknown;
            sel.reason = "Linux Wayland backend not yet implemented (libei required). "
                         "See docs/12_CROSS_PLATFORM_ARCHITECTURE.md section 5.4.";
        }
    } else if (x_display != nullptr && x_display[0] != '\0') {
        // X11 session
        auto backend = std::make_unique<linux_x11::X11Backend>();
        if (backend->is_available()) {
            sel.kind    = BackendKind::X11;
            sel.reason  = std::string("Linux/X11 backend ready (DISPLAY=") + x_display + ")";
            sel.backend = std::move(backend);
        } else {
            sel.kind   = BackendKind::Unknown;
            sel.reason = "X11 DISPLAY found but XTest extension is unavailable. "
                         "Ensure libxtst-dev is installed.";
        }
    } else {
        sel.kind   = BackendKind::Unknown;
        sel.reason = "Linux: XDG_SESSION_TYPE, DISPLAY, and WAYLAND_DISPLAY are all "
                     "unset or empty. Cannot determine the active display session.";
    }

#else
    sel.kind   = BackendKind::Unknown;
    sel.reason = "Unsupported platform. See docs/12_CROSS_PLATFORM_ARCHITECTURE.md.";
#endif

    if (sel.kind == BackendKind::Unknown) {
        std::cerr << "[BackendFactory] No usable input backend: " << sel.reason << "\n";
    } else {
        std::cout << "[BackendFactory] Selected backend: "
                  << backend_kind_name(sel.kind) << " -- " << sel.reason << "\n";
    }

    return sel;
}

} // namespace platform
} // namespace gestureflow
