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

// macOS system headers — confined to this .cpp only
#include <ApplicationServices/ApplicationServices.h>
#include <Carbon/Carbon.h>  // for kVK_ constants

#include <algorithm>
#include <cmath>
#include <iostream>
#include <vector>

namespace gestureflow {
namespace platform {
namespace macos {

// ─────────────────────────────────────────────────────────────────────────────
// Helpers
// ─────────────────────────────────────────────────────────────────────────────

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

// SemanticKey → macOS virtual key code (Carbon kVK_ constants)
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
        case SemanticKey::Delete:       return kVK_Delete;       // Forward delete
        case SemanticKey::Backspace:    return kVK_Delete;       // Backspace = kVK_Delete on macOS
        case SemanticKey::LeftControl:  return kVK_Control;
        case SemanticKey::LeftShift:    return kVK_Shift;
        case SemanticKey::LeftAlt:      return kVK_Option;
        case SemanticKey::LeftMeta:     return kVK_Command;
        case SemanticKey::F1:           return kVK_F1;
        case SemanticKey::F2:           return kVK_F2;
        case SemanticKey::F3:           return kVK_F3;
        case SemanticKey::F4:           return kVK_F4;
        case SemanticKey::VolumeUp:     return kVK_VolumeUp;
        case SemanticKey::VolumeDown:   return kVK_VolumeDown;
        case SemanticKey::VolumeMute:   return kVK_Mute;
        default: return 0xFFFF; // invalid
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Constructor / Destructor
// ─────────────────────────────────────────────────────────────────────────────

QuartzBackend::QuartzBackend() {
    m_accessibility_ok = has_accessibility_permission();
    if (!m_accessibility_ok) {
        std::cerr << "[QuartzBackend] Accessibility permission is NOT granted. "
                     "Open System Settings → Privacy & Security → Accessibility "
                     "and enable this application.\n";
    }
}

QuartzBackend::~QuartzBackend() {
    shutdown();
}

bool QuartzBackend::has_accessibility_permission() const {
    // Use the C API so this translation unit remains portable standard C++.
    // Permission prompts are initiated by the desktop shell, not by the backend.
    return AXIsProcessTrusted();
}

// ─────────────────────────────────────────────────────────────────────────────
// Capabilities
// ─────────────────────────────────────────────────────────────────────────────

BackendCapabilities QuartzBackend::capabilities() const {
    if (!const_cast<QuartzBackend*>(this)->has_accessibility_permission()) {
        // Without Accessibility, we cannot inject input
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
        BackendCapability::MultiDisplayGeometry,
    };
}

// ─────────────────────────────────────────────────────────────────────────────
// Displays
// ─────────────────────────────────────────────────────────────────────────────

Result<std::vector<DisplayInfo>> QuartzBackend::displays() {
    uint32_t display_count = 0;
    if (CGGetActiveDisplayList(0, nullptr, &display_count) != kCGErrorSuccess || display_count == 0) {
        return Result<std::vector<DisplayInfo>>::fail("[QuartzBackend] Cannot enumerate displays");
    }

    std::vector<CGDirectDisplayID> ids(display_count);
    CGGetActiveDisplayList(display_count, ids.data(), &display_count);

    std::vector<DisplayInfo> result;
    for (uint32_t i = 0; i < display_count; ++i) {
        CGRect bounds = CGDisplayBounds(ids[i]);
        DisplayInfo info;
        info.id           = (CGDisplayIsMain(ids[i]) ? "primary" : "display_" + std::to_string(i));
        info.origin_x     = bounds.origin.x;
        info.origin_y     = bounds.origin.y;
        info.width        = bounds.size.width;
        info.height       = bounds.size.height;
        info.scale_factor = static_cast<double>(CGDisplayPixelsWide(ids[i]))
                            / static_cast<double>(std::max(1.0, bounds.size.width));
        info.primary      = (CGDisplayIsMain(ids[i]) != 0);
        result.push_back(info);
    }
    return Result<std::vector<DisplayInfo>>::ok(std::move(result));
}

// ─────────────────────────────────────────────────────────────────────────────
// Pointer movement
// ─────────────────────────────────────────────────────────────────────────────

Result<void> QuartzBackend::move_to(const PointerTarget& target) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_accessibility_ok) return Result<void>::fail("[QuartzBackend] No Accessibility permission");

