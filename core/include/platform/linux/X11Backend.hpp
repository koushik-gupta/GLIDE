/**
 * @file platform/linux/X11Backend.hpp
 * @brief Linux X11/XTest implementation of IInputBackend.
 *
 * Included only on Linux. All X11 types are private.
 */

#pragma once

#if defined(__linux__)

#include "platform/IInputBackend.hpp"
#include <mutex>
#include <unordered_set>

// Forward-declare X11 types (opaque — full headers only in .cpp)
struct _XDisplay;
typedef struct _XDisplay Display;

namespace gestureflow {
namespace platform {
namespace linux_x11 {

class X11Backend final : public IInputBackend {
public:
    X11Backend();
    ~X11Backend() override;

    BackendCapabilities capabilities() const override;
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

    bool is_available() const { return m_display != nullptr && m_xtest_ok; }

private:
    mutable std::mutex           m_mutex;
    Display*                     m_display   = nullptr;
    bool                         m_xtest_ok  = false;
    std::unordered_set<uint8_t>  m_buttons_down;
    std::unordered_set<unsigned int> m_wheel_buttons_down; // Wheel buttons 4..7 awaiting release
    std::unordered_set<uint32_t> m_keys_down;  // X11 KeyCodes
    int64_t m_last_injected_button_ms = 0;
    int64_t m_last_injected_scroll_ms = 0;
    int64_t m_last_injected_key_ms = 0;
    bool m_pause_hotkey_down = false;

    uint32_t semantic_to_keycode(SemanticKey key) const;
};

} // namespace linux_x11
} // namespace platform
} // namespace gestureflow

#endif // __linux__
