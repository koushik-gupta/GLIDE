/**
 * @file protocol/MessageEnvelope.hpp
 * @brief Versioned IPC message envelope types (architecture §7.2).
 *
 * Every message in the GLIDE IPC protocol has this envelope.
 * No OS-specific headers. No sockets. Just data structures.
 *
 * Protocol version: 1
 * Transport: newline-delimited JSON over a named pipe (Windows)
 *            or Unix-domain socket (macOS/Linux).
 */

#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace gestureflow {
namespace protocol {

/// Supported message types (§7.2 table)
enum class MessageType : uint8_t {
    Unknown         = 0,
    SessionHello    = 1,   // "session.hello"
    SessionReady    = 2,   // "session.ready"
    PointerMove     = 3,   // "pointer.move"
    ButtonSet       = 4,   // "button.set"
    Scroll          = 5,   // "scroll"
    KeyChord        = 6,   // "key.chord"
    InputReleaseAll = 7,   // "input.release_all"
    ControlPause    = 8,   // "control.pause"
    ControlResume   = 9,   // "control.resume"
    Heartbeat       = 10,  // "health.heartbeat"
    HealthStatus    = 11,  // "health.status"
    // Legacy gesture event (backwards compat with old Python IPC client)
    GestureEvent    = 100, // "gesture_event" (v0 flat JSON — to be deprecated)
};

static constexpr int PROTOCOL_VERSION = 1;
static constexpr size_t MAX_MESSAGE_BYTES = 8192;

/// Parse a "type" string from JSON into a MessageType enum.
MessageType parse_message_type(const std::string& s);

/// Serialize a MessageType back to its JSON string.
const char* message_type_str(MessageType t) noexcept;

// ─── Payload structs (populated after parsing the outer envelope) ─────────────

struct PointerMovePayload {
    std::string display_id  = "primary";
    double      x           = 0.0;   // normalized [0,1]
    double      y           = 0.0;
    std::string source;              // "hand", "gaze", etc.
};

struct ButtonSetPayload {
    std::string button;  // "left", "right", "middle"
    bool        down    = false;
};

struct ScrollPayload {
    double horizontal = 0.0;
    double vertical   = 0.0;
};

struct KeyChordPayload {
    std::string key;                   // semantic key name
    std::vector<std::string> modifiers; // modifier semantic names
};

/// The fully-parsed envelope. 'type' tells which payload field is valid.
struct MessageEnvelope {
    int         protocol_version = 0;
    std::string session_id;
    int64_t     sequence         = 0;
    MessageType type             = MessageType::Unknown;

    // At most one payload is populated depending on type:
    PointerMovePayload pointer_move;
    ButtonSetPayload   button_set;
    ScrollPayload      scroll;
    KeyChordPayload    key_chord;

    // Raw JSON (for legacy gesture_event type)
    std::string raw_json;
};

} // namespace protocol
} // namespace gestureflow
