/**
 * @file platform/linux/WaylandBackend.hpp
 * @brief Linux Wayland/XDG Portal + libei stub of IInputBackend.
 *
 * The Wayland backend requires:
 *   1. XDG Desktop Portal RemoteDesktop session (user consent).
 *   2. EIS/libei for actual event injection via ConnectToEIS.
 *
 * This header declares the interface. The implementation (.cpp) either uses
 * libei if GESTUREFLOW_HAS_LIBEI is defined, or reports all capabilities as
 * unavailable with a clear diagnostic.
 *
 * Per architecture §5.4: never use /dev/uinput, never bypass portal consent,
 * never claim Wayland is supported merely because the code compiles.
 */

#pragma once

#if defined(__linux__)

#include "platform/IInputBackend.hpp"
#include <mutex>

namespace gestureflow {
namespace platform {
namespace wayland {

class WaylandBackend final : public IInputBackend {
public:
    WaylandBackend();
    ~WaylandBackend() override;

    BackendCapabilities capabilities() const override;
    Result<std::vector<DisplayInfo>> displays() override;

    Result<void> move_to(const PointerTarget& target)     override;
    Result<void> move_by(double dx, double dy)            override;
    Result<void> set_button(MouseButton button, bool down) override;
    Result<void> scroll(double horizontal, double vertical) override;
    Result<void> key_action(const KeyAction& action)      override;
    Result<void> release_all() noexcept                   override;
    Result<void> shutdown()    noexcept                   override;

    bool is_available() const { return m_available; }

private:
    bool m_available = false;
    mutable std::mutex m_mutex;
};

} // namespace wayland
} // namespace platform
} // namespace gestureflow

#endif // __linux__
