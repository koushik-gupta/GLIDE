/**
 * @file platform/macos/QuartzBackend.cpp
 * @brief macOS Quartz/CoreGraphics implementation of IInputBackend.
 *
 * Uses CGEvent APIs for mouse/keyboard injection, and
 * AXIsProcessTrusted for non-prompting permission checking.
 * All CoreGraphics/Accessibility headers are confined to this file.
 */

#if defined(__APPLE__) && defined(__MACH__)

#include "platform/macos/QuartzBackend.hpp"
#include "platform/detail/ReleaseTracking.hpp"

#include <ApplicationServices/ApplicationServices.h>
#include <Carbon/Carbon.h>

#include <algorithm>
#include <cmath>
#include <iostream>
#include <unordered_set>
#include <vector>

namespace gestureflow {
namespace platform {
namespace macos {

static CGEventType mouse_event_type(uint8_t button, bool down) {
    switch (button) {
        case 0: return down ? kCGEventLeftMouseDown  : kCGEventLeftMouseUp;
        case 1: return down ? kCGEventRightMouseDown : kCGEventRightMouseUp;
        default: return down ? kCGEventOtherMouseDown : kCGEventOtherMouseUp;
    }
}

static CGMouseButton cg_mouse_button(uint8_t button) {
    switch (button) {
        case 0: return kCGMouseButtonLeft;
        case 1: return kCGMouseButtonRight;
        default: return kCGMouseButtonCenter;
    }
}

static uint16_t semantic_to_keycode(SemanticKey key) {
    switch (key) {
        case SemanticKey::Left:         return kVK_LeftArrow;
        case SemanticKey::Right:        return kVK_RightArrow;
        case SemanticKey::Up:           return kVK_UpArrow;
        case SemanticKey::Down:         return kVK_DownArrow;
        case SemanticKey::Tab:          return kVK_Tab;
        case SemanticKey::Enter:        return kVK_Return;
        case SemanticKey::Escape:       return kVK_Escape;
        case SemanticKey::Space:        return kVK_Space;
        case SemanticKey::Delete:       return kVK_ForwardDelete;
        case SemanticKey::Backspace:    return kVK_Delete;
        case SemanticKey::LeftControl:  return kVK_Control;
        case SemanticKey::RightControl: return kVK_RightControl;
        case SemanticKey::LeftShift:    return kVK_Shift;
        case SemanticKey::RightShift:   return kVK_RightShift;
        case SemanticKey::LeftAlt:      return kVK_Option;
        case SemanticKey::RightAlt:     return kVK_RightOption;
        case SemanticKey::LeftMeta:     return kVK_Command;
        case SemanticKey::RightMeta:    return kVK_RightCommand;
        case SemanticKey::F1:           return kVK_F1;
        case SemanticKey::F2:           return kVK_F2;
        case SemanticKey::F3:           return kVK_F3;
        case SemanticKey::F4:           return kVK_F4;
        case SemanticKey::F5:           return kVK_F5;
        case SemanticKey::F6:           return kVK_F6;
        case SemanticKey::F7:           return kVK_F7;
        case SemanticKey::F8:           return kVK_F8;
        case SemanticKey::F9:           return kVK_F9;
        case SemanticKey::F10:          return kVK_F10;
        case SemanticKey::F11:          return kVK_F11;
        case SemanticKey::F12:          return kVK_F12;
        case SemanticKey::VolumeUp:     return kVK_VolumeUp;
        case SemanticKey::VolumeDown:   return kVK_VolumeDown;
        case SemanticKey::VolumeMute:   return kVK_Mute;
        default: return 0xFFFF;
    }
}

static CGEventFlags modifier_to_cg_flag(SemanticKey mod) {
    switch (mod) {
        case SemanticKey::LeftControl:
        case SemanticKey::RightControl: return kCGEventFlagMaskControl;
        case SemanticKey::LeftShift:
        case SemanticKey::RightShift:   return kCGEventFlagMaskShift;
        case SemanticKey::LeftAlt:
        case SemanticKey::RightAlt:     return kCGEventFlagMaskAlternate;
        case SemanticKey::LeftMeta:
        case SemanticKey::RightMeta:    return kCGEventFlagMaskCommand;
        default:                        return 0;
    }
}

QuartzBackend::QuartzBackend() {
    m_accessibility_ok = has_accessibility_permission();
    if (!m_accessibility_ok) {
        std::cerr << "[QuartzBackend] Accessibility permission is NOT granted. "
                     "Open System Settings -> Privacy & Security -> Accessibility "
                     "and enable this application.\n";
    }
}

QuartzBackend::~QuartzBackend() {
    shutdown();
}

bool QuartzBackend::has_accessibility_permission() const {
    return AXIsProcessTrusted();
}

BackendCapabilities QuartzBackend::capabilities() const {
    if (!const_cast<QuartzBackend*>(this)->has_accessibility_permission()) {
        return {};
    }
    return {
        BackendCapability::PointerMove,
        BackendCapability::LeftButton,
        BackendCapability::RightButton,
        BackendCapability::MiddleButton,
        BackendCapability::VerticalScroll,
        BackendCapability::HorizontalScroll,
        BackendCapability::KeyboardInput,
        BackendCapability::CursorPositionReadback,
        BackendCapability::GlobalPhysicalInputMonitor,
        BackendCapability::EmergencyHotkey,
        BackendCapability::MultiDisplayGeometry,
    };
}

Result<std::vector<DisplayInfo>> QuartzBackend::displays() {
    uint32_t display_count = 0;
    if (CGGetActiveDisplayList(0, nullptr, &display_count) != kCGErrorSuccess || display_count == 0) {
        return Result<std::vector<DisplayInfo>>::fail(
            "[QuartzBackend] Cannot enumerate displays", ResultStatus::BACKEND_FAILURE
        );
    }

    std::vector<CGDirectDisplayID> ids(display_count);
    if (CGGetActiveDisplayList(display_count, ids.data(), &display_count) != kCGErrorSuccess) {
        return Result<std::vector<DisplayInfo>>::fail(
            "[QuartzBackend] CGGetActiveDisplayList failed", ResultStatus::BACKEND_FAILURE
        );
    }

    std::vector<DisplayInfo> result;
    result.reserve(display_count);
    for (uint32_t i = 0; i < display_count; ++i) {
        CGRect bounds = CGDisplayBounds(ids[i]);
        const bool is_main = (CGDisplayIsMain(ids[i]) != 0);

        double scale = 1.0;
        if (CGDisplayModeRef mode = CGDisplayCopyDisplayMode(ids[i])) {
            const double pixel_w = static_cast<double>(CGDisplayModeGetPixelWidth(mode));
            const double point_w = static_cast<double>(std::max(1.0, bounds.size.width));
            if (pixel_w > 0.0) {
                scale = pixel_w / point_w;
            }
            CGDisplayModeRelease(mode);
        } else {
            scale = static_cast<double>(CGDisplayPixelsWide(ids[i]))
                    / static_cast<double>(std::max(1.0, bounds.size.width));
        }

        DisplayInfo info;
        // Stable hardware CGDirectDisplayID for non-primary monitors
        info.id           = is_main ? "primary" : ("display_" + std::to_string(ids[i]));
        info.origin_x     = bounds.origin.x;
        info.origin_y     = bounds.origin.y;
        info.width        = bounds.size.width;
        info.height       = bounds.size.height;
        info.scale_factor = scale;
        info.primary      = is_main;
        result.push_back(std::move(info));
    }

    std::sort(result.begin(), result.end(), [](const DisplayInfo& a, const DisplayInfo& b) {
        if (a.primary != b.primary) return a.primary > b.primary;
        return a.id < b.id;
    });

    return Result<std::vector<DisplayInfo>>::ok(std::move(result));
}

Result<void> QuartzBackend::move_to(const PointerTarget& target) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!has_accessibility_permission()) {
        return Result<void>::fail("[QuartzBackend] No Accessibility permission", ResultStatus::PERMISSION_DENIED);
    }
    if (!std::isfinite(target.normalized_x) || !std::isfinite(target.normalized_y) ||
        target.normalized_x < 0.0 || target.normalized_x > 1.0 ||
        target.normalized_y < 0.0 || target.normalized_y > 1.0) {
        return Result<void>::fail("[QuartzBackend] Coordinates out of [0,1] bounds", ResultStatus::INVALID_REQUEST);
    }

