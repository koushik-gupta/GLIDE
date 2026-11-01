/**
 * @file platform/Types.hpp
 * @brief Platform-neutral types used by IInputBackend and the input router.
 *
 * This header must include NO OS-specific headers.
 * Platform backends include this header; they do not leak their OS types
 * into it.
 */

#pragma once

#include <cstdint>
#include <string>
#include <variant>
#include <vector>

namespace gestureflow {
namespace platform {

// ─────────────────────────────────────────────────────────────────────────────
// Result<T>
// A minimal typed success/failure value. On failure, error contains a message.
// ─────────────────────────────────────────────────────────────────────────────

struct Error {
    std::string message;
    explicit Error(std::string msg) : message(std::move(msg)) {}
};

template <typename T>
class Result {
public:
    static Result ok(T value) {
        Result r;
        r.m_value = std::move(value);
        return r;
    }
    static Result fail(std::string msg) {
        Result r;
        r.m_error = Error(std::move(msg));
        return r;
    }
    bool is_ok()    const noexcept { return m_error.message.empty(); }
    bool is_error() const noexcept { return !is_ok(); }
    const T&       value() const { return m_value; }
          T&       value()       { return m_value; }
    const Error&   error() const { return m_error; }

private:
    T     m_value{};
    Error m_error{""};
};

// Specialisation for void (just success/failure)
template <>
class Result<void> {
public:
    static Result ok()               { return Result{true,  ""}; }
    static Result fail(std::string m){ return Result{false, std::move(m)}; }
    bool is_ok()    const noexcept { return m_ok; }
    bool is_error() const noexcept { return !m_ok; }
    const Error error() const { return Error{m_message}; }
private:
    Result(bool ok, std::string msg) : m_ok(ok), m_message(std::move(msg)) {}
    bool        m_ok;
    std::string m_message;
};

// ─────────────────────────────────────────────────────────────────────────────
// MouseButton
// ─────────────────────────────────────────────────────────────────────────────

enum class MouseButton : uint8_t {
    Left   = 0,
    Right  = 1,
    Middle = 2,
};

// ─────────────────────────────────────────────────────────────────────────────
// BackendCapability
// Each backend reports a set of these at startup.
// ─────────────────────────────────────────────────────────────────────────────

enum class BackendCapability : uint8_t {
    PointerMove,
    LeftButton,
    RightButton,
    MiddleButton,
    VerticalScroll,
    HorizontalScroll,
    KeyboardInput,
    GlobalPhysicalInputMonitor,
    EmergencyHotkey,
    MultiDisplayGeometry,
};

using BackendCapabilities = std::vector<BackendCapability>;

// ─────────────────────────────────────────────────────────────────────────────
// DisplayInfo
// Per-display geometry in normalized units (origin + size in logical pixels
// relative to the virtual desktop; scale_factor converts to physical pixels).
// ─────────────────────────────────────────────────────────────────────────────

struct DisplayInfo {
    std::string id;
    double      origin_x    = 0.0;
    double      origin_y    = 0.0;
    double      width       = 0.0;
    double      height      = 0.0;
    double      scale_factor = 1.0;
    bool        primary     = false;
};

// ─────────────────────────────────────────────────────────────────────────────
// PointerTarget
// A normalized (0.0–1.0) destination within a named display.
// ─────────────────────────────────────────────────────────────────────────────

struct PointerTarget {
    std::string display_id   = "primary";
    double      normalized_x = 0.0;   // [0.0, 1.0] relative to the named display
    double      normalized_y = 0.0;
};

// ─────────────────────────────────────────────────────────────────────────────
// SemanticKey
// Platform-independent semantic key actions (no VK codes in shared code).
// Maps to the OS key code inside the backend.
// ─────────────────────────────────────────────────────────────────────────────

enum class SemanticKey : uint16_t {
    // Navigation
    Left  = 0,
    Right = 1,
    Up    = 2,
    Down  = 3,
    Tab   = 4,
    Enter = 5,
    Escape= 6,
    Space = 7,
    Delete= 8,
    Backspace = 9,

    // Modifier keys
    LeftControl  = 20,
    RightControl = 21,
    LeftShift    = 22,
    RightShift   = 23,
    LeftAlt      = 24,
    RightAlt     = 25,
    LeftMeta     = 26,   // Win / Cmd
    RightMeta    = 27,

    // Function keys
    F1 = 30,
    F2 = 31,
    F3 = 32,
    F4 = 33,
    F5 = 34,
    F6 = 35,
    F7 = 36,
    F8 = 37,
    F9 = 38,
    F10= 39,
    F11= 40,
    F12= 41,

    // Media keys
    VolumeUp      = 50,
    VolumeDown    = 51,
    VolumeMute    = 52,
    MediaPlayPause= 53,
    MediaNext     = 54,
    MediaPrev     = 55,

    // System actions (compose in KeyAction below)
    WindowClose       = 60,
    WindowSwitcher    = 61,  // Alt+Tab
    VirtualDesktopNext= 62,  // Ctrl+Win+Right
    VirtualDesktopPrev= 63,  // Ctrl+Win+Left
    ShowDesktop       = 64,  // Win+D
    Screenshot        = 65,  // Win+Shift+S
    TaskView          = 66,  // Win+Tab
};

struct KeyAction {
    SemanticKey         key;
    std::vector<SemanticKey> modifiers;  // pressed before the key
    bool                down = true;     // true = press, false = release
};

} // namespace platform
} // namespace gestureflow
