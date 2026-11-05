/**
 * @file platform/linux/X11Backend.cpp
 * @brief Linux X11/XTest implementation of IInputBackend.
 *
 * Uses XTest for synthetic input and XRandR (when available) for multi-display
 * geometry. All X11 headers are confined here.
 */

#if defined(__linux__)

#if defined(GESTUREFLOW_HAS_X11)

#include "platform/linux/X11Backend.hpp"
#include "platform/detail/ReleaseTracking.hpp"

#include <X11/Xlib.h>
#include <X11/extensions/XTest.h>
#include <X11/keysym.h>
#include <X11/XF86keysym.h>
#include <X11/XKBlib.h>
#if defined(GESTUREFLOW_HAS_XRANDR)
    #include <X11/extensions/Xrandr.h>
#endif

// Xlib defines `None` as a macro, which collides with the scoped enum
// EmergencyHotkeyAction::None used by the platform abstraction.
#ifdef None
    #undef None
#endif

#include <algorithm>
#include <cmath>
#include <iostream>
#include <string>
#include <unordered_set>
#include <vector>

namespace gestureflow {
namespace platform {
namespace linux_x11 {

uint32_t X11Backend::semantic_to_keycode(SemanticKey key) const {
    KeySym ksym = NoSymbol;
    switch (key) {
        case SemanticKey::Left:           ksym = XK_Left;                 break;
        case SemanticKey::Right:          ksym = XK_Right;                break;
        case SemanticKey::Up:             ksym = XK_Up;                   break;
        case SemanticKey::Down:           ksym = XK_Down;                 break;
        case SemanticKey::Tab:            ksym = XK_Tab;                  break;
        case SemanticKey::Enter:          ksym = XK_Return;               break;
        case SemanticKey::Escape:         ksym = XK_Escape;               break;
        case SemanticKey::Space:          ksym = XK_space;                break;
        case SemanticKey::Delete:         ksym = XK_Delete;               break;
        case SemanticKey::Backspace:      ksym = XK_BackSpace;            break;
        case SemanticKey::LeftControl:    ksym = XK_Control_L;            break;
        case SemanticKey::RightControl:   ksym = XK_Control_R;            break;
        case SemanticKey::LeftShift:      ksym = XK_Shift_L;              break;
        case SemanticKey::RightShift:     ksym = XK_Shift_R;              break;
        case SemanticKey::LeftAlt:        ksym = XK_Alt_L;                break;
        case SemanticKey::RightAlt:       ksym = XK_Alt_R;                break;
        case SemanticKey::LeftMeta:       ksym = XK_Super_L;              break;
        case SemanticKey::RightMeta:      ksym = XK_Super_R;              break;
        case SemanticKey::F1:             ksym = XK_F1;                   break;
        case SemanticKey::F2:             ksym = XK_F2;                   break;
        case SemanticKey::F3:             ksym = XK_F3;                   break;
        case SemanticKey::F4:             ksym = XK_F4;                   break;
        case SemanticKey::F5:             ksym = XK_F5;                   break;
        case SemanticKey::F6:             ksym = XK_F6;                   break;
        case SemanticKey::F7:             ksym = XK_F7;                   break;
        case SemanticKey::F8:             ksym = XK_F8;                   break;
        case SemanticKey::F9:             ksym = XK_F9;                   break;
        case SemanticKey::F10:            ksym = XK_F10;                  break;
        case SemanticKey::F11:            ksym = XK_F11;                  break;
        case SemanticKey::F12:            ksym = XK_F12;                  break;
        case SemanticKey::VolumeUp:       ksym = XF86XK_AudioRaiseVolume; break;
        case SemanticKey::VolumeDown:     ksym = XF86XK_AudioLowerVolume; break;
        case SemanticKey::VolumeMute:     ksym = XF86XK_AudioMute;        break;
        case SemanticKey::MediaPlayPause: ksym = XF86XK_AudioPlay;        break;
        case SemanticKey::MediaNext:      ksym = XF86XK_AudioNext;        break;
        case SemanticKey::MediaPrev:      ksym = XF86XK_AudioPrev;        break;
        default: return 0;
    }
    if (!m_display || ksym == NoSymbol) return 0;
    KeyCode kc = XKeysymToKeycode(m_display, ksym);
    return static_cast<uint32_t>(kc);
}

X11Backend::X11Backend() {
    m_display = XOpenDisplay(nullptr);
    if (!m_display) {
        std::cerr << "[X11Backend] XOpenDisplay failed. Is DISPLAY set?\n";
        return;
    }

    int event_base, error_base, major, minor;
    if (!XTestQueryExtension(m_display, &event_base, &error_base, &major, &minor)) {
        std::cerr << "[X11Backend] XTest extension not available on this X server.\n";
        XCloseDisplay(m_display);
        m_display = nullptr;
        return;
    }

    XTestGrabControl(m_display, True);
    m_xtest_ok = true;
    std::cout << "[X11Backend] X11/XTest backend ready.\n";
}

X11Backend::~X11Backend() {
    const auto result = shutdown();
    if (result.is_error()) {
        // A failed release must not be followed by XCloseDisplay(): doing so
        // would destroy the only live transport on which a caller could retry.
        // At process teardown the connection will be reclaimed by the OS.
        std::cerr << "[X11Backend] Destructor could not confirm release_all(); "
                     "leaving the X connection open rather than discarding held-input state: "
                  << result.error().message << "\n";
    }
}

BackendCapabilities X11Backend::capabilities() const {
    if (!is_available()) return {};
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

Result<std::vector<DisplayInfo>> X11Backend::displays() {
    if (!m_display) {
        return Result<std::vector<DisplayInfo>>::fail(
            "[X11Backend] No display connection", ResultStatus::BACKEND_FAILURE
        );
    }

    std::lock_guard<std::mutex> lock(m_mutex);
    int screen = DefaultScreen(m_display);

#if defined(GESTUREFLOW_HAS_XRANDR)
    Window root = RootWindow(m_display, screen);
    XRRScreenResources* res = XRRGetScreenResourcesCurrent(m_display, root);
    if (res != nullptr) {
        RROutput primary_output = XRRGetOutputPrimary(m_display, root);
        std::vector<DisplayInfo> monitors;
        for (int i = 0; i < res->noutput; ++i) {
            XRROutputInfo* out_info = XRRGetOutputInfo(m_display, res, res->outputs[i]);
            if (!out_info) continue;
            if (out_info->connection == RR_Connected && out_info->crtc != 0) {
                XRRCrtcInfo* crtc = XRRGetCrtcInfo(m_display, res, out_info->crtc);
                if (crtc && crtc->width > 0 && crtc->height > 0) {
                    const bool is_primary = (res->outputs[i] == primary_output) ||
                                            (primary_output == 0 && monitors.empty());
                    DisplayInfo d;
                    d.id           = is_primary ? "primary" : std::string(out_info->name ? out_info->name : ("display_" + std::to_string(i)));
                    d.origin_x     = static_cast<double>(crtc->x);
                    d.origin_y     = static_cast<double>(crtc->y);
                    d.width        = static_cast<double>(crtc->width);
                    d.height       = static_cast<double>(crtc->height);
                    d.scale_factor = 1.0;
                    d.primary      = is_primary;
                    monitors.push_back(std::move(d));
                }
                if (crtc) XRRFreeCrtcInfo(crtc);
            }
            XRRFreeOutputInfo(out_info);
        }
        XRRFreeScreenResources(res);
        if (!monitors.empty()) {
            bool has_primary = false;
            for (const auto& m : monitors) {
                if (m.primary) { has_primary = true; break; }
            }
            if (!has_primary) {
                monitors.front().primary = true;
                monitors.front().id      = "primary";
            }
            std::sort(monitors.begin(), monitors.end(), [](const DisplayInfo& a, const DisplayInfo& b) {
                if (a.primary != b.primary) return a.primary > b.primary;
                return a.id < b.id;
            });
            return Result<std::vector<DisplayInfo>>::ok(std::move(monitors));
        }
    }
#endif

    int w = DisplayWidth(m_display, screen);
    int h = DisplayHeight(m_display, screen);

    DisplayInfo info;
    info.id           = "primary";
    info.origin_x     = 0.0;
    info.origin_y     = 0.0;
    info.width        = static_cast<double>(std::max(1, w));
    info.height       = static_cast<double>(std::max(1, h));
    info.scale_factor = 1.0;
    info.primary      = true;

    return Result<std::vector<DisplayInfo>>::ok({info});
}

Result<void> X11Backend::move_to(const PointerTarget& target) {
    if (!is_available()) {
        return Result<void>::fail("[X11Backend] Backend not available", ResultStatus::BACKEND_FAILURE);
    }
    if (!std::isfinite(target.normalized_x) || !std::isfinite(target.normalized_y) ||
        target.normalized_x < 0.0 || target.normalized_x > 1.0 ||
        target.normalized_y < 0.0 || target.normalized_y > 1.0) {
        return Result<void>::fail("[X11Backend] Coordinates out of [0,1] bounds", ResultStatus::INVALID_REQUEST);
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
        return Result<void>::fail("[X11Backend] Unknown display_id: " + req_id, ResultStatus::INVALID_REQUEST);
    }

    std::lock_guard<std::mutex> lock(m_mutex);
    int px = static_cast<int>(std::llround(
        matched->origin_x + std::clamp(target.normalized_x, 0.0, 1.0) * std::max(0.0, matched->width - 1.0)
    ));
    int py = static_cast<int>(std::llround(
        matched->origin_y + std::clamp(target.normalized_y, 0.0, 1.0) * std::max(0.0, matched->height - 1.0)
    ));

    if (!XTestFakeMotionEvent(m_display, -1, px, py, CurrentTime)) {
        return Result<void>::fail("[X11Backend] XTestFakeMotionEvent failed", ResultStatus::BACKEND_FAILURE);
    }
    XFlush(m_display);
    return Result<void>::ok();
}

Result<void> X11Backend::move_by(double dx, double dy) {
    if (!is_available()) return Result<void>::fail("[X11Backend] Backend not available", ResultStatus::BACKEND_FAILURE);
    std::lock_guard<std::mutex> lock(m_mutex);

    if (!XTestFakeRelativeMotionEvent(m_display,
            static_cast<int>(dx), static_cast<int>(dy), CurrentTime)) {
        return Result<void>::fail("[X11Backend] XTestFakeRelativeMotionEvent failed", ResultStatus::BACKEND_FAILURE);
    }
    XFlush(m_display);
    return Result<void>::ok();
}

Result<void> X11Backend::set_button(MouseButton button, bool down) {
    if (!is_available()) return Result<void>::fail("[X11Backend] Backend not available", ResultStatus::BACKEND_FAILURE);
    std::lock_guard<std::mutex> lock(m_mutex);

    uint8_t btn = static_cast<uint8_t>(button);
    unsigned int x11_btn = 0;
    switch (button) {
        case MouseButton::Left:   x11_btn = 1; break;
        case MouseButton::Middle: x11_btn = 2; break;
        case MouseButton::Right:  x11_btn = 3; break;
        default: return Result<void>::fail("[X11Backend] Unknown button", ResultStatus::INVALID_REQUEST);
    }

    bool already = down ? (m_buttons_down.count(btn) > 0) : (m_buttons_down.count(btn) == 0);
    if (already) return Result<void>::ok();

    if (!XTestFakeButtonEvent(m_display, x11_btn, down ? True : False, CurrentTime)) {
        return Result<void>::fail("[X11Backend] XTestFakeButtonEvent failed", ResultStatus::BACKEND_FAILURE);
    }
    XFlush(m_display);

    if (down) m_buttons_down.insert(btn);
    else      m_buttons_down.erase(btn);
    m_last_injected_button_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
    ).count();
    return Result<void>::ok();
}

Result<void> X11Backend::scroll(double horizontal, double vertical) {
    if (!is_available()) return Result<void>::fail("[X11Backend] Backend not available", ResultStatus::BACKEND_FAILURE);
    if (!std::isfinite(horizontal) || !std::isfinite(vertical)) {
        return Result<void>::fail("[X11Backend] Scroll deltas must be finite", ResultStatus::INVALID_REQUEST);
    }
    std::lock_guard<std::mutex> lock(m_mutex);

    auto send_scroll = [&](unsigned int btn, double amount) -> bool {
        const int ticks = std::max(1, static_cast<int>(std::ceil(std::abs(amount))));
        for (int i = 0; i < ticks && i < 10; ++i) {
            const bool released = detail::press_release_tracked(
                m_wheel_buttons_down,
                btn,
                [&](unsigned int value) {
                    return XTestFakeButtonEvent(m_display, value, True, CurrentTime) != 0;
                },
                [&](unsigned int value) {
                    return XTestFakeButtonEvent(m_display, value, False, CurrentTime) != 0;
                }
            );
            if (!released) return false;
        }
        return true;
    };

    bool ok = true;
    if (vertical > 0.0)   ok = send_scroll(4, vertical)    && ok;
    if (vertical < 0.0)   ok = send_scroll(5, -vertical)   && ok;
    if (horizontal > 0.0) ok = send_scroll(7, horizontal)  && ok;
    if (horizontal < 0.0) ok = send_scroll(6, -horizontal) && ok;

    XFlush(m_display);
    m_last_injected_scroll_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
    ).count();
    return ok
        ? Result<void>::ok()
        : Result<void>::fail(
            "[X11Backend] XTestFakeButtonEvent scroll failed; an unreleased wheel button remains tracked for retry",
            ResultStatus::BACKEND_FAILURE
        );
}

Result<void> X11Backend::key_action(const KeyAction& action) {
    if (!is_available()) return Result<void>::fail("[X11Backend] Backend not available", ResultStatus::BACKEND_FAILURE);
    std::lock_guard<std::mutex> lock(m_mutex);
    m_last_injected_key_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
    ).count();