    auto disp_res = displays();
    if (disp_res.is_error()) return Result<void>::fail(disp_res.error().message, disp_res.status());

    const std::string req_id = target.display_id.empty() ? "primary" : target.display_id;
    const DisplayInfo* matched = nullptr;
    for (const auto& d : disp_res.value()) {
        if (d.id == req_id || (req_id == "primary" && d.primary)) {
            matched = &d;
            break;
        }
    }
    if (!matched) {
        return Result<void>::fail("[QuartzBackend] Unknown display_id: " + req_id, ResultStatus::INVALID_REQUEST);
    }

    double px = matched->origin_x + std::clamp(target.normalized_x, 0.0, 1.0) * std::max(0.0, matched->width - 1.0);
    double py = matched->origin_y + std::clamp(target.normalized_y, 0.0, 1.0) * std::max(0.0, matched->height - 1.0);
    CGPoint pt = CGPointMake(px, py);

    CGEventType etype = kCGEventMouseMoved;
    if (m_buttons_down.count(0))      etype = kCGEventLeftMouseDragged;
    else if (m_buttons_down.count(1)) etype = kCGEventRightMouseDragged;

    CGEventRef ev = CGEventCreateMouseEvent(nullptr, etype, pt, kCGMouseButtonLeft);
    if (!ev) return Result<void>::fail("[QuartzBackend] CGEventCreateMouseEvent failed", ResultStatus::BACKEND_FAILURE);
    CGEventPost(kCGSessionEventTap, ev);
    CFRelease(ev);
    return Result<void>::ok();
}

Result<void> QuartzBackend::move_by(double dx, double dy) {
    auto cur = get_cursor_position();
    if (cur.is_error()) return Result<void>::fail(cur.error().message, cur.status());
    auto disp_res = displays();
    if (disp_res.is_error()) return Result<void>::fail(disp_res.error().message, disp_res.status());

    const DisplayInfo* d = &disp_res.value().front();
    for (const auto& item : disp_res.value()) {
        if (item.id == cur.value().display_id) {
            d = &item;
            break;
        }
    }
    double nx = cur.value().normalized_x + dx / std::max(1.0, d->width);
    double ny = cur.value().normalized_y + dy / std::max(1.0, d->height);
    return move_to({d->id, std::clamp(nx, 0.0, 1.0), std::clamp(ny, 0.0, 1.0)});
}

Result<void> QuartzBackend::set_button(MouseButton button, bool down) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!has_accessibility_permission()) {
        return Result<void>::fail("[QuartzBackend] No Accessibility permission", ResultStatus::PERMISSION_DENIED);
    }

    uint8_t btn = static_cast<uint8_t>(button);
    bool already = down ? (m_buttons_down.count(btn) > 0) : (m_buttons_down.count(btn) == 0);
    if (already) return Result<void>::ok();

    CGEventRef tmp = CGEventCreate(nullptr);
    if (!tmp) return Result<void>::fail("[QuartzBackend] CGEventCreate failed", ResultStatus::BACKEND_FAILURE);
    CGPoint cur_pt = CGEventGetLocation(tmp);
    CFRelease(tmp);

    CGEventType etype = mouse_event_type(btn, down);
    CGMouseButton cg_btn = cg_mouse_button(btn);
    CGEventRef ev = CGEventCreateMouseEvent(nullptr, etype, cur_pt, cg_btn);
    if (!ev) return Result<void>::fail("[QuartzBackend] CGEventCreateMouseEvent failed", ResultStatus::BACKEND_FAILURE);
    CGEventPost(kCGSessionEventTap, ev);
    CFRelease(ev);

    if (down) m_buttons_down.insert(btn);
    else      m_buttons_down.erase(btn);
    return Result<void>::ok();
}

