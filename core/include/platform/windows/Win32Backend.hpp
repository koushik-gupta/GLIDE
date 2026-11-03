/**
 * @file platform/windows/Win32Backend.hpp
 * @brief Win32 implementation of IInputBackend.
 *
 * This header is only included on Windows. All Win32 types are private
 * to this class — they do NOT appear in IInputBackend.hpp or InputRouter.hpp.
 */

#pragma once

#ifdef _WIN32

#include "platform/IInputBackend.hpp"
#include "platform/DisplayMath.hpp"
#include <cstdint>
#include <mutex>
#include <unordered_set>
#include <vector>

namespace gestureflow {
namespace platform {
namespace windows {

enum class DpiAwarenessLevel {
    PerMonitorV2,
    PerMonitorV1,
    SystemDpiAware,
    AlreadyConfigured,
    Unsupported,
};

/// Establish Per-Monitor DPI Awareness V2 as early as possible in the process lifecycle (§7).
/// Safe to call multiple times or when awareness was already configured by a manifest.
DpiAwarenessLevel establish_dpi_awareness(DpiContextResolution* out_resolution = nullptr) noexcept;

#if defined(GESTUREFLOW_TESTING)
/// Deterministic SendInput seam for Windows backend regression tests only.
void configure_test_sendinput(bool emulate_success, int fail_next_key_ups, int fail_next_mouse_ups) noexcept;
int test_key_up_attempts() noexcept;
int test_mouse_up_attempts() noexcept;
#endif

class Win32Backend final : public IInputBackend {
public:
    Win32Backend();
    ~Win32Backend() override;

    BackendCapabilities capabilities() const override;
    Result<std::vector<DisplayInfo>> displays() override;

    Result<void> move_to(const PointerTarget& target)      override;
    Result<void> move_by(double dx, double dy)             override;
    Result<void> set_button(MouseButton button, bool down) override;
    Result<void> scroll(double horizontal, double vertical) override;
    Result<void> key_action(const KeyAction& action)       override;
    Result<void> release_all() noexcept                    override;
    Result<void> shutdown()    noexcept                    override;
    Result<PointerTarget> get_cursor_position()            override;
    Result<CursorTelemetry> query_cursor_telemetry()       override;
    EmergencyHotkeyAction poll_emergency_hotkey() noexcept override;

private:
    Result<void> send_mouse_input(uint32_t flags, int32_t dx = 0, int32_t dy = 0, uint32_t data = 0);
    Result<void> send_key_input(uint16_t vk, bool key_up);
    uint16_t     semantic_to_vk(SemanticKey key) const;
    void         refresh_metrics_locked();
    void*        ensure_dpi_probe_window_locked() noexcept;
    void         destroy_dpi_probe_window_locked() noexcept;

    mutable std::mutex           m_mutex;
    int                          m_screen_w  = 1;
    int                          m_screen_h  = 1;
    int                          m_screen_ox = 0;
    int                          m_screen_oy = 0;
    std::vector<DisplayInfo>     m_displays;

    // Transient hidden probe HWND used only during a locked topology refresh.
    // Created on the calling thread, repositioned per monitor, and destroyed
    // before refresh_metrics_locked() returns.
    void*                        m_probe_hwnd = nullptr;
    DpiContextResolution         m_dpi_ctx;

    std::unordered_set<uint8_t>  m_buttons_down;   // MouseButton values
    std::unordered_set<uint16_t> m_keys_down;       // VK codes
    int64_t                      m_last_injected_button_ms = 0;
    int64_t                      m_last_injected_scroll_ms = 0;
    int64_t                      m_last_injected_key_ms    = 0;
    bool                         m_pause_hotkey_down       = false;
};

} // namespace windows
} // namespace platform
} // namespace gestureflow

#endif // _WIN32
