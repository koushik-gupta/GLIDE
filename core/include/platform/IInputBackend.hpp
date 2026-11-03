/**
 * @file platform/IInputBackend.hpp
 * @brief Platform-neutral input backend interface.
 *
 * IInputBackend is the single owner of all native OS input operations.
 * Every backend implementation must:
 *   - Track all pressed buttons and keys.
 *   - Release them in release_all() and on shutdown().
 *   - Fail closed: if an OS call fails, report the error and release state.
 *   - Not include any OS-specific headers in this file.
 *
 * This header has ZERO OS includes.
 */

#pragma once

#include "platform/Types.hpp"
#include <chrono>

namespace gestureflow {
namespace platform {

class IInputBackend {
public:
    virtual ~IInputBackend() = default;

    // Non-copyable, non-movable (owned via unique_ptr)
    IInputBackend(const IInputBackend&)            = delete;
    IInputBackend& operator=(const IInputBackend&) = delete;
    IInputBackend(IInputBackend&&)                 = delete;
    IInputBackend& operator=(IInputBackend&&)      = delete;

    // ─── Capability discovery ─────────────────────────────────────────────

    /// Returns the set of capabilities this backend actually provides.
    /// Must not report a capability that requires a permission unless that
    /// permission has been verified at the time of the call.
    virtual BackendCapabilities capabilities() const = 0;

    /// Returns true when the named capability is available.
    bool has(BackendCapability cap) const {
        for (const auto& c : capabilities()) {
            if (c == cap) return true;
        }
        return false;
    }

    // ─── Display geometry ─────────────────────────────────────────────────

    /// Returns current display list. May refresh on each call (display hotplug).
    virtual Result<std::vector<DisplayInfo>> displays() = 0;

    // ─── Pointer movement ─────────────────────────────────────────────────

    /// Move pointer to a normalized position on a named display.
    virtual Result<void> move_to(const PointerTarget& target) = 0;

    /// Move pointer by a relative delta in display pixels (backend clamps to bounds).
    virtual Result<void> move_by(double dx, double dy) = 0;

    // ─── Mouse buttons ────────────────────────────────────────────────────

    /// Press or release a mouse button. The backend tracks held state.
    virtual Result<void> set_button(MouseButton button, bool down) = 0;

    // ─── Scroll ───────────────────────────────────────────────────────────

    /// Send a scroll event. horizontal and vertical are in logical notch units
    /// (positive = right / up). The backend maps to OS wheel events.
    virtual Result<void> scroll(double horizontal, double vertical) = 0;

    // ─── Keyboard ─────────────────────────────────────────────────────────

    /// Execute a semantic key action. The backend maps SemanticKey to OS key codes.
    virtual Result<void> key_action(const KeyAction& action) = 0;

    // ─── Safety ───────────────────────────────────────────────────────────

    /// Release every tracked button and key. Must never throw.
    /// Called on session disconnect, worker crash, and shutdown.
    virtual Result<void> release_all() noexcept = 0;

    /// Orderly shutdown. Must call release_all() internally.
    virtual Result<void> shutdown() noexcept = 0;

    /// Poll native hardware/OS state for emergency hotkeys (Ctrl+Shift+Q = EmergencyStop,
    /// Ctrl+Shift+G = TogglePause) independent of Python, daemon, and UI (D4).
    virtual EmergencyHotkeyAction poll_emergency_hotkey() noexcept {
        return EmergencyHotkeyAction::None;
    }

    // ─── Cursor query ─────────────────────────────────────────────────────

    /// Returns current cursor position in normalized coordinates on its display.
    /// If unsupported, returns an error result (not an exception).
    virtual Result<PointerTarget> get_cursor_position() {
        return Result<PointerTarget>::fail(
            "get_cursor_position not supported by this backend",
            ResultStatus::UNSUPPORTED_CAPABILITY
        );
    }

    /// Returns structured cursor telemetry (coordinates, display, timestamp, freshness).
    virtual Result<CursorTelemetry> query_cursor_telemetry() {
        auto pos = get_cursor_position();
        if (pos.is_error()) {
            return Result<CursorTelemetry>::fail(pos.error().message, pos.error().status);
        }
        CursorTelemetry tel;
        tel.display_id       = pos.value().display_id.empty() ? "primary" : pos.value().display_id;
        tel.normalized_x     = pos.value().normalized_x;
        tel.normalized_y     = pos.value().normalized_y;
        tel.coordinate_space = "normalized";
        tel.fresh            = true;
        tel.age_ms           = 0;
        tel.timestamp_ms     = std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now().time_since_epoch()
        ).count();

        auto disp = displays();
        if (disp.is_ok() && !disp.value().empty()) {
            const DisplayInfo* matched = &disp.value().front();
            for (const auto& d : disp.value()) {
                if (d.id == tel.display_id) {
                    matched = &d;
                    break;
                }
            }
            tel.pixel_x = matched->origin_x + tel.normalized_x * std::max(1.0, matched->width - 1.0);
            tel.pixel_y = matched->origin_y + tel.normalized_y * std::max(1.0, matched->height - 1.0);
        }
        return Result<CursorTelemetry>::ok(std::move(tel));
    }

protected:
    IInputBackend() = default;
};

} // namespace platform
} // namespace gestureflow
