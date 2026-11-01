/**
 * @file platform/linux/X11Backend.cpp
 * @brief Linux X11/XTest implementation of IInputBackend.
 *
 * Uses XTest for synthetic input. All X11 headers are confined here.
 * Links: -lX11 -lXtst
 */

#if defined(__linux__)

// Check if we have X11 at compile time
#if defined(GESTUREFLOW_HAS_X11)

#include "platform/linux/X11Backend.hpp"

// X11 system headers — confined to this file
#include <X11/Xlib.h>
#include <X11/extensions/XTest.h>
#include <X11/keysym.h>
#include <X11/XF86keysym.h>  // XF86 multimedia key symbols
#include <X11/XKBlib.h>

#include <algorithm>
#include <cmath>
#include <iostream>
#include <string>

namespace gestureflow {
namespace platform {
namespace linux_x11 {

// ─────────────────────────────────────────────────────────────────────────────
// SemanticKey → X11 KeySym → KeyCode
// ─────────────────────────────────────────────────────────────────────────────

uint32_t X11Backend::semantic_to_keycode(SemanticKey key) const {
    // We map semantic key → X11 KeySym, then look up the KeyCode from the display
    KeySym ksym = NoSymbol;
    switch (key) {
        case SemanticKey::Left:         ksym = XK_Left;         break;
        case SemanticKey::Right:        ksym = XK_Right;        break;
        case SemanticKey::Up:           ksym = XK_Up;           break;
        case SemanticKey::Down:         ksym = XK_Down;         break;
        case SemanticKey::Tab:          ksym = XK_Tab;          break;
        case SemanticKey::Enter:        ksym = XK_Return;       break;
        case SemanticKey::Escape:       ksym = XK_Escape;       break;
        case SemanticKey::Space:        ksym = XK_space;        break;
        case SemanticKey::Delete:       ksym = XK_Delete;       break;
        case SemanticKey::Backspace:    ksym = XK_BackSpace;    break;
        case SemanticKey::LeftControl:  ksym = XK_Control_L;    break;
        case SemanticKey::RightControl: ksym = XK_Control_R;    break;
        case SemanticKey::LeftShift:    ksym = XK_Shift_L;      break;
        case SemanticKey::RightShift:   ksym = XK_Shift_R;      break;
        case SemanticKey::LeftAlt:      ksym = XK_Alt_L;        break;
        case SemanticKey::RightAlt:     ksym = XK_Alt_R;        break;
        case SemanticKey::LeftMeta:     ksym = XK_Super_L;      break;
        case SemanticKey::RightMeta:    ksym = XK_Super_R;      break;
        case SemanticKey::F1:           ksym = XK_F1;           break;
        case SemanticKey::F2:           ksym = XK_F2;           break;
        case SemanticKey::F3:           ksym = XK_F3;           break;
        case SemanticKey::F4:           ksym = XK_F4;           break;
        case SemanticKey::F5:           ksym = XK_F5;           break;
        case SemanticKey::F6:           ksym = XK_F6;           break;
        case SemanticKey::F7:           ksym = XK_F7;           break;
        case SemanticKey::F8:           ksym = XK_F8;           break;
        case SemanticKey::F9:           ksym = XK_F9;           break;
        case SemanticKey::F10:          ksym = XK_F10;          break;
        case SemanticKey::F11:          ksym = XK_F11;          break;
        case SemanticKey::F12:          ksym = XK_F12;          break;
        case SemanticKey::VolumeUp:     ksym = XF86XK_AudioRaiseVolume; break;
        case SemanticKey::VolumeDown:   ksym = XF86XK_AudioLowerVolume; break;
        case SemanticKey::VolumeMute:   ksym = XF86XK_AudioMute;        break;
        case SemanticKey::MediaPlayPause: ksym = XF86XK_AudioPlay;      break;
        case SemanticKey::MediaNext:    ksym = XF86XK_AudioNext;        break;
        case SemanticKey::MediaPrev:    ksym = XF86XK_AudioPrev;        break;
        default: return 0;
    }
    if (!m_display || ksym == NoSymbol) return 0;
    KeyCode kc = XKeysymToKeycode(m_display, ksym);
    return static_cast<uint32_t>(kc);
}

// ─────────────────────────────────────────────────────────────────────────────
// Constructor / Destructor
// ─────────────────────────────────────────────────────────────────────────────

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
    shutdown();
}

// ─────────────────────────────────────────────────────────────────────────────
// Capabilities
// ─────────────────────────────────────────────────────────────────────────────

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
        BackendCapability::MultiDisplayGeometry,
    };
}

// ─────────────────────────────────────────────────────────────────────────────
// Displays
// ─────────────────────────────────────────────────────────────────────────────