Result<void> QuartzBackend::scroll(double horizontal, double vertical) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!has_accessibility_permission()) {
        return Result<void>::fail("[QuartzBackend] No Accessibility permission", ResultStatus::PERMISSION_DENIED);
    }

    int32_t vert  = static_cast<int32_t>(vertical   * 3.0);
    int32_t horiz = static_cast<int32_t>(horizontal * 3.0);
    CGEventRef ev = CGEventCreateScrollWheelEvent(nullptr, kCGScrollEventUnitLine, 2, vert, horiz);
    if (!ev) return Result<void>::fail("[QuartzBackend] CGEventCreateScrollWheelEvent failed", ResultStatus::BACKEND_FAILURE);
    CGEventPost(kCGSessionEventTap, ev);
    CFRelease(ev);
    return Result<void>::ok();
}

Result<void> QuartzBackend::key_action(const KeyAction& action) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!has_accessibility_permission()) {
        return Result<void>::fail("[QuartzBackend] No Accessibility permission", ResultStatus::PERMISSION_DENIED);
    }

    KeyAction resolved = action;
    if (action.key == SemanticKey::VirtualDesktopNext) {
        resolved.key = SemanticKey::Right;
        resolved.modifiers = {SemanticKey::LeftControl};
        resolved.atomic_chord = true;
    } else if (action.key == SemanticKey::VirtualDesktopPrev) {
        resolved.key = SemanticKey::Left;
        resolved.modifiers = {SemanticKey::LeftControl};
        resolved.atomic_chord = true;
    } else if (action.key == SemanticKey::WindowSwitcher) {
        resolved.key = SemanticKey::Tab;
        resolved.modifiers = {SemanticKey::LeftMeta};
        resolved.atomic_chord = true;
    }

    uint16_t main_kc = semantic_to_keycode(resolved.key);
    if (main_kc == 0xFFFF) {
        return Result<void>::fail("[QuartzBackend] Unknown SemanticKey", ResultStatus::INVALID_REQUEST);
    }

    std::vector<uint16_t> mod_kcs;
    std::unordered_set<uint16_t> seen_mods;
    CGEventFlags flags = 0;
    for (SemanticKey mod : resolved.modifiers) {
        if (!is_modifier_key(mod)) {
            return Result<void>::fail("[QuartzBackend] Non-modifier in modifiers", ResultStatus::INVALID_REQUEST);
        }
        uint16_t mkc = semantic_to_keycode(mod);
        if (mkc == 0xFFFF) {
            return Result<void>::fail("[QuartzBackend] Unknown modifier key", ResultStatus::INVALID_REQUEST);
        }
        if (!seen_mods.insert(mkc).second) {
            return Result<void>::fail("[QuartzBackend] Duplicate modifier key", ResultStatus::INVALID_REQUEST);
        }
        mod_kcs.push_back(mkc);
        flags |= modifier_to_cg_flag(mod);
    }

    auto post_key = [&](uint16_t kc, bool is_down, CGEventFlags ev_flags) -> Result<void> {
        CGEventRef ev = CGEventCreateKeyboardEvent(nullptr, static_cast<CGKeyCode>(kc), is_down);
        if (!ev) {
            return Result<void>::fail("[QuartzBackend] CGEventCreateKeyboardEvent failed", ResultStatus::BACKEND_FAILURE);
        }
        if (ev_flags != 0) {
            CGEventSetFlags(ev, ev_flags);
        }
        CGEventPost(kCGSessionEventTap, ev);
        CFRelease(ev);
        return Result<void>::ok();
    };

    auto rollback_mods = [&](const std::vector<uint16_t>& pressed_mods) {
        for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
            if (post_key(*it, false, 0).is_ok()) {
                m_keys_down.erase(*it);
            }
        }
    };

    if (resolved.atomic_chord) {
        std::vector<uint16_t> pressed_mods;
        for (uint16_t mkc : mod_kcs) {
            auto r = post_key(mkc, true, flags);
            if (r.is_error()) {
                rollback_mods(pressed_mods);
                return r;
            }
            m_keys_down.insert(mkc);
            pressed_mods.push_back(mkc);
        }

        auto r_down = post_key(main_kc, true, flags);
        if (r_down.is_error()) {
            rollback_mods(pressed_mods);
            return r_down;
        }
        m_keys_down.insert(main_kc);

        auto r_up = post_key(main_kc, false, flags);
        // §4: only erase main_kc if release succeeded
        if (r_up.is_ok()) {
            m_keys_down.erase(main_kc);
        }

        // §4: release modifiers, collect first error but attempt all
        Result<void> mod_err = Result<void>::ok();
        for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
            auto mr = post_key(*it, false, 0);
            if (mr.is_ok()) {
                m_keys_down.erase(*it);
            } else if (mod_err.is_ok()) {
                mod_err = mr;
            }
        }
        return r_up.is_error() ? r_up : mod_err;
    }

    if (resolved.down) {
        std::vector<uint16_t> pressed_mods;
        for (uint16_t mkc : mod_kcs) {
            auto r = post_key(mkc, true, flags);
            if (r.is_error()) {
                rollback_mods(pressed_mods);
                return r;
            }
            m_keys_down.insert(mkc);
            pressed_mods.push_back(mkc);
        }
        auto r = post_key(main_kc, true, flags);
        if (r.is_error()) {
            rollback_mods(pressed_mods);
            return r;
        }
        m_keys_down.insert(main_kc);
        return Result<void>::ok();
    } else {
        auto r_main = post_key(main_kc, false, 0);
        // §4: only erase on success
        if (r_main.is_ok()) {
            m_keys_down.erase(main_kc);
        }
        Result<void> mod_err = Result<void>::ok();
        for (auto it = mod_kcs.rbegin(); it != mod_kcs.rend(); ++it) {
            auto mr = post_key(*it, false, 0);
            if (mr.is_ok()) {
                m_keys_down.erase(*it);
            } else if (mod_err.is_ok()) {
                mod_err = mr;
            }
        }
        return r_main.is_error() ? r_main : mod_err;
    }
}