    KeyAction resolved = action;
    if (action.key == SemanticKey::VirtualDesktopNext) {
        resolved.key = SemanticKey::Right;
        resolved.modifiers = {SemanticKey::LeftControl, SemanticKey::LeftAlt};
        resolved.atomic_chord = true;
    } else if (action.key == SemanticKey::VirtualDesktopPrev) {
        resolved.key = SemanticKey::Left;
        resolved.modifiers = {SemanticKey::LeftControl, SemanticKey::LeftAlt};
        resolved.atomic_chord = true;
    } else if (action.key == SemanticKey::WindowSwitcher) {
        resolved.key = SemanticKey::Tab;
        resolved.modifiers = {SemanticKey::LeftAlt};
        resolved.atomic_chord = true;
    } else if (action.key == SemanticKey::WindowClose) {
        resolved.key = SemanticKey::F4;
        resolved.modifiers = {SemanticKey::LeftAlt};
        resolved.atomic_chord = true;
    }

    uint32_t main_kc = semantic_to_keycode(resolved.key);
    if (main_kc == 0) {
        return Result<void>::fail("[X11Backend] Unknown SemanticKey", ResultStatus::INVALID_REQUEST);
    }

    std::vector<uint32_t> mod_kcs;
    std::unordered_set<uint32_t> seen_mods;
    for (SemanticKey mod : resolved.modifiers) {
        if (!is_modifier_key(mod)) {
            return Result<void>::fail("[X11Backend] Non-modifier in modifiers", ResultStatus::INVALID_REQUEST);
        }
        uint32_t mkc = semantic_to_keycode(mod);
        if (mkc == 0) {
            return Result<void>::fail("[X11Backend] Unknown modifier key", ResultStatus::INVALID_REQUEST);
        }
        if (!seen_mods.insert(mkc).second) {
            return Result<void>::fail("[X11Backend] Duplicate modifier key", ResultStatus::INVALID_REQUEST);
        }
        mod_kcs.push_back(mkc);
    }

