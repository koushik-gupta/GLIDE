/**
 * @file platform/DisplayMath.hpp
 * @brief Platform-independent multi-monitor coordinate conversion and DPI resolution helpers.
 *
 * Coordinate & DPI Contract (§12, Phase 2.2 §7, Final Hardening §3):
 *   - Under Per-Monitor DPI Awareness V2, monitor origins (origin_x, origin_y)
 *     and dimensions (width, height) are reported in physical virtual-desktop pixels,
 *     and scale_factor = monitor_dpi / 96.0 (1.0 at 100%, 1.25 at 125%, 1.5 at 150%, 2.0 at 200%).
 *   - If SetProcessDpiAwarenessContext returns ERROR_ACCESS_DENIED because DPI awareness
 *     was locked earlier in the process, the existing context is verified and the calling
 *     thread is promoted via SetThreadDpiAwarenessContext(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
 *     if a context mismatch is detected.
 *   - Monitor DPI is resolved using DPI-aware GetDpiForWindow on a single cached hidden
 *     probe HWND positioned on the target monitor during topology refresh (never creating
 *     or destroying windows on cursor movement), with ordered fallbacks to GetDpiForMonitor,
 *     GetDpiForSystem, and GetDeviceCaps(LOGPIXELSX).
 *   - Because monitor bounds are already in physical pixels under Per-Monitor V2,
 *     normalized display coordinates [0.0, 1.0] map directly into [origin_x, origin_x + width - 1]
 *     without multiplying or dividing by scale_factor a second time.
 *   - Virtual desktop bounds span [min(origin_x), max(origin_x + width)) across
 *     all active monitors, supporting negative secondary-monitor origins.
 */

#pragma once

#include "platform/Types.hpp"
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <string>
#include <vector>