Result<void> QuartzBackend::release_all() noexcept {
    std::lock_guard<std::mutex> lock(m_mutex);

    bool all_ok = true;
    CGPoint cur_pt = CGPointMake(0, 0);
    CGEventRef cursor_event = CGEventCreate(nullptr);
    const bool have_cursor = cursor_event != nullptr;
    if (cursor_event) {
        cur_pt = CGEventGetLocation(cursor_event);
        CFRelease(cursor_event);
    }

    if (!have_cursor && !m_buttons_down.empty()) {
        all_ok = false;
    } else {
        all_ok = detail::release_tracked(m_buttons_down, [&](uint8_t btn) {
            const CGEventType type = mouse_event_type(btn, false);
            const CGMouseButton button = cg_mouse_button(btn);
            CGEventRef event = CGEventCreateMouseEvent(nullptr, type, cur_pt, button);
            if (!event) return false;
            CGEventPost(kCGSessionEventTap, event);
            CFRelease(event);
            // CGEventPost returns void: successful creation + submission is
            // the strongest completion signal exposed by CoreGraphics.
            return true;
        }) && all_ok;
    }

    all_ok = detail::release_tracked(m_keys_down, [&](uint16_t keycode) {
        CGEventRef event = CGEventCreateKeyboardEvent(
            nullptr, static_cast<CGKeyCode>(keycode), false
        );
        if (!event) return false;
        CGEventPost(kCGSessionEventTap, event);
        CFRelease(event);
        return true;
    }) && all_ok;

    return all_ok
        ? Result<void>::ok()
        : Result<void>::fail(
            "[QuartzBackend] release_all: one or more releases could not be submitted; outstanding inputs remain tracked for retry",
            ResultStatus::BACKEND_FAILURE
        );
}