    // §4 rollback helper: only erases from m_keys_down if the XTest release succeeds.
    auto rollback_mods = [&](const std::vector<uint32_t>& pressed_mods) {
        for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
            if (XTestFakeKeyEvent(m_display, *it, False, CurrentTime) != 0) {
                m_keys_down.erase(*it);
            }
        }
        XFlush(m_display);
    };

    if (resolved.atomic_chord) {
        std::vector<uint32_t> pressed_mods;
        for (uint32_t mkc : mod_kcs) {
            if (!XTestFakeKeyEvent(m_display, mkc, True, CurrentTime)) {
                rollback_mods(pressed_mods);
                return Result<void>::fail("[X11Backend] Failed pressing modifier key", ResultStatus::BACKEND_FAILURE);
            }
            m_keys_down.insert(mkc);
            pressed_mods.push_back(mkc);
        }

        if (!XTestFakeKeyEvent(m_display, main_kc, True, CurrentTime)) {
            rollback_mods(pressed_mods);
            return Result<void>::fail("[X11Backend] Failed pressing main key", ResultStatus::BACKEND_FAILURE);
        }
        m_keys_down.insert(main_kc);

        // §4: only erase main_kc if release succeeds
        bool main_release_ok = XTestFakeKeyEvent(m_display, main_kc, False, CurrentTime) != 0;
        if (main_release_ok) {
            m_keys_down.erase(main_kc);
        }

        // §4: release modifiers, only erase those that succeed
        bool mod_release_ok = true;
        for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
            if (XTestFakeKeyEvent(m_display, *it, False, CurrentTime) != 0) {
                m_keys_down.erase(*it);
            } else {
                mod_release_ok = false;
            }
        }
        XFlush(m_display);
        if (!main_release_ok) {
            return Result<void>::fail("[X11Backend] Failed releasing main key", ResultStatus::BACKEND_FAILURE);
        }
        if (!mod_release_ok) {
            return Result<void>::fail("[X11Backend] Failed releasing modifier key", ResultStatus::BACKEND_FAILURE);
        }
        return Result<void>::ok();
    }

    if (resolved.down) {
        std::vector<uint32_t> pressed_mods;
        for (uint32_t mkc : mod_kcs) {
            if (!XTestFakeKeyEvent(m_display, mkc, True, CurrentTime)) {
                rollback_mods(pressed_mods);
                return Result<void>::fail("[X11Backend] Failed pressing modifier key", ResultStatus::BACKEND_FAILURE);
            }
            m_keys_down.insert(mkc);
            pressed_mods.push_back(mkc);
        }
        if (!XTestFakeKeyEvent(m_display, main_kc, True, CurrentTime)) {
            rollback_mods(pressed_mods);
            return Result<void>::fail("[X11Backend] Failed pressing main key", ResultStatus::BACKEND_FAILURE);
        }
        m_keys_down.insert(main_kc);
        XFlush(m_display);
        return Result<void>::ok();
    } else {
        // §4: only erase on successful release
        bool main_ok = XTestFakeKeyEvent(m_display, main_kc, False, CurrentTime) != 0;
        if (main_ok) {
            m_keys_down.erase(main_kc);
        }
        bool mods_ok = true;
        for (auto it = mod_kcs.rbegin(); it != mod_kcs.rend(); ++it) {
            if (XTestFakeKeyEvent(m_display, *it, False, CurrentTime) != 0) {
                m_keys_down.erase(*it);
            } else {
                mods_ok = false;
            }
        }
        XFlush(m_display);
        if (!main_ok || !mods_ok) {
            return Result<void>::fail("[X11Backend] Failed releasing key or modifier", ResultStatus::BACKEND_FAILURE);
        }
        return Result<void>::ok();
    }
}

