/**
 * @file platform/macos/QuartzBackend.hpp
 * @brief macOS Quartz/CoreGraphics implementation of IInputBackend.
 *
 * Included only on macOS. All CoreGraphics types are private.
 */

#pragma once

#if defined(__APPLE__) && defined(__MACH__)

#include "platform/IInputBackend.hpp"
#include <mutex>
#include <unordered_set>

namespace gestureflow {
namespace platform {
namespace macos {

class QuartzBackend final : public IInputBackend {
public:
    QuartzBackend();
    ~QuartzBackend() override;

    BackendCapabilities      capabilities() const override;
    Result<std::vector<DisplayInfo>> displays() override;

    Result<void> move_to(const PointerTarget& target)     override;
    Result<void> move_by(double dx, double dy)            override;
    Result<void> set_button(MouseButton button, bool down) override;
    Result<void> scroll(double horizontal, double vertical) override;
    Result<void> key_action(const KeyAction& action)      override;
    Result<void> release_all() noexcept                   override;
    Result<void> shutdown()    noexcept                   override;
    Result<PointerTarget> get_cursor_position()           override;
    Result<CursorTelemetry> query_cursor_telemetry()      override;
    EmergencyHotkeyAction poll_emergency_hotkey() noexcept override;

    /// Returns true if the Accessibility permission is currently granted.
    bool has_accessibility_permission() const;

private:
    mutable std::mutex           m_mutex;
    std::unordered_set<uint8_t>  m_buttons_down;
    std::unordered_set<uint16_t> m_keys_down;
    int64_t m_last_injected_button_ms = 0;
    int64_t m_last_injected_scroll_ms = 0;
    int64_t m_last_injected_key_ms = 0;
    bool m_pause_hotkey_down = false;

    Result<void> post_mouse_event(uint8_t button, bool down, double x_px, double y_px);
};

} // namespace macos
} // namespace platform
} // namespace gestureflow

#endif // __APPLE__
