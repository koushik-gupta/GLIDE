/**
 * @file platform/BackendFactory.cpp
 * @brief Selects and constructs the appropriate IInputBackend.
 *
 * Distinguishes native X11, native Wayland, and explicit XWayland compatibility.
 * Under a Wayland session, XWayland is never selected automatically merely
 * because DISPLAY is set.
 */

#include "platform/BackendFactory.hpp"
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <string>

#if defined(_WIN32)
    #include "platform/windows/Win32Backend.hpp"
#elif defined(__APPLE__) && defined(__MACH__)
    #include "platform/macos/QuartzBackend.hpp"
#elif defined(__linux__)
    #include "platform/linux/X11Backend.hpp"
    #include "platform/linux/WaylandBackend.hpp"
#endif

namespace gestureflow {
namespace platform {

const char* backend_kind_name(BackendKind kind) noexcept {
    switch (kind) {
        case BackendKind::Win32:    return "Win32";
        case BackendKind::Quartz:   return "Quartz/CoreGraphics";
        case BackendKind::X11:      return "X11/XTest";
        case BackendKind::XWayland: return "XWayland/XTest (compatibility)";
        case BackendKind::Wayland:  return "Wayland/libei";
        case BackendKind::Fake:     return "FakeBackend";
        default:                    return "Unknown";
    }
}

namespace {

bool env_flag_enabled(const char* name) {
    const char* val = std::getenv(name);
    if (!val || *val == '\0') return false;
    return std::strcmp(val, "1") == 0 ||
           std::strcmp(val, "true") == 0 ||
           std::strcmp(val, "TRUE") == 0 ||
           std::strcmp(val, "yes") == 0;
}

} // anonymous namespace

BackendSelection create_backend(const BackendOptions& options) {
    BackendSelection sel;

#if defined(_WIN32)
    sel.session_type = "win32";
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
    sel.session_type = "quartz";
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
    const char* xdg_session     = std::getenv("XDG_SESSION_TYPE");
    const char* wayland_display = std::getenv("WAYLAND_DISPLAY");
    const char* x_display       = std::getenv("DISPLAY");

    const bool is_wayland_session =
        (wayland_display != nullptr && *wayland_display != '\0') ||
        (xdg_session != nullptr && std::strcmp(xdg_session, "wayland") == 0);

    const bool has_x11_display = (x_display != nullptr && *x_display != '\0');
    const bool allow_xwayland  = options.allow_xwayland || env_flag_enabled("GLIDE_ALLOW_XWAYLAND");

    if (is_wayland_session) {
        sel.session_type = "wayland";
        // 1. Try native Wayland backend first
        auto wl_backend = std::make_unique<wayland::WaylandBackend>();
        if (wl_backend->is_available() && !wl_backend->capabilities().empty()) {
            sel.kind    = BackendKind::Wayland;
            sel.reason  = "Linux/Wayland native backend ready (XDG RemoteDesktop Portal + libei)";
            sel.backend = std::move(wl_backend);
        } else if (allow_xwayland && has_x11_display) {
            // 2. Explicit user-selected XWayland compatibility fallback ONLY
            auto x11_backend = std::make_unique<linux_x11::X11Backend>();
            if (x11_backend->is_available()) {
                sel.kind         = BackendKind::XWayland;
                sel.session_type = "xwayland";
                sel.reason       = std::string("XWayland compatibility backend explicitly enabled (DISPLAY=")
                                 + x_display + "); limitation: native Wayland applications cannot receive XTest input";
                sel.backend      = std::move(x11_backend);
            } else {
                sel.kind   = BackendKind::Unknown;
                sel.reason = "Wayland session active and explicit XWayland fallback failed (XTest unavailable).";
            }
        } else {
            // 3. Do NOT silently degrade from Wayland to XWayland
            sel.kind   = BackendKind::Unknown;
            sel.reason = "Wayland session detected, but native Wayland backend (XDG Desktop Portal RemoteDesktop + libei) "
                         "is unavailable in this build/environment, and automatic XWayland degradation is disabled by "
                         "safety policy because XTest cannot control native Wayland windows. "
                         "Set GLIDE_ALLOW_XWAYLAND=1 only if explicit XWayland-only compatibility is desired.";
        }
    } else if (has_x11_display) {
        sel.session_type = "x11";
        auto backend = std::make_unique<linux_x11::X11Backend>();
        if (backend->is_available()) {
            sel.kind    = BackendKind::X11;
            sel.reason  = std::string("Linux/X11 native backend ready (DISPLAY=") + x_display + ")";
            sel.backend = std::move(backend);
        } else {
            sel.kind   = BackendKind::Unknown;
            sel.reason = "X11 display found, but XTest extension or X server connection is unavailable.";
        }
    } else {
        sel.session_type = "headless";
        sel.kind   = BackendKind::Unknown;
        sel.reason = "Linux: neither WAYLAND_DISPLAY nor DISPLAY is set. Cannot determine active desktop session.";
    }

#else
    sel.kind   = BackendKind::Unknown;
    sel.reason = "Unsupported platform.";
#endif

    if (sel.kind == BackendKind::Unknown) {
        std::cerr << "[BackendFactory] No usable input backend: " << sel.reason << "\n";
    } else {
        std::cout << "[BackendFactory] Selected backend: "
                  << backend_kind_name(sel.kind) << " — " << sel.reason << "\n";
    }

    return sel;
}

} // namespace platform
} // namespace gestureflow