Result<void> X11Backend::release_all() noexcept {
    if (!m_display) return Result<void>::ok();
    std::lock_guard<std::mutex> lock(m_mutex);

    const bool buttons_ok = detail::release_tracked(m_buttons_down, [&](uint8_t btn) {
        const unsigned int x11_btn = (btn == 0) ? 1u : (btn == 2) ? 2u : 3u;
        return XTestFakeButtonEvent(m_display, x11_btn, False, CurrentTime) != 0;
    });
    const bool wheel_ok = detail::release_tracked(m_wheel_buttons_down, [&](unsigned int btn) {
        return XTestFakeButtonEvent(m_display, btn, False, CurrentTime) != 0;
    });
    const bool keys_ok = detail::release_tracked(m_keys_down, [&](uint32_t kc) {
        return XTestFakeKeyEvent(m_display, kc, False, CurrentTime) != 0;
    });

    XFlush(m_display);
    return (buttons_ok && wheel_ok && keys_ok)
        ? Result<void>::ok()
        : Result<void>::fail(
            "[X11Backend] release_all: one or more releases failed; outstanding inputs remain tracked for retry",
            ResultStatus::BACKEND_FAILURE
        );
}

Result<void> X11Backend::shutdown() noexcept {
    auto released = release_all();
    if (released.is_error()) {
        // Keep the X connection and retained input-state sets alive so the
        // caller can retry shutdown/release_all. Never close a transport while
        // it still owns inputs that the backend could not confirm released.
        return released;
    }

    std::lock_guard<std::mutex> lock(m_mutex);
    if (m_display) {
        XTestGrabControl(m_display, False);
        XCloseDisplay(m_display);
        m_display  = nullptr;
        m_xtest_ok = false;
        m_buttons_down.clear();
        m_wheel_buttons_down.clear();
        m_keys_down.clear();
    }
    return Result<void>::ok();
}

