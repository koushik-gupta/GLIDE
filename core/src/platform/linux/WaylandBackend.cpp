/**
 * @file platform/linux/WaylandBackend.cpp
 * @brief Linux Wayland/XDG Portal + libei implementation (or documented stub).
 *
 * TECHNICAL STATUS (per architecture §5.4):
 *
 * A complete production Wayland backend requires:
 *   1. XDG Desktop Portal RemoteDesktop D-Bus session (xdg-desktop-portal).
 *   2. libei (emulated input) connected via portal's ConnectToEIS D-Bus call.
 *   3. User consent dialog shown by the compositor.
 *   4. Compositor implementation of EIS on the other end of the socket.
 *
 * The libei C API is available in libei-dev (≥ 1.0) on Ubuntu 24.04+.
 * The portal session requires the user to grant RemoteDesktop permission.
 *
 * CURRENT BLOCKER:
 *   Compiling libei requires libei-dev which is not available in the current
 *   CI environment. Implementing the portal session handshake also requires
 *   sdbus-c++ or GLib D-Bus bindings that are not yet in the build.
 *
 * This file therefore reports Wayland as UNAVAILABLE with an explicit
 * diagnostic. The capability set is empty. No input is injected.
 *
 * This is correct architecture §5.4 behaviour: if the compositor does not
 * provide the required portal/EIS capability (or if the required libraries
 * are unavailable), the backend must report the feature as unavailable and
 * keep automated input disabled.
 *
 * TO IMPLEMENT in a future milestone:
 *   1. Add libei-dev and sdbus-c++ to the Linux CI environment.
 *   2. Define GESTUREFLOW_HAS_LIBEI in CMake when the library is found.
 *   3. Implement portal session lifecycle, ConnectToEIS, and event posting
 *      inside the #ifdef GESTUREFLOW_HAS_LIBEI block below.
 *   4. Test consent dialog, session loss, release-all, and unsupported
 *      compositor handling before enabling the capability in capabilities().
 */

#if defined(__linux__)

#include "platform/linux/WaylandBackend.hpp"
#include <iostream>

namespace gestureflow {
namespace platform {
namespace wayland {

WaylandBackend::WaylandBackend() {
    m_available = false;
    std::cerr << "[WaylandBackend] Wayland/libei input is not yet implemented.\n"
              << "[WaylandBackend] Technical blocker: libei-dev and portal D-Bus\n"
              << "[WaylandBackend] session handshake are required but not built.\n"
              << "[WaylandBackend] On a Wayland session, use the X11 backend via\n"
              << "[WaylandBackend] XWayland (DISPLAY is set), or wait for Phase 6.\n";
}

WaylandBackend::~WaylandBackend() {
    shutdown();
}

BackendCapabilities WaylandBackend::capabilities() const {
    // Intentionally empty: per architecture §5.4, do not report Wayland as
    // supported merely because the code compiles.
    return {};
}

Result<std::vector<DisplayInfo>> WaylandBackend::displays() {
    return Result<std::vector<DisplayInfo>>::fail(
        "[WaylandBackend] Wayland backend not available (libei not built)"
    );
}

Result<void> WaylandBackend::move_to(const PointerTarget&) {
    return Result<void>::fail("[WaylandBackend] Not available");
}

Result<void> WaylandBackend::move_by(double, double) {
    return Result<void>::fail("[WaylandBackend] Not available");
}

Result<void> WaylandBackend::set_button(MouseButton, bool) {
    return Result<void>::fail("[WaylandBackend] Not available");
}

Result<void> WaylandBackend::scroll(double, double) {
    return Result<void>::fail("[WaylandBackend] Not available");
}

Result<void> WaylandBackend::key_action(const KeyAction&) {
    return Result<void>::fail("[WaylandBackend] Not available");
}

Result<void> WaylandBackend::release_all() noexcept {
    // Nothing held, nothing to release.
    return Result<void>::ok();
}

Result<void> WaylandBackend::shutdown() noexcept {
    return Result<void>::ok();
}

} // namespace wayland
} // namespace platform
} // namespace gestureflow

#endif // __linux__
