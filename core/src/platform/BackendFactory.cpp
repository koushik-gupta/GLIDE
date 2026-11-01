/**
 * @file platform/BackendFactory.cpp
 * @brief Selects and constructs the appropriate IInputBackend.
 *
 * Platform-specific backend headers are conditionally included here only.
 * The rest of the engine includes only IInputBackend.hpp and BackendFactory.hpp.
 */

#include "platform/BackendFactory.hpp"
#include <iostream>

// ─── Platform-specific backend headers ───────────────────────────────────────
#if defined(_WIN32)
    #include "platform/windows/Win32Backend.hpp"
#elif defined(__APPLE__) && defined(__MACH__)
    #include "platform/macos/QuartzBackend.hpp"
#elif defined(__linux__)
    #include "platform/linux/X11Backend.hpp"
    #include "platform/linux/WaylandBackend.hpp"
    #include <cstdlib>  // getenv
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
    // ── Windows ───────────────────────────────────────────────────────────────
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
    // ── macOS ─────────────────────────────────────────────────────────────────
    auto backend = std::make_unique<macos::QuartzBackend>();
    if (!backend->capabilities().empty()) {
        sel.kind    = BackendKind::Quartz;
        sel.reason  = "macOS/Quartz backend ready";
        sel.backend = std::move(backend);
    } else {
        sel.kind   = BackendKind::Unknown;
        sel.reason = "macOS/Quartz backend blocked: Accessibility permission not granted. "
                     "Open System Settings → Privacy & Security → Accessibility "
                     "and enable this application.";
        std::cerr << "[BackendFactory] " << sel.reason << "\n";
    }

#elif defined(__linux__)
    // ── Linux: detect display session ─────────────────────────────────────────
    const char* wayland_display = std::getenv("WAYLAND_DISPLAY");
    const char* x_display       = std::getenv("DISPLAY");

    if (x_display != nullptr) {
        // X11 or XWayland — try X11 backend first (narrower dependency)
        auto backend = std::make_unique<linux_x11::X11Backend>();
        if (backend->is_available()) {
            sel.kind    = BackendKind::X11;
            sel.reason  = std::string("Linux/X11 backend ready (DISPLAY=") + x_display + ")";
            sel.backend = std::move(backend);
        } else if (wayland_display != nullptr) {
            // Pure Wayland session — try WaylandBackend
            auto wl_backend = std::make_unique<wayland::WaylandBackend>();
            if (wl_backend->is_available()) {
                sel.kind    = BackendKind::Wayland;
                sel.reason  = "Linux/Wayland backend ready";
                sel.backend = std::move(wl_backend);
            } else {
                sel.kind   = BackendKind::Unknown;
                sel.reason = "Linux Wayland backend not yet implemented (libei required). "
                             "See docs/12_CROSS_PLATFORM_ARCHITECTURE.md §5.4.";
            }
        } else {
            sel.kind   = BackendKind::Unknown;
            sel.reason = "X11 display found but XTest not available.";
        }
    } else if (wayland_display != nullptr) {
        auto wl_backend = std::make_unique<wayland::WaylandBackend>();
        if (wl_backend->is_available()) {
            sel.kind    = BackendKind::Wayland;
            sel.reason  = "Linux/Wayland backend ready";
            sel.backend = std::move(wl_backend);
        } else {
            sel.kind   = BackendKind::Unknown;
            sel.reason = "Linux Wayland backend not yet implemented (libei required). "
                         "See docs/12_CROSS_PLATFORM_ARCHITECTURE.md §5.4.";
        }
    } else {
        sel.kind   = BackendKind::Unknown;
        sel.reason = "Linux: neither DISPLAY nor WAYLAND_DISPLAY is set. "
                     "Cannot determine the active display session.";
    }

#else
    sel.kind   = BackendKind::Unknown;
    sel.reason = "Unsupported platform. See docs/12_CROSS_PLATFORM_ARCHITECTURE.md.";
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