Result<PointerTarget> X11Backend::get_cursor_position() {
    if (!is_available()) return Result<PointerTarget>::fail("[X11Backend] Backend not available", ResultStatus::BACKEND_FAILURE);

    auto disp_res = displays();
    if (disp_res.is_error()) return Result<PointerTarget>::fail(disp_res.error().message, disp_res.status());

    std::lock_guard<std::mutex> lock(m_mutex);
    Window root, child;
    int root_x, root_y, win_x, win_y;
    unsigned int mask;
    int screen = DefaultScreen(m_display);
    Window root_win = RootWindow(m_display, screen);
    if (!XQueryPointer(m_display, root_win, &root, &child, &root_x, &root_y, &win_x, &win_y, &mask)) {
        return Result<PointerTarget>::fail("[X11Backend] XQueryPointer failed", ResultStatus::BACKEND_FAILURE);
    }

    const double px = static_cast<double>(root_x);
    const double py = static_cast<double>(root_y);

    for (const auto& d : disp_res.value()) {
        if (px >= d.origin_x && px < d.origin_x + d.width &&
            py >= d.origin_y && py < d.origin_y + d.height) {
            return Result<PointerTarget>::ok({
                d.id,
                std::clamp((px - d.origin_x) / std::max(1.0, d.width - 1.0), 0.0, 1.0),
                std::clamp((py - d.origin_y) / std::max(1.0, d.height - 1.0), 0.0, 1.0)
            });
        }
    }

    const auto& primary = disp_res.value().front();
    return Result<PointerTarget>::ok({
        primary.id,
        std::clamp((px - primary.origin_x) / std::max(1.0, primary.width - 1.0), 0.0, 1.0),
        std::clamp((py - primary.origin_y) / std::max(1.0, primary.height - 1.0), 0.0, 1.0)
    });
}