namespace gestureflow {
namespace platform {

// ─── DPI Resolution Enums & Structs (Final Hardening §3) ─────────────────────

enum class DpiContextMode {
    PerMonitorV2,
    PerMonitorV1,
    SystemAware,
    Unaware,
    Unknown,
};

enum class DpiQuerySource {
    WindowDpi,
    MonitorEffectiveDpi,
    SystemDpi,
    DeviceCapsDpi,
    Default96,
};

struct DpiContextResolution {
    DpiContextMode effective_mode            = DpiContextMode::Unknown;
    bool           promoted_thread_context   = false;
    bool           context_mismatch_detected = false;
};

struct MonitorDpiResolution {
    double         scale_factor = 1.0;
    uint32_t       dpi          = 96;
    DpiQuerySource source       = DpiQuerySource::Default96;
};

/// Resolve the effective DPI awareness state after attempting process-wide
/// Per-Monitor V2 initialization, including verification of an already-locked
/// process context (ERROR_ACCESS_DENIED) and per-thread promotion fallback.
inline DpiContextResolution resolve_dpi_context_after_set_attempt(
    bool           set_pm_v2_succeeded,
    bool           access_denied,
    DpiContextMode existing_thread_mode,
    bool           thread_promote_pm_v2_succeeded,
    bool           set_pm_v1_succeeded,
    bool           set_system_dpi_succeeded
) noexcept {
    if (set_pm_v2_succeeded) {
        return {DpiContextMode::PerMonitorV2, false, false};
    }
    if (access_denied) {
        if (existing_thread_mode == DpiContextMode::PerMonitorV2) {
            return {DpiContextMode::PerMonitorV2, false, false};
        }
        // Existing process/thread context is NOT PerMonitorV2 (mismatch detected)
        if (thread_promote_pm_v2_succeeded) {
            return {DpiContextMode::PerMonitorV2, true, true};
        }
        if (existing_thread_mode != DpiContextMode::Unknown) {
            return {existing_thread_mode, false, true};
        }
        return {DpiContextMode::SystemAware, false, true};
    }
    if (set_pm_v1_succeeded) {
        return {DpiContextMode::PerMonitorV1, false, false};
    }
    if (thread_promote_pm_v2_succeeded) {
        return {DpiContextMode::PerMonitorV2, true, false};
    }
    if (set_system_dpi_succeeded) {
        return {DpiContextMode::SystemAware, false, false};
    }
    return {DpiContextMode::Unaware, false, true};
}

/// Resolve a monitor's DPI and scale factor using the ordered API fallback chain:
///   1. GetDpiForWindow(cached_probe_hwnd) — primary DPI-aware path
///   2. GetDpiForMonitor(hMonitor, MDT_EFFECTIVE_DPI) — Windows 8.1 fallback
///   3. GetDpiForSystem() — Windows 10 system fallback
///   4. GetDeviceCaps(LOGPIXELSX) — legacy GDI fallback
///   5. Default 96 DPI (scale_factor = 1.0)
inline MonitorDpiResolution resolve_monitor_dpi(
    uint32_t window_dpi_at_monitor,
    uint32_t shcore_effective_dpi,
    uint32_t system_dpi,
    uint32_t gdi_device_caps_dpi
) noexcept {
    auto valid_dpi = [](uint32_t d) noexcept { return d >= 48u && d <= 960u; };
    if (valid_dpi(window_dpi_at_monitor)) {
        return {static_cast<double>(window_dpi_at_monitor) / 96.0, window_dpi_at_monitor, DpiQuerySource::WindowDpi};
    }
    if (valid_dpi(shcore_effective_dpi)) {
        return {static_cast<double>(shcore_effective_dpi) / 96.0, shcore_effective_dpi, DpiQuerySource::MonitorEffectiveDpi};
    }
    if (valid_dpi(system_dpi)) {
        return {static_cast<double>(system_dpi) / 96.0, system_dpi, DpiQuerySource::SystemDpi};
    }
    if (valid_dpi(gdi_device_caps_dpi)) {
        return {static_cast<double>(gdi_device_caps_dpi) / 96.0, gdi_device_caps_dpi, DpiQuerySource::DeviceCapsDpi};
    }
    return {1.0, 96u, DpiQuerySource::Default96};
}

// ─── Virtual Desktop & Coordinate Math ───────────────────────────────────────

struct VirtualDesktopBounds {
    int64_t origin_x = 0;
    int64_t origin_y = 0;
    int64_t width    = 1920;
    int64_t height   = 1080;
};

struct SendInputNormalizedPoint {
    int64_t pixel_x     = 0;
    int64_t pixel_y     = 0;
    int32_t sendinput_x = 0; // [0, 65535] across virtual desktop
    int32_t sendinput_y = 0; // [0, 65535] across virtual desktop
};

/// Compute the bounding virtual desktop rectangle from a list of physical monitors.
inline VirtualDesktopBounds compute_virtual_desktop_bounds(const std::vector<DisplayInfo>& displays) noexcept {
    if (displays.empty()) {
        return {0, 0, 1920, 1080};
    }
    double min_x = displays.front().origin_x;
    double min_y = displays.front().origin_y;
    double max_x = displays.front().origin_x + std::max(1.0, displays.front().width);
    double max_y = displays.front().origin_y + std::max(1.0, displays.front().height);

    for (std::size_t i = 1; i < displays.size(); ++i) {
        const auto& d = displays[i];
        min_x = std::min(min_x, d.origin_x);
        min_y = std::min(min_y, d.origin_y);
        max_x = std::max(max_x, d.origin_x + std::max(1.0, d.width));
        max_y = std::max(max_y, d.origin_y + std::max(1.0, d.height));
    }

    return {
        static_cast<int64_t>(std::llround(min_x)),
        static_cast<int64_t>(std::llround(min_y)),
        std::max<int64_t>(1, static_cast<int64_t>(std::llround(max_x - min_x))),
        std::max<int64_t>(1, static_cast<int64_t>(std::llround(max_y - min_y)))
    };
}

/// Map a normalized [0.0, 1.0] PointerTarget on a specific monitor into virtual-desktop
/// physical pixels and Win32 SendInput [0, 65535] MOUSEEVENTF_VIRTUALDESK coordinates.
/// Never multiplies or divides by scale_factor twice.
inline Result<SendInputNormalizedPoint> map_target_to_sendinput(
    const PointerTarget& target,
    const std::vector<DisplayInfo>& displays,
    const VirtualDesktopBounds& vdesk
) {
    if (!std::isfinite(target.normalized_x) || !std::isfinite(target.normalized_y) ||
        target.normalized_x < 0.0 || target.normalized_x > 1.0 ||
        target.normalized_y < 0.0 || target.normalized_y > 1.0) {
        return Result<SendInputNormalizedPoint>::fail(
            "PointerTarget coordinates must be finite numbers in [0.0, 1.0]",
            ResultStatus::INVALID_REQUEST
        );
    }

    const double nx = std::clamp(target.normalized_x, 0.0, 1.0);
    const double ny = std::clamp(target.normalized_y, 0.0, 1.0);

    double disp_ox = static_cast<double>(vdesk.origin_x);
    double disp_oy = static_cast<double>(vdesk.origin_y);
    double disp_w  = static_cast<double>(vdesk.width);
    double disp_h  = static_cast<double>(vdesk.height);

    const std::string req_id = target.display_id.empty() ? "primary" : target.display_id;
    if (req_id != "virtual") {
        bool found = false;
        for (const auto& d : displays) {
            if (d.id == req_id || (req_id == "primary" && d.primary)) {
                disp_ox = d.origin_x;
                disp_oy = d.origin_y;
                disp_w  = std::max(1.0, d.width);
                disp_h  = std::max(1.0, d.height);
                found   = true;
                break;
            }
        }
        if (!found) {
            return Result<SendInputNormalizedPoint>::fail(
                "Unknown display_id: " + req_id,
                ResultStatus::INVALID_REQUEST
            );
        }
    }

    const double target_px_d = disp_ox + nx * std::max(0.0, disp_w - 1.0);
    const double target_py_d = disp_oy + ny * std::max(0.0, disp_h - 1.0);

    const int64_t pixel_x = static_cast<int64_t>(std::llround(target_px_d));
    const int64_t pixel_y = static_cast<int64_t>(std::llround(target_py_d));

    const double v_denom_x = std::max(1.0, static_cast<double>(vdesk.width - 1));
    const double v_denom_y = std::max(1.0, static_cast<double>(vdesk.height - 1));

    const double rel_vx = std::clamp(
        (static_cast<double>(pixel_x) - static_cast<double>(vdesk.origin_x)) / v_denom_x,
        0.0, 1.0
    );
    const double rel_vy = std::clamp(
        (static_cast<double>(pixel_y) - static_cast<double>(vdesk.origin_y)) / v_denom_y,
        0.0, 1.0
    );

    SendInputNormalizedPoint out;
    out.pixel_x     = pixel_x;
    out.pixel_y     = pixel_y;
    out.sendinput_x = static_cast<int32_t>(std::llround(rel_vx * 65535.0));
    out.sendinput_y = static_cast<int32_t>(std::llround(rel_vy * 65535.0));
    return Result<SendInputNormalizedPoint>::ok(out);
}

inline Result<SendInputNormalizedPoint> map_target_to_sendinput(
    const PointerTarget& target,
    const std::vector<DisplayInfo>& displays
) {
    return map_target_to_sendinput(target, displays, compute_virtual_desktop_bounds(displays));
}

/// Map a physical virtual-desktop cursor coordinate (px, py) back into the
/// owning monitor's normalized [0.0, 1.0] PointerTarget.
inline Result<PointerTarget> map_cursor_pixel_to_target(
    double px,
    double py,
    const std::vector<DisplayInfo>& displays,
    const VirtualDesktopBounds& vdesk
) {
    if (!std::isfinite(px) || !std::isfinite(py)) {
        return Result<PointerTarget>::fail("Non-finite cursor pixel coordinates", ResultStatus::INVALID_REQUEST);
    }

    for (const auto& d : displays) {
        const double w = std::max(1.0, d.width);
        const double h = std::max(1.0, d.height);
        if (px >= d.origin_x && px < d.origin_x + w &&
            py >= d.origin_y && py < d.origin_y + h) {
            const double nx = (px - d.origin_x) / std::max(1.0, w - 1.0);
            const double ny = (py - d.origin_y) / std::max(1.0, h - 1.0);
            return Result<PointerTarget>::ok({
                d.id,
                std::clamp(nx, 0.0, 1.0),
                std::clamp(ny, 0.0, 1.0)
            });
        }
    }

    // If slightly outside monitor bounds, project onto primary or virtual desktop
    for (const auto& d : displays) {
        if (d.primary || d.id == "primary") {
            const double w = std::max(1.0, d.width);
            const double h = std::max(1.0, d.height);
            return Result<PointerTarget>::ok({
                d.id,
                std::clamp((px - d.origin_x) / std::max(1.0, w - 1.0), 0.0, 1.0),
                std::clamp((py - d.origin_y) / std::max(1.0, h - 1.0), 0.0, 1.0)
            });
        }
    }

    const double nx = (px - static_cast<double>(vdesk.origin_x))
                      / static_cast<double>(std::max<int64_t>(1, vdesk.width - 1));
    const double ny = (py - static_cast<double>(vdesk.origin_y))
                      / static_cast<double>(std::max<int64_t>(1, vdesk.height - 1));
    return Result<PointerTarget>::ok({
        "primary",
        std::clamp(nx, 0.0, 1.0),
        std::clamp(ny, 0.0, 1.0)
    });
}

inline Result<PointerTarget> map_cursor_pixel_to_target(
    double px,
    double py,
    const std::vector<DisplayInfo>& displays
) {
    return map_cursor_pixel_to_target(px, py, displays, compute_virtual_desktop_bounds(displays));
}

} // namespace platform
} // namespace gestureflow