    auto disp_res = displays();
    if (disp_res.is_error()) return Result<void>::fail(disp_res.error().message);

    // Find the requested display
    double ox = 0, oy = 0, w = 1920, h = 1080;
    for (const auto& d : disp_res.value()) {
        if (d.id == target.display_id || target.display_id.empty()) {
            ox = d.origin_x; oy = d.origin_y;
            w  = d.width;    h  = d.height;
            break;
        }
    }

    double px = ox + std::clamp(target.normalized_x, 0.0, 1.0) * w;
    double py = oy + std::clamp(target.normalized_y, 0.0, 1.0) * h;
    CGPoint pt = CGPointMake(px, py);

    // Determine current held mouse button for move event type
    CGEventType etype = kCGEventMouseMoved;
    if (m_buttons_down.count(0)) etype = kCGEventLeftMouseDragged;
    else if (m_buttons_down.count(1)) etype = kCGEventRightMouseDragged;

    CGEventRef ev = CGEventCreateMouseEvent(nullptr, etype, pt, kCGMouseButtonLeft);
    if (!ev) return Result<void>::fail("[QuartzBackend] CGEventCreateMouseEvent failed");
    CGEventPost(kCGSessionEventTap, ev);
    CFRelease(ev);
    return Result<void>::ok();
}

Result<void> QuartzBackend::move_by(double dx, double dy) {
    // Get current cursor, then move_to(current + delta)
    auto cur = get_cursor_position();
    if (cur.is_error()) return Result<void>::fail(cur.error().message);
    auto disp_res = displays();
    if (disp_res.is_error()) return Result<void>::fail(disp_res.error().message);

    const auto& d = disp_res.value().front();
    double nx = cur.value().normalized_x + dx / std::max(1.0, d.width);
    double ny = cur.value().normalized_y + dy / std::max(1.0, d.height);
    return move_to({"primary", std::clamp(nx, 0.0, 1.0), std::clamp(ny, 0.0, 1.0)});
}

// ─────────────────────────────────────────────────────────────────────────────
// Buttons
// ─────────────────────────────────────────────────────────────────────────────

Result<void> QuartzBackend::set_button(MouseButton button, bool down) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_accessibility_ok) return Result<void>::fail("[QuartzBackend] No Accessibility permission");

    uint8_t btn = static_cast<uint8_t>(button);
    bool already = down ? (m_buttons_down.count(btn) > 0) : (m_buttons_down.count(btn) == 0);
    if (already) return Result<void>::ok();

    // Get current cursor pos
    CGEventRef tmp = CGEventCreate(nullptr);
    CGPoint cur_pt = CGEventGetLocation(tmp);
    CFRelease(tmp);

    CGEventType etype = mouse_event_type(btn, down);
    CGMouseButton cg_btn = cg_mouse_button(btn);
    CGEventRef ev = CGEventCreateMouseEvent(nullptr, etype, cur_pt, cg_btn);
    if (!ev) return Result<void>::fail("[QuartzBackend] CGEventCreateMouseEvent failed");
    CGEventPost(kCGSessionEventTap, ev);
    CFRelease(ev);

    if (down) m_buttons_down.insert(btn);
    else      m_buttons_down.erase(btn);
    return Result<void>::ok();
}

// ─────────────────────────────────────────────────────────────────────────────
// Scroll
// ─────────────────────────────────────────────────────────────────────────────

Result<void> QuartzBackend::scroll(double horizontal, double vertical) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_accessibility_ok) return Result<void>::fail("[QuartzBackend] No Accessibility permission");

    // CGEventCreateScrollWheelEvent: unit = kCGScrollEventUnitLine, + = up/right
    int32_t vert  = static_cast<int32_t>(vertical  * 3.0);   // 3 lines per notch
    int32_t horiz = static_cast<int32_t>(horizontal * 3.0);
    CGEventRef ev = CGEventCreateScrollWheelEvent(nullptr, kCGScrollEventUnitLine, 2, vert, horiz);
    if (!ev) return Result<void>::fail("[QuartzBackend] CGEventCreateScrollWheelEvent failed");
    CGEventPost(kCGSessionEventTap, ev);
    CFRelease(ev);
    return Result<void>::ok();
}