Result<CursorTelemetry> X11Backend::query_cursor_telemetry() {
    auto base = IInputBackend::query_cursor_telemetry();
    if (base.is_error()) return base;

    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_display) return base;

    const int64_t now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()
    ).count();

    Window root, child;
    int root_x, root_y, win_x, win_y;
    unsigned int mask = 0;
    int screen = DefaultScreen(m_display);
    Window root_win = RootWindow(m_display, screen);
    if (XQueryPointer(m_display, root_win, &root, &child, &root_x, &root_y, &win_x, &win_y, &mask)) {
        const bool btn_grace = (now_ms - m_last_injected_button_ms) < 60;
        if (!btn_grace) {
            const bool phys_left   = ((mask & Button1Mask) != 0) && (m_buttons_down.count(0) == 0);
            const bool phys_middle = ((mask & Button2Mask) != 0) && (m_buttons_down.count(2) == 0);
            const bool phys_right  = ((mask & Button3Mask) != 0) && (m_buttons_down.count(1) == 0);
            base.value().physical_button_down = (phys_left || phys_middle || phys_right);
        }
        const bool scroll_grace = (now_ms - m_last_injected_scroll_ms) < 80;
        if (!scroll_grace && ((mask & (Button4Mask | Button5Mask)) != 0)) {
            base.value().physical_scroll = true;
        }
    }

    const bool key_grace = (now_ms - m_last_injected_key_ms) < 80;
    if (!key_grace) {
        char keymap[32]{};
        XQueryKeymap(m_display, keymap);
        for (uint32_t kc = 8; kc < 256; ++kc) {
            if ((keymap[kc >> 3] & (1 << (kc & 7))) != 0) {
                if (m_keys_down.count(kc) == 0) {
                    base.value().physical_key_down = true;
                    break;
                }
            }
        }
    }
    return base;
}

