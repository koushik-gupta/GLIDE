/**
 * @file platform/linux/WaylandBackend.cpp
 * @brief Linux Wayland/XDG Portal + libei backend status and explicit blocker.
 *
 * Per architecture §5.4 and Phase 2.1 §14:
 *   - Never use /dev/uinput or privileged input injection.
 *   - Never masquerade XTest as native Wayland.
 *   - Report Wayland as explicitly UNAVAILABLE when XDG Desktop Portal
 *     RemoteDesktop + libei (ConnectToEIS) is not built/authorized.
 */

#if defined(__linux__)

#include "platform/linux/WaylandBackend.hpp"
#include <iostream>

namespace gestureflow {
namespace platform {
namespace wayland {

WaylandBackend::WaylandBackend() {
    m_available = false;
    std::cerr << "[WaylandBackend] Native Wayland input (XDG Desktop Portal RemoteDesktop + libei) "
              << "is unavailable in this build.\n"
              << "[WaylandBackend] Blocker: requires libei-dev (>= 1.0), D-Bus org.freedesktop.portal.RemoteDesktop "
              << "session negotiation (CreateSession -> SelectDevices -> Start -> ConnectToEIS), "
              << "and interactive compositor consent.\n";
}

WaylandBackend::~WaylandBackend() {
    shutdown();
}

BackendCapabilities WaylandBackend::capabilities() const {
    return {};
}

Result<std::vector<DisplayInfo>> WaylandBackend::displays() {
    return Result<std::vector<DisplayInfo>>::fail(
        "[WaylandBackend] Native Wayland backend unavailable (requires XDG RemoteDesktop Portal + libei)",
        ResultStatus::UNSUPPORTED_CAPABILITY
    );
}

Result<void> WaylandBackend::move_to(const PointerTarget&) {
    return Result<void>::fail("[WaylandBackend] Native Wayland backend unavailable", ResultStatus::UNSUPPORTED_CAPABILITY);
}

Result<void> WaylandBackend::move_by(double, double) {
    return Result<void>::fail("[WaylandBackend] Native Wayland backend unavailable", ResultStatus::UNSUPPORTED_CAPABILITY);
}

Result<void> WaylandBackend::set_button(MouseButton, bool) {
    return Result<void>::fail("[WaylandBackend] Native Wayland backend unavailable", ResultStatus::UNSUPPORTED_CAPABILITY);
}

Result<void> WaylandBackend::scroll(double, double) {
    return Result<void>::fail("[WaylandBackend] Native Wayland backend unavailable", ResultStatus::UNSUPPORTED_CAPABILITY);
}

Result<void> WaylandBackend::key_action(const KeyAction&) {
    return Result<void>::fail("[WaylandBackend] Native Wayland backend unavailable", ResultStatus::UNSUPPORTED_CAPABILITY);
}

Result<void> WaylandBackend::release_all() noexcept {
    return Result<void>::ok();
}

Result<void> WaylandBackend::shutdown() noexcept {
    return Result<void>::ok();
}

} // namespace wayland
} // namespace platform
} // namespace gestureflow

#endif // __linux__