// ─────────────────────────────────────────────────────────────────────────────
// Keyboard
// ─────────────────────────────────────────────────────────────────────────────

Result<void> QuartzBackend::key_action(const KeyAction& action) {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_accessibility_ok) return Result<void>::fail("[QuartzBackend] No Accessibility permission");

    uint16_t keycode = semantic_to_keycode(action.key);
    if (keycode == 0xFFFF) return Result<void>::fail("[QuartzBackend] Unknown SemanticKey");

    CGEventRef ev = CGEventCreateKeyboardEvent(nullptr, static_cast<CGKeyCode>(keycode), action.down);
    if (!ev) return Result<void>::fail("[QuartzBackend] CGEventCreateKeyboardEvent failed");
    CGEventPost(kCGSessionEventTap, ev);
    CFRelease(ev);

    if (action.down) m_keys_down.insert(keycode);
    else             m_keys_down.erase(keycode);

    return Result<void>::ok();
}

// ─────────────────────────────────────────────────────────────────────────────
// Safety
// ─────────────────────────────────────────────────────────────────────────────

Result<void> QuartzBackend::release_all() noexcept {
    std::lock_guard<std::mutex> lock(m_mutex);

    // Release mouse buttons
    CGEventRef tmp = CGEventCreate(nullptr);
    CGPoint cur_pt = CGEventGetLocation(tmp);
    CFRelease(tmp);

    for (uint8_t btn : m_buttons_down) {
        CGEventType etype = mouse_event_type(btn, false);
        CGMouseButton cg_btn = cg_mouse_button(btn);
        CGEventRef ev = CGEventCreateMouseEvent(nullptr, etype, cur_pt, cg_btn);
        if (ev) { CGEventPost(kCGSessionEventTap, ev); CFRelease(ev); }
    }
    m_buttons_down.clear();

    // Release held keys
    for (uint16_t kc : m_keys_down) {
        CGEventRef ev = CGEventCreateKeyboardEvent(nullptr, static_cast<CGKeyCode>(kc), false);
        if (ev) { CGEventPost(kCGSessionEventTap, ev); CFRelease(ev); }
    }
    m_keys_down.clear();

    return Result<void>::ok();
}

Result<void> QuartzBackend::shutdown() noexcept {
    return release_all();
}

// ─────────────────────────────────────────────────────────────────────────────
// Cursor query
// ─────────────────────────────────────────────────────────────────────────────

Result<PointerTarget> QuartzBackend::get_cursor_position() {
    CGEventRef ev = CGEventCreate(nullptr);
    if (!ev) return Result<PointerTarget>::fail("[QuartzBackend] CGEventCreate failed");
    CGPoint pt = CGEventGetLocation(ev);
    CFRelease(ev);

    auto disp_res = displays();
    if (disp_res.is_error()) return Result<PointerTarget>::fail(disp_res.error().message);

    for (const auto& d : disp_res.value()) {
        if (pt.x >= d.origin_x && pt.x < d.origin_x + d.width &&
            pt.y >= d.origin_y && pt.y < d.origin_y + d.height) {
            double nx = (pt.x - d.origin_x) / std::max(1.0, d.width);
            double ny = (pt.y - d.origin_y) / std::max(1.0, d.height);
            return Result<PointerTarget>::ok({d.id,
                std::clamp(nx, 0.0, 1.0),
                std::clamp(ny, 0.0, 1.0)});
        }
    }
    // Fallback to primary
    const auto& primary = disp_res.value().front();
    return Result<PointerTarget>::ok({"primary",
        std::clamp((pt.x - primary.origin_x) / std::max(1.0, primary.width), 0.0, 1.0),
        std::clamp((pt.y - primary.origin_y) / std::max(1.0, primary.height), 0.0, 1.0)});
}

} // namespace macos
} // namespace platform
} // namespace gestureflow

#endif // __APPLE__