EmergencyHotkeyAction X11Backend::poll_emergency_hotkey() noexcept {
    std::lock_guard<std::mutex> lock(m_mutex);
    if (!m_display || !m_xtest_ok) return EmergencyHotkeyAction::None;

    char keymap[32]{};
    XQueryKeymap(m_display, keymap);
    auto is_kc_pressed = [&](KeySym ks) -> bool {
        KeyCode kc = XKeysymToKeycode(m_display, ks);
        if (kc == 0) return false;
        if (m_keys_down.count(static_cast<uint32_t>(kc)) > 0) return false;
        return (keymap[kc >> 3] & (1 << (kc & 7))) != 0;
    };

    const bool ctrl_down  = is_kc_pressed(XK_Control_L) || is_kc_pressed(XK_Control_R);
    const bool shift_down = is_kc_pressed(XK_Shift_L)   || is_kc_pressed(XK_Shift_R);
    if (!ctrl_down || !shift_down) {
        m_pause_hotkey_down = false;
        return EmergencyHotkeyAction::None;
    }

    if (is_kc_pressed(XK_q) || is_kc_pressed(XK_Q)) {
        return EmergencyHotkeyAction::EmergencyStop;
    }
    if (is_kc_pressed(XK_g) || is_kc_pressed(XK_G)) {
        if (!m_pause_hotkey_down) {
            m_pause_hotkey_down = true;
            return EmergencyHotkeyAction::TogglePause;
        }
    } else {
        m_pause_hotkey_down = false;
    }
    return EmergencyHotkeyAction::None;
}

} // namespace linux_x11
} // namespace platform
} // namespace gestureflow

#else // GESTUREFLOW_HAS_X11 not defined

#include "platform/linux/X11Backend.hpp"
#include <iostream>

namespace gestureflow { namespace platform { namespace linux_x11 {
X11Backend::X11Backend() { std::cerr << "[X11Backend] Built without X11 support.\n"; }
X11Backend::~X11Backend() {}
BackendCapabilities X11Backend::capabilities() const { return {}; }
Result<std::vector<DisplayInfo>> X11Backend::displays() { return Result<std::vector<DisplayInfo>>::fail("No X11 support", ResultStatus::UNSUPPORTED_CAPABILITY); }
Result<void> X11Backend::move_to(const PointerTarget&)     { return Result<void>::fail("No X11 support", ResultStatus::UNSUPPORTED_CAPABILITY); }
Result<void> X11Backend::move_by(double, double)           { return Result<void>::fail("No X11 support", ResultStatus::UNSUPPORTED_CAPABILITY); }
Result<void> X11Backend::set_button(MouseButton, bool)     { return Result<void>::fail("No X11 support", ResultStatus::UNSUPPORTED_CAPABILITY); }
Result<void> X11Backend::scroll(double, double)            { return Result<void>::fail("No X11 support", ResultStatus::UNSUPPORTED_CAPABILITY); }
Result<void> X11Backend::key_action(const KeyAction&)      { return Result<void>::fail("No X11 support", ResultStatus::UNSUPPORTED_CAPABILITY); }
Result<void> X11Backend::release_all() noexcept            { return Result<void>::ok(); }
Result<void> X11Backend::shutdown()    noexcept            { return Result<void>::ok(); }
Result<PointerTarget> X11Backend::get_cursor_position()    { return Result<PointerTarget>::fail("No X11 support", ResultStatus::UNSUPPORTED_CAPABILITY); }
Result<CursorTelemetry> X11Backend::query_cursor_telemetry() { return Result<CursorTelemetry>::fail("No X11 support", ResultStatus::UNSUPPORTED_CAPABILITY); }
EmergencyHotkeyAction X11Backend::poll_emergency_hotkey() noexcept { return EmergencyHotkeyAction::None; }
uint32_t X11Backend::semantic_to_keycode(SemanticKey) const { return 0; }
} } }

#endif // GESTUREFLOW_HAS_X11

#endif // __linux__