Result<void> QuartzBackend::shutdown() noexcept {
    return release_all();
}

Result<PointerTarget> QuartzBackend::get_cursor_position() {
    CGEventRef ev = CGEventCreate(nullptr);
    if (!ev) return Result<PointerTarget>::fail("[QuartzBackend] CGEventCreate failed", ResultStatus::BACKEND_FAILURE);
    CGPoint pt = CGEventGetLocation(ev);
    CFRelease(ev);

    auto disp_res = displays();
    if (disp_res.is_error()) return Result<PointerTarget>::fail(disp_res.error().message, disp_res.status());

    for (const auto& d : disp_res.value()) {
        if (pt.x >= d.origin_x && pt.x < d.origin_x + d.width &&
            pt.y >= d.origin_y && pt.y < d.origin_y + d.height) {
            double nx = (pt.x - d.origin_x) / std::max(1.0, d.width - 1.0);
            double ny = (pt.y - d.origin_y) / std::max(1.0, d.height - 1.0);
            return Result<PointerTarget>::ok({d.id,
                std::clamp(nx, 0.0, 1.0),
                std::clamp(ny, 0.0, 1.0)});
        }
    }
    const auto& primary = disp_res.value().front();
    return Result<PointerTarget>::ok({primary.id,
        std::clamp((pt.x - primary.origin_x) / std::max(1.0, primary.width - 1.0), 0.0, 1.0),
        std::clamp((pt.y - primary.origin_y) / std::max(1.0, primary.height - 1.0), 0.0, 1.0)});
}

