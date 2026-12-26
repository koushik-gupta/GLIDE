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

#include "platform/Types.hpp"
#include <cstdint>
#include <string>
#include <vector>

namespace gestureflow {
namespace protocol {

/// Supported message types (§7.2 table + bidirectional response/telemetry types)
enum class MessageType : uint8_t {
    Unknown         = 0,
    SessionHello    = 1,   // "session.hello"
    SessionReady    = 2,   // "session.ready"
    SessionReject   = 3,   // "session.reject"
    PointerMove     = 4,   // "pointer.move"
    ButtonSet       = 5,   // "button.set"
    Scroll          = 6,   // "scroll"
    KeyChord        = 7,   // "key.chord"
    KeySet          = 8,   // "key.set"
    InputReleaseAll = 9,   // "input.release_all"
    ControlPause    = 10,  // "control.pause"
    ControlResume   = 11,  // "control.resume"
    Heartbeat       = 12,  // "health.heartbeat"
    HealthStatus    = 13,  // "health.status"
    DisplayQuery    = 14,  // "display.query"
    DisplayInfo     = 15,  // "display.info"
    CursorQuery     = 16,  // "cursor.query"
    CursorInfo      = 17,  // "cursor.info"
    SessionShutdown      = 18,  // "session.shutdown"
    Ack                  = 19,  // "ack"
    Error                = 20,  // "error"
    ControlEmergencyStop = 21,  // "control.emergency_stop"
    // Legacy gesture event (backwards compat with old Python IPC client)
    GestureEvent    = 100, // "gesture_event" (v0 flat JSON)
};

static constexpr int    PROTOCOL_VERSION  = 1;
static constexpr size_t MAX_MESSAGE_BYTES = 8192;

/// Parse a "type" string from JSON into a MessageType enum.
MessageType parse_message_type(const std::string& s);

/// Serialize a MessageType back to its JSON string.
const char* message_type_str(MessageType t) noexcept;

// ─── Payload structs (populated after parsing the outer envelope) ─────────────

struct SessionHelloPayload {
    std::string client           = "python-interaction-layer";
    int         protocol_version = PROTOCOL_VERSION;
};

struct PointerMovePayload {
    std::string display_id = "primary";
    double      x          = 0.0;   // normalized [0,1]
    double      y          = 0.0;
    std::string source;             // "hand", "gaze", etc.
};

struct ButtonSetPayload {
    std::string           button;   // "left", "right", "middle"
    platform::MouseButton parsed_button = platform::MouseButton::Left;
    bool                  down          = false;
    std::string           source;
};

struct ScrollPayload {
    std::string source;
    double horizontal = 0.0;
    double vertical   = 0.0;
};

struct KeyChordPayload {
    std::string                        key;                   // semantic key name
    std::vector<std::string>           modifiers;             // modifier semantic names
    platform::SemanticKey              parsed_key = platform::SemanticKey::Escape;
    std::vector<platform::SemanticKey> parsed_modifiers;
    bool                               down       = true;     // used by key.set
    bool                               atomic     = true;     // true for key.chord, false for key.set
};

/// The fully-parsed envelope. 'type' tells which payload field is valid.
struct MessageEnvelope {
    int         protocol_version = 0;
    std::string session_id;
    int64_t     sequence         = 0;
    MessageType type             = MessageType::Unknown;

    // Populated depending on type:
    SessionHelloPayload session_hello;
    PointerMovePayload  pointer_move;
    ButtonSetPayload    button_set;
    ScrollPayload       scroll;
    KeyChordPayload     key_chord;

    std::string emergency_stop_reason;

    // Raw JSON (for legacy gesture_event type or inspection)
    std::string raw_json;
};

} // namespace protocol
} // namespace gestureflow