Result<std::vector<DisplayInfo>> X11Backend::displays() {
    if (!m_display) return Result<std::vector<DisplayInfo>>::fail("[X11Backend] No display connection");

    std::lock_guard<std::mutex> lock(m_mutex);
    int screen = DefaultScreen(m_display);
    int w = DisplayWidth(m_display, screen);
    int h = DisplayHeight(m_display, screen);

    DisplayInfo info;
    info.id           = "primary";
    info.origin_x     = 0.0;
    info.origin_y     = 0.0;
    info.width        = static_cast<double>(w);
    info.height       = static_cast<double>(h);
    info.scale_factor = 1.0;
    info.primary      = true;

    return Result<std::vector<DisplayInfo>>::ok({info});
}

// ─────────────────────────────────────────────────────────────────────────────
// Pointer movement
// ─────────────────────────────────────────────────────────────────────────────

Result<void> X11Backend::move_to(const PointerTarget& target) {
    if (!is_available()) return Result<void>::fail("[X11Backend] Backend not available");
    std::lock_guard<std::mutex> lock(m_mutex);

    auto disp_res = displays();
    if (disp_res.is_error()) return Result<void>::fail(disp_res.error().message);
    const auto& d = disp_res.value().front();

    int px = static_cast<int>(std::clamp(target.normalized_x, 0.0, 1.0) * (d.width  - 1.0));
    int py = static_cast<int>(std::clamp(target.normalized_y, 0.0, 1.0) * (d.height - 1.0));

    XTestFakeMotionEvent(m_display, -1, px, py, CurrentTime);
    XFlush(m_display);
    return Result<void>::ok();
}

Result<void> X11Backend::move_by(double dx, double dy) {
    if (!is_available()) return Result<void>::fail("[X11Backend] Backend not available");
    std::lock_guard<std::mutex> lock(m_mutex);

    XTestFakeRelativeMotionEvent(m_display,
        static_cast<int>(dx), static_cast<int>(dy), CurrentTime);
    XFlush(m_display);
    return Result<void>::ok();
}

// ─────────────────────────────────────────────────────────────────────────────
// Buttons
// ─────────────────────────────────────────────────────────────────────────────

Result<void> X11Backend::set_button(MouseButton button, bool down) {
    if (!is_available()) return Result<void>::fail("[X11Backend] Backend not available");
    std::lock_guard<std::mutex> lock(m_mutex);

    uint8_t btn = static_cast<uint8_t>(button);
    // X11 button numbers: 1=left, 2=middle, 3=right
    unsigned int x11_btn = 0;
    switch (button) {
        case MouseButton::Left:   x11_btn = 1; break;
        case MouseButton::Middle: x11_btn = 2; break;
        case MouseButton::Right:  x11_btn = 3; break;
        default: return Result<void>::fail("[X11Backend] Unknown button");
    }

    bool already = down ? (m_buttons_down.count(btn) > 0) : (m_buttons_down.count(btn) == 0);
    if (already) return Result<void>::ok();

    XTestFakeButtonEvent(m_display, x11_btn, down ? True : False, CurrentTime);
    XFlush(m_display);

    if (down) m_buttons_down.insert(btn);
    else      m_buttons_down.erase(btn);
    return Result<void>::ok();
}

// ─────────────────────────────────────────────────────────────────────────────
// Scroll
// ─────────────────────────────────────────────────────────────────────────────

Result<void> X11Backend::scroll(double horizontal, double vertical) {
    if (!is_available()) return Result<void>::fail("[X11Backend] Backend not available");
    std::lock_guard<std::mutex> lock(m_mutex);

    // X11 scroll: button 4=up, 5=down, 6=left, 7=right
    auto send_scroll = [&](unsigned int btn, double amount) {
        int ticks = static_cast<int>(std::abs(amount));
        for (int i = 0; i < ticks && i < 10; ++i) {
            XTestFakeButtonEvent(m_display, btn, True,  CurrentTime);
            XTestFakeButtonEvent(m_display, btn, False, CurrentTime);
        }
    };

    if (vertical > 0.0)    send_scroll(4, vertical);
    if (vertical < 0.0)    send_scroll(5, -vertical);
    if (horizontal > 0.0)  send_scroll(7, horizontal);
    if (horizontal < 0.0)  send_scroll(6, -horizontal);

    XFlush(m_display);
    return Result<void>::ok();
}

// ─────────────────────────────────────────────────────────────────────────────
// Keyboard
// ─────────────────────────────────────────────────────────────────────────────

