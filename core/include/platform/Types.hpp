/**
 * @file platform/Types.hpp
 * @brief Platform-neutral types used by IInputBackend and the input router.
 *
 * This header must include NO OS-specific headers.
 * Platform backends include this header; they do not leak their OS types
 * into it.
 */

#pragma once

#include <algorithm>
#include <cctype>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <variant>
#include <vector>

namespace gestureflow {
namespace platform {

// ─────────────────────────────────────────────────────────────────────────────
// ResultStatus — structured outcome categories across backend, router & IPC
// ─────────────────────────────────────────────────────────────────────────────

enum class ResultStatus : uint8_t {
    SUCCESS = 0,
    INVALID_REQUEST,
    INVALID_SESSION,
    PAUSED,
    UNSUPPORTED_CAPABILITY,
    PERMISSION_DENIED,
    BACKEND_FAILURE,
    RATE_LIMITED,
    EMERGENCY_STOPPED,
    TIMEOUT,
    INTERNAL_ERROR,
};

inline const char* result_status_str(ResultStatus status) noexcept {
    switch (status) {
        case ResultStatus::SUCCESS:                return "SUCCESS";
        case ResultStatus::INVALID_REQUEST:        return "INVALID_REQUEST";
        case ResultStatus::INVALID_SESSION:        return "INVALID_SESSION";
        case ResultStatus::PAUSED:                 return "PAUSED";
        case ResultStatus::UNSUPPORTED_CAPABILITY: return "UNSUPPORTED_CAPABILITY";
        case ResultStatus::PERMISSION_DENIED:      return "PERMISSION_DENIED";
        case ResultStatus::BACKEND_FAILURE:        return "BACKEND_FAILURE";
        case ResultStatus::RATE_LIMITED:           return "RATE_LIMITED";
        case ResultStatus::EMERGENCY_STOPPED:      return "EMERGENCY_STOPPED";
        case ResultStatus::TIMEOUT:                return "TIMEOUT";
        case ResultStatus::INTERNAL_ERROR:         return "INTERNAL_ERROR";
        default:                                   return "INTERNAL_ERROR";
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Result<T>
// A typed success/failure value with structured ResultStatus.
// ─────────────────────────────────────────────────────────────────────────────

struct Error {
    std::string  message;
    ResultStatus status = ResultStatus::BACKEND_FAILURE;

    explicit Error(std::string msg, ResultStatus st = ResultStatus::BACKEND_FAILURE)
        : message(std::move(msg)), status(st) {}
};

template <typename T>
class Result {
public:
    static Result ok(T value) {
        Result r;
        r.m_ok    = true;
        r.m_value = std::move(value);
        r.m_error = Error("", ResultStatus::SUCCESS);
        return r;
    }
    static Result fail(std::string msg, ResultStatus status = ResultStatus::BACKEND_FAILURE) {
        Result r;
        r.m_ok    = false;
        r.m_error = Error(std::move(msg), status == ResultStatus::SUCCESS ? ResultStatus::BACKEND_FAILURE : status);
        return r;
    }
    bool is_ok()         const noexcept { return m_ok; }
    bool is_error()      const noexcept { return !m_ok; }
    ResultStatus status() const noexcept { return m_ok ? ResultStatus::SUCCESS : m_error.status; }
    const T&     value() const { return m_value; }
          T&     value()       { return m_value; }
    const Error& error() const { return m_error; }

private:
    bool  m_ok = false;
    T     m_value{};
    Error m_error{"", ResultStatus::BACKEND_FAILURE};
};

// Specialisation for void
template <>
class Result<void> {
public:
    static Result ok() {
        return Result{true, "", ResultStatus::SUCCESS};
    }
    static Result fail(std::string m, ResultStatus status = ResultStatus::BACKEND_FAILURE) {
        return Result{
            false,
            std::move(m),
            status == ResultStatus::SUCCESS ? ResultStatus::BACKEND_FAILURE : status
        };
    }
    bool is_ok()          const noexcept { return m_ok; }
    bool is_error()       const noexcept { return !m_ok; }
    ResultStatus status() const noexcept { return m_ok ? ResultStatus::SUCCESS : m_status; }
    Error error()         const { return Error{m_message, m_status}; }

private:
    Result(bool ok, std::string msg, ResultStatus st)
        : m_ok(ok), m_message(std::move(msg)), m_status(st) {}
    bool         m_ok;
    std::string  m_message;
    ResultStatus m_status;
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
    CursorPositionReadback,
    GlobalPhysicalInputMonitor,
    EmergencyHotkey,
    MultiDisplayGeometry,
};

using BackendCapabilities = std::vector<BackendCapability>;

inline const char* capability_name(BackendCapability cap) noexcept {
    switch (cap) {
        case BackendCapability::PointerMove:                return "pointer_move";
        case BackendCapability::LeftButton:                 return "left_button";
        case BackendCapability::RightButton:                return "right_button";
        case BackendCapability::MiddleButton:               return "middle_button";
        case BackendCapability::VerticalScroll:             return "vertical_scroll";
        case BackendCapability::HorizontalScroll:           return "horizontal_scroll";
        case BackendCapability::KeyboardInput:              return "keyboard_input";
        case BackendCapability::CursorPositionReadback:     return "cursor_position_readback";
        case BackendCapability::GlobalPhysicalInputMonitor: return "global_physical_input_monitor";
        case BackendCapability::EmergencyHotkey:            return "emergency_hotkey";
        case BackendCapability::MultiDisplayGeometry:       return "multi_display_geometry";
        default:                                            return "unknown";
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// DisplayInfo
// Per-display geometry in OS logical/virtual desktop coordinates;
// scale_factor converts logical units to physical pixels where applicable.
// ─────────────────────────────────────────────────────────────────────────────

struct DisplayInfo {
    std::string id;
    double      origin_x     = 0.0;
    double      origin_y     = 0.0;
    double      width        = 0.0;
    double      height       = 0.0;
    double      scale_factor = 1.0;
    bool        primary      = false;
};

// ─────────────────────────────────────────────────────────────────────────────
// PointerTarget & CursorTelemetry
// A normalized (0.0–1.0) destination within a named display.
// ─────────────────────────────────────────────────────────────────────────────

struct PointerTarget {
    std::string display_id   = "primary";
    double      normalized_x = 0.0;   // [0.0, 1.0] relative to the named display
    double      normalized_y = 0.0;
};

struct CursorTelemetry {
    std::string display_id           = "primary";
    double      normalized_x         = 0.0;
    double      normalized_y         = 0.0;
    double      pixel_x              = 0.0;
    double      pixel_y              = 0.0;
    int64_t     timestamp_ms         = 0;
    std::string coordinate_space     = "normalized";
    bool        fresh                = true;
    int64_t     age_ms               = 0;
    bool        physical_button_down = false;
    bool        physical_scroll      = false;
    bool        physical_key_down    = false;
};

enum class EmergencyHotkeyAction : uint8_t {
    None          = 0,
    TogglePause   = 1,  // Ctrl+Shift+G
    EmergencyStop = 2,  // Ctrl+Shift+Q
};

// ─────────────────────────────────────────────────────────────────────────────
// SemanticKey
// Platform-independent semantic key actions (no VK codes in shared code).
// Maps to the OS key code inside the backend.
// ─────────────────────────────────────────────────────────────────────────────

enum class SemanticKey : uint16_t {
    // Navigation & editing
    Left      = 0,
    Right     = 1,
    Up        = 2,
    Down      = 3,
    Tab       = 4,
    Enter     = 5,
    Escape    = 6,
    Space     = 7,
    Delete    = 8,
    Backspace = 9,

    // Modifier keys
    LeftControl  = 20,
    RightControl = 21,
    LeftShift    = 22,
    RightShift   = 23,
    LeftAlt      = 24,
    RightAlt     = 25,
    LeftMeta     = 26,   // Win / Cmd / Super
    RightMeta    = 27,

    // Function keys
    F1  = 30,
    F2  = 31,
    F3  = 32,
    F4  = 33,
    F5  = 34,
    F6  = 35,
    F7  = 36,
    F8  = 37,
    F9  = 38,
    F10 = 39,
    F11 = 40,
    F12 = 41,

    // Media keys
    VolumeUp       = 50,
    VolumeDown     = 51,
    VolumeMute     = 52,
    MediaPlayPause = 53,
    MediaNext      = 54,
    MediaPrev      = 55,

    // System actions
    WindowClose        = 60,
    WindowSwitcher     = 61,  // Alt+Tab
    VirtualDesktopNext = 62,  // Platform desktop switch right
    VirtualDesktopPrev = 63,  // Platform desktop switch left
    ShowDesktop        = 64,
    Screenshot         = 65,
    TaskView           = 66,
};

inline bool is_modifier_key(SemanticKey key) noexcept {
    switch (key) {
        case SemanticKey::LeftControl:
        case SemanticKey::RightControl:
        case SemanticKey::LeftShift:
        case SemanticKey::RightShift:
        case SemanticKey::LeftAlt:
        case SemanticKey::RightAlt:
        case SemanticKey::LeftMeta:
        case SemanticKey::RightMeta:
            return true;
        default:
            return false;
    }
}

inline bool is_valid_semantic_key(SemanticKey key) noexcept {
    switch (key) {
        case SemanticKey::Left:
        case SemanticKey::Right:
        case SemanticKey::Up:
        case SemanticKey::Down:
        case SemanticKey::Tab:
        case SemanticKey::Enter:
        case SemanticKey::Escape:
        case SemanticKey::Space:
        case SemanticKey::Delete:
        case SemanticKey::Backspace:
        case SemanticKey::LeftControl:
        case SemanticKey::RightControl:
        case SemanticKey::LeftShift:
        case SemanticKey::RightShift:
        case SemanticKey::LeftAlt:
        case SemanticKey::RightAlt:
        case SemanticKey::LeftMeta:
        case SemanticKey::RightMeta:
        case SemanticKey::F1:
        case SemanticKey::F2:
        case SemanticKey::F3:
        case SemanticKey::F4:
        case SemanticKey::F5:
        case SemanticKey::F6:
        case SemanticKey::F7:
        case SemanticKey::F8:
        case SemanticKey::F9:
        case SemanticKey::F10:
        case SemanticKey::F11:
        case SemanticKey::F12:
        case SemanticKey::VolumeUp:
        case SemanticKey::VolumeDown:
        case SemanticKey::VolumeMute:
        case SemanticKey::MediaPlayPause:
        case SemanticKey::MediaNext:
        case SemanticKey::MediaPrev:
        case SemanticKey::WindowClose:
        case SemanticKey::WindowSwitcher:
        case SemanticKey::VirtualDesktopNext:
        case SemanticKey::VirtualDesktopPrev:
        case SemanticKey::ShowDesktop:
        case SemanticKey::Screenshot:
        case SemanticKey::TaskView:
            return true;
        default:
            return false;
    }
}

/// Strictly parse a key name string into a SemanticKey.
/// Never defaults unknown keys to Escape or any fallback.
inline std::optional<SemanticKey> parse_semantic_key(std::string_view raw) noexcept {
    std::string lower;
    lower.reserve(raw.size());
    for (unsigned char c : raw) {
        if (c == '_' || c == '-' || c == ' ') continue;
        lower.push_back(static_cast<char>(std::tolower(c)));
    }
    if (lower.empty()) return std::nullopt;

    if (lower == "left" || lower == "arrowleft")             return SemanticKey::Left;
    if (lower == "right" || lower == "arrowright")           return SemanticKey::Right;
    if (lower == "up" || lower == "arrowup")                 return SemanticKey::Up;
    if (lower == "down" || lower == "arrowdown")             return SemanticKey::Down;
    if (lower == "tab")                                      return SemanticKey::Tab;
    if (lower == "enter" || lower == "return")               return SemanticKey::Enter;
    if (lower == "escape" || lower == "esc")                 return SemanticKey::Escape;
    if (lower == "space" || lower == "spacebar")             return SemanticKey::Space;
    if (lower == "delete" || lower == "del")                 return SemanticKey::Delete;
    if (lower == "backspace" || lower == "bksp")             return SemanticKey::Backspace;

    if (lower == "leftcontrol" || lower == "lctrl" || lower == "ctrl" || lower == "control")
        return SemanticKey::LeftControl;
    if (lower == "rightcontrol" || lower == "rctrl")
        return SemanticKey::RightControl;
    if (lower == "leftshift" || lower == "lshift" || lower == "shift")
        return SemanticKey::LeftShift;
    if (lower == "rightshift" || lower == "rshift")
        return SemanticKey::RightShift;
    if (lower == "leftalt" || lower == "lalt" || lower == "alt" || lower == "option" || lower == "leftoption")
        return SemanticKey::LeftAlt;
    if (lower == "rightalt" || lower == "ralt" || lower == "rightoption" || lower == "altgr")
        return SemanticKey::RightAlt;
    if (lower == "leftmeta" || lower == "lmeta" || lower == "meta" || lower == "win"
        || lower == "super" || lower == "cmd" || lower == "command" || lower == "leftcommand")
        return SemanticKey::LeftMeta;
    if (lower == "rightmeta" || lower == "rmeta" || lower == "rightcommand" || lower == "rwin")
        return SemanticKey::RightMeta;

    if (lower == "f1")  return SemanticKey::F1;
    if (lower == "f2")  return SemanticKey::F2;
    if (lower == "f3")  return SemanticKey::F3;
    if (lower == "f4")  return SemanticKey::F4;
    if (lower == "f5")  return SemanticKey::F5;
    if (lower == "f6")  return SemanticKey::F6;
    if (lower == "f7")  return SemanticKey::F7;
    if (lower == "f8")  return SemanticKey::F8;
    if (lower == "f9")  return SemanticKey::F9;
    if (lower == "f10") return SemanticKey::F10;
    if (lower == "f11") return SemanticKey::F11;
    if (lower == "f12") return SemanticKey::F12;

    if (lower == "volumeup")           return SemanticKey::VolumeUp;
    if (lower == "volumedown")         return SemanticKey::VolumeDown;
    if (lower == "volumemute" || lower == "mute") return SemanticKey::VolumeMute;
    if (lower == "mediaplaypause" || lower == "playpause") return SemanticKey::MediaPlayPause;
    if (lower == "medianext" || lower == "nexttrack")      return SemanticKey::MediaNext;
    if (lower == "mediaprev" || lower == "prevtrack")      return SemanticKey::MediaPrev;

    if (lower == "windowclose")        return SemanticKey::WindowClose;
    if (lower == "windowswitcher")     return SemanticKey::WindowSwitcher;
    if (lower == "virtualdesktopnext") return SemanticKey::VirtualDesktopNext;
    if (lower == "virtualdesktopprev") return SemanticKey::VirtualDesktopPrev;
    if (lower == "showdesktop")        return SemanticKey::ShowDesktop;
    if (lower == "screenshot")         return SemanticKey::Screenshot;
    if (lower == "taskview")           return SemanticKey::TaskView;

    return std::nullopt;
}

struct KeyAction {
    SemanticKey              key          = SemanticKey::Escape;
    std::vector<SemanticKey> modifiers;
    bool                     down         = true;
    bool                     atomic_chord = false; // true = atomic press+release chord
};

} // namespace platform
} // namespace gestureflow