Result<CursorTelemetry> QuartzBackend::query_cursor_telemetry() {
    auto base = IInputBackend::query_cursor_telemetry();
    if (base.is_error()) return base;

    std::lock_guard<std::mutex> lock(m_mutex);
    const bool phys_l = CGEventSourceButtonState(kCGEventSourceStateHIDSystemState, kCGMouseButtonLeft) && (m_buttons_down.count(0) == 0);
    const bool phys_r = CGEventSourceButtonState(kCGEventSourceStateHIDSystemState, kCGMouseButtonRight) && (m_buttons_down.count(1) == 0);
    const bool phys_m = CGEventSourceButtonState(kCGEventSourceStateHIDSystemState, kCGMouseButtonCenter) && (m_buttons_down.count(2) == 0);
    base.value().physical_button_down = (phys_l || phys_r || phys_m);

    CGEventFlags hid_flags = CGEventSourceFlagsState(kCGEventSourceStateHIDSystemState);
    if ((hid_flags & (kCGEventFlagMaskControl | kCGEventFlagMaskShift | kCGEventFlagMaskAlternate | kCGEventFlagMaskCommand)) != 0
        && m_keys_down.empty()) {
        base.value().physical_key_down = true;
    }
    return base;
}

EmergencyHotkeyAction QuartzBackend::poll_emergency_hotkey() noexcept {
    std::lock_guard<std::mutex> lock(m_mutex);
    CGEventFlags hid_flags = CGEventSourceFlagsState(kCGEventSourceStateHIDSystemState);
    const bool ctrl_down  = (hid_flags & kCGEventFlagMaskControl) != 0;
    const bool shift_down = (hid_flags & kCGEventFlagMaskShift) != 0;
    if (!ctrl_down || !shift_down) {
        m_pause_hotkey_down = false;
        return EmergencyHotkeyAction::None;
    }

    if (CGEventSourceKeyState(kCGEventSourceStateHIDSystemState, kVK_ANSI_Q) && m_keys_down.count(kVK_ANSI_Q) == 0) {
        return EmergencyHotkeyAction::EmergencyStop;
    }
    if (CGEventSourceKeyState(kCGEventSourceStateHIDSystemState, kVK_ANSI_G) && m_keys_down.count(kVK_ANSI_G) == 0) {
        if (!m_pause_hotkey_down) {
            m_pause_hotkey_down = true;
            return EmergencyHotkeyAction::TogglePause;
        }
    } else {
        m_pause_hotkey_down = false;
    }
    return EmergencyHotkeyAction::None;
}

} // namespace macos
} // namespace platform
} // namespace gestureflow

#endif // __APPLE__