Result<void> X11Backend::key_action(const KeyAction& action) {
    if (!is_available()) return Result<void>::fail("[X11Backend] Backend not available");
    std::lock_guard<std::mutex> lock(m_mutex);

    // Press modifiers
    for (const SemanticKey& mod : action.modifiers) {
        uint32_t kc = semantic_to_keycode(mod);
        if (kc == 0) continue;
        XTestFakeKeyEvent(m_display, kc, True, CurrentTime);
        m_keys_down.insert(kc);
    }

    uint32_t kc = semantic_to_keycode(action.key);
    if (kc == 0) {
        // Release modifiers on error
        for (auto it = action.modifiers.rbegin(); it != action.modifiers.rend(); ++it) {
            uint32_t mc = semantic_to_keycode(*it);
            if (mc) { XTestFakeKeyEvent(m_display, mc, False, CurrentTime); m_keys_down.erase(mc); }
        }
        XFlush(m_display);
        return Result<void>::fail("[X11Backend] Unknown SemanticKey");
    }

    XTestFakeKeyEvent(m_display, kc, action.down ? True : False, CurrentTime);
    if (action.down) m_keys_down.insert(kc);
    else             m_keys_down.erase(kc);

    // Release modifiers in reverse
    for (auto it = action.modifiers.rbegin(); it != action.modifiers.rend(); ++it) {
        uint32_t mc = semantic_to_keycode(*it);
        if (mc) { XTestFakeKeyEvent(m_display, mc, False, CurrentTime); m_keys_down.erase(mc); }
    }

    XFlush(m_display);
    return Result<void>::ok();
}

// ─────────────────────────────────────────────────────────────────────────────
// Safety
// ─────────────────────────────────────────────────────────────────────────────

Result<void> X11Backend::release_all() noexcept {
    if (!m_display) return Result<void>::ok();
    std::lock_guard<std::mutex> lock(m_mutex);

    // X11 button numbers
    for (uint8_t btn : m_buttons_down) {
        unsigned int x11_btn = (btn == 0) ? 1 : (btn == 2) ? 2 : 3;
        XTestFakeButtonEvent(m_display, x11_btn, False, CurrentTime);
    }
    m_buttons_down.clear();

    for (uint32_t kc : m_keys_down) {
        XTestFakeKeyEvent(m_display, kc, False, CurrentTime);
    }
    m_keys_down.clear();

    XFlush(m_display);
    return Result<void>::ok();
}

Result<void> X11Backend::shutdown() noexcept {
    auto r = release_all();
    if (m_display) {
        XTestGrabControl(m_display, False);
        XCloseDisplay(m_display);
        m_display = nullptr;
    }
    return r;
}

// ─────────────────────────────────────────────────────────────────────────────
// Cursor query
// ─────────────────────────────────────────────────────────────────────────────

Result<PointerTarget> X11Backend::get_cursor_position() {
    if (!is_available()) return Result<PointerTarget>::fail("[X11Backend] Backend not available");
    std::lock_guard<std::mutex> lock(m_mutex);

    Window root, child;
    int root_x, root_y, win_x, win_y;
    unsigned int mask;
    int screen = DefaultScreen(m_display);
    Window root_win = RootWindow(m_display, screen);
    if (!XQueryPointer(m_display, root_win, &root, &child, &root_x, &root_y, &win_x, &win_y, &mask)) {
        return Result<PointerTarget>::fail("[X11Backend] XQueryPointer failed");
    }

    double w = DisplayWidth(m_display, screen);
    double h = DisplayHeight(m_display, screen);
    return Result<PointerTarget>::ok({"primary",
        std::clamp(root_x / std::max(1.0, w - 1.0), 0.0, 1.0),
        std::clamp(root_y / std::max(1.0, h - 1.0), 0.0, 1.0)});
}

} // namespace linux_x11
} // namespace platform
} // namespace gestureflow

#else // GESTUREFLOW_HAS_X11 not defined

// Provide a stub when compiled without X11 headers
#include "platform/linux/X11Backend.hpp"
#include <iostream>

namespace gestureflow { namespace platform { namespace linux_x11 {
X11Backend::X11Backend() { std::cerr << "[X11Backend] Built without X11 support.\n"; }
X11Backend::~X11Backend() {}
BackendCapabilities X11Backend::capabilities() const { return {}; }
Result<std::vector<DisplayInfo>> X11Backend::displays() { return Result<std::vector<DisplayInfo>>::fail("No X11 support"); }
Result<void> X11Backend::move_to(const PointerTarget&)     { return Result<void>::fail("No X11 support"); }
Result<void> X11Backend::move_by(double, double)           { return Result<void>::fail("No X11 support"); }
Result<void> X11Backend::set_button(MouseButton, bool)     { return Result<void>::fail("No X11 support"); }
Result<void> X11Backend::scroll(double, double)            { return Result<void>::fail("No X11 support"); }
Result<void> X11Backend::key_action(const KeyAction&)      { return Result<void>::fail("No X11 support"); }
Result<void> X11Backend::release_all() noexcept            { return Result<void>::ok(); }
Result<void> X11Backend::shutdown()    noexcept            { return Result<void>::ok(); }
Result<PointerTarget> X11Backend::get_cursor_position()    { return Result<PointerTarget>::fail("No X11 support"); }
uint32_t X11Backend::semantic_to_keycode(SemanticKey) const { return 0; }
} } }

#endif // GESTUREFLOW_HAS_X11

#endif // __linux__
