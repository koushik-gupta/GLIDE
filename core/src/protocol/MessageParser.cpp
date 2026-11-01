/**
 * @file protocol/MessageParser.cpp
 * @brief Parse and validate versioned IPC messages.
 *
 * Handles both the new versioned envelope format and the legacy
 * flat GestureEvent JSON for backwards compatibility during migration.
 *
 * Uses the existing hand-rolled JSON parser style from GestureEventParser.cpp
 * (no third-party JSON library required).
 */

#include "protocol/MessageParser.hpp"
#include "pipeline/GestureEventParser.hpp"  // for legacy path

#include <algorithm>
#include <cmath>
#include <cctype>
#include <charconv>
#include <stdexcept>
#include <string_view>

namespace gestureflow {
namespace protocol {

// ─────────────────────────────────────────────────────────────────────────────
// Type string tables
// ─────────────────────────────────────────────────────────────────────────────

MessageType parse_message_type(const std::string& s) {
    if (s == "session.hello")    return MessageType::SessionHello;
    if (s == "session.ready")    return MessageType::SessionReady;
    if (s == "pointer.move")     return MessageType::PointerMove;
    if (s == "button.set")       return MessageType::ButtonSet;
    if (s == "scroll")           return MessageType::Scroll;
    if (s == "key.chord")        return MessageType::KeyChord;
    if (s == "input.release_all") return MessageType::InputReleaseAll;
    if (s == "control.pause")    return MessageType::ControlPause;
    if (s == "control.resume")   return MessageType::ControlResume;
    if (s == "health.heartbeat") return MessageType::Heartbeat;
    if (s == "health.status")    return MessageType::HealthStatus;
    // Legacy
    if (s == "gesture_event")    return MessageType::GestureEvent;
    return MessageType::Unknown;
}

const char* message_type_str(MessageType t) noexcept {
    switch (t) {
        case MessageType::SessionHello:    return "session.hello";
        case MessageType::SessionReady:    return "session.ready";
        case MessageType::PointerMove:     return "pointer.move";
        case MessageType::ButtonSet:       return "button.set";
        case MessageType::Scroll:          return "scroll";
        case MessageType::KeyChord:        return "key.chord";
        case MessageType::InputReleaseAll: return "input.release_all";
        case MessageType::ControlPause:    return "control.pause";
        case MessageType::ControlResume:   return "control.resume";
        case MessageType::Heartbeat:       return "health.heartbeat";
        case MessageType::HealthStatus:    return "health.status";
        case MessageType::GestureEvent:    return "gesture_event";
        default:                           return "unknown";
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// Minimal JSON field extraction helpers
// (Uses the same approach as GestureEventParser — no third-party deps)
// ─────────────────────────────────────────────────────────────────────────────

namespace {

// Check if the JSON looks like it has our envelope fields (protocol_version, session_id, sequence, type)
bool is_versioned_envelope(std::string_view json) {
    return json.find("\"protocol_version\"") != std::string_view::npos
        && json.find("\"type\"") != std::string_view::npos;
}

// Extract string value for a key. Returns empty string if not found.
std::string extract_string(std::string_view json, std::string_view key) {
    std::string search = "\"";
    search += key;
    search += "\"";
    auto pos = json.find(search);
    if (pos == std::string_view::npos) return {};
    pos += search.size();
    while (pos < json.size() && (json[pos] == ' ' || json[pos] == ':' || json[pos] == '\t')) ++pos;
    if (pos >= json.size() || json[pos] != '"') return {};
    ++pos;
    std::string result;
    while (pos < json.size() && json[pos] != '"') {
        if (json[pos] == '\\' && pos + 1 < json.size()) {
            ++pos;
            switch (json[pos]) {
                case '"':  result += '"';  break;
                case '\\': result += '\\'; break;
                case 'n':  result += '\n'; break;
                case 'r':  result += '\r'; break;
                case 't':  result += '\t'; break;
                default:   result += json[pos]; break;
            }
        } else {
            result += json[pos];
        }
        ++pos;
    }
    return result;
}

// Extract double value for a key. Returns NaN if not found or invalid.
double extract_double(std::string_view json, std::string_view key) {
    std::string search = "\"";
    search += key;
    search += "\"";
    auto pos = json.find(search);
    if (pos == std::string_view::npos) return std::numeric_limits<double>::quiet_NaN();
    pos += search.size();
    while (pos < json.size() && (json[pos] == ' ' || json[pos] == ':' || json[pos] == '\t')) ++pos;
    if (pos >= json.size()) return std::numeric_limits<double>::quiet_NaN();
    const char* start = json.data() + pos;
    const char* end   = json.data() + json.size();
    double val = std::numeric_limits<double>::quiet_NaN();
    // Simple strtod-style parse
    char* endp = nullptr;
    val = std::strtod(start, &endp);
    if (endp == start) return std::numeric_limits<double>::quiet_NaN();
    return val;
}

// Extract int64 value for a key. Returns INT64_MIN if not found.
int64_t extract_int64(std::string_view json, std::string_view key) {
    double d = extract_double(json, key);
    if (!std::isfinite(d)) return INT64_MIN;
    return static_cast<int64_t>(d);
}

bool extract_bool(std::string_view json, std::string_view key) {
    std::string search = "\"";
    search += key;
    search += "\"";
    auto pos = json.find(search);
    if (pos == std::string_view::npos) return false;
    pos += search.size();
    while (pos < json.size() && (json[pos] == ' ' || json[pos] == ':' || json[pos] == '\t')) ++pos;
    if (pos + 3 < json.size() && json.substr(pos, 4) == "true") return true;
    return false;
}

// Extract the "payload" JSON object as a string_view substring
std::string extract_payload_json(std::string_view json) {
    auto pos = json.find("\"payload\"");
    if (pos == std::string_view::npos) return {};
    pos += 9; // length of "payload"
    while (pos < json.size() && (json[pos] == ' ' || json[pos] == ':' || json[pos] == '\t')) ++pos;
    if (pos >= json.size() || json[pos] != '{') return {};
    // Find matching brace
    int depth = 0;
    std::size_t start = pos;
    for (std::size_t i = start; i < json.size(); ++i) {
        if (json[i] == '{') ++depth;
        else if (json[i] == '}') {
            --depth;
            if (depth == 0) return std::string(json.substr(start, i - start + 1));
        }
    }
    return {};
}

} // anonymous namespace

// ─────────────────────────────────────────────────────────────────────────────
// Public API
// ─────────────────────────────────────────────────────────────────────────────

ParseResult parse_message(const std::string& json) {
    ParseResult result;

    if (json.empty()) {
        result.error = "Empty message";
        return result;
    }
    if (json.size() > MAX_MESSAGE_BYTES) {
        result.error = "Message exceeds maximum size (" + std::to_string(MAX_MESSAGE_BYTES) + " bytes)";
        return result;
    }

    std::string_view sv(json);

    // ── Try versioned envelope first ─────────────────────────────────────────
    if (is_versioned_envelope(sv)) {
        auto& env = result.envelope;

        env.protocol_version = static_cast<int>(extract_int64(sv, "protocol_version"));
        if (env.protocol_version != PROTOCOL_VERSION) {
            result.error = "Unsupported protocol_version: " + std::to_string(env.protocol_version)
                         + " (expected " + std::to_string(PROTOCOL_VERSION) + ")";
            return result;
        }

        env.session_id = extract_string(sv, "session_id");
        if (env.session_id.empty()) {
            result.error = "Missing or empty session_id";
            return result;
        }

        env.sequence = extract_int64(sv, "sequence");
        if (env.sequence < 0) {
            result.error = "Invalid sequence number: " + std::to_string(env.sequence);
            return result;
        }

        std::string type_str = extract_string(sv, "type");
        env.type = parse_message_type(type_str);
        if (env.type == MessageType::Unknown) {
            result.error = "Unknown message type: " + type_str;
            return result;
        }

        std::string payload_json = extract_payload_json(sv);
        std::string_view psv(payload_json);

        // Parse per-type payload
        switch (env.type) {
            case MessageType::PointerMove: {
                env.pointer_move.display_id = extract_string(psv, "display_id");
                if (env.pointer_move.display_id.empty()) env.pointer_move.display_id = "primary";
                env.pointer_move.x = extract_double(psv, "x");
                env.pointer_move.y = extract_double(psv, "y");
                env.pointer_move.source = extract_string(psv, "source");
                if (!std::isfinite(env.pointer_move.x) || !std::isfinite(env.pointer_move.y)
                    || env.pointer_move.x < 0.0 || env.pointer_move.x > 1.0
                    || env.pointer_move.y < 0.0 || env.pointer_move.y > 1.0) {
                    result.error = "pointer.move: x/y out of [0,1] range";
                    return result;
                }
                break;
            }
            case MessageType::ButtonSet: {
                env.button_set.button = extract_string(psv, "button");
                if (env.button_set.button != "left"
                    && env.button_set.button != "right"
                    && env.button_set.button != "middle") {
                    result.error = "button.set: unknown button '" + env.button_set.button + "'";
                    return result;
                }
                env.button_set.down = extract_bool(psv, "down");
                break;
            }
            case MessageType::Scroll: {
                env.scroll.horizontal = extract_double(psv, "horizontal");
                env.scroll.vertical   = extract_double(psv, "vertical");
                if (!std::isfinite(env.scroll.horizontal)) env.scroll.horizontal = 0.0;
                if (!std::isfinite(env.scroll.vertical))   env.scroll.vertical   = 0.0;
                // Bound scroll amount
                env.scroll.horizontal = std::clamp(env.scroll.horizontal, -10.0, 10.0);
                env.scroll.vertical   = std::clamp(env.scroll.vertical,   -10.0, 10.0);
                break;
            }
            case MessageType::KeyChord: {
                env.key_chord.key = extract_string(psv, "key");
                if (env.key_chord.key.empty()) {
                    result.error = "key.chord: missing key";
                    return result;
                }
                break;
            }
            default:
                // SessionHello, InputReleaseAll, ControlPause/Resume, Heartbeat, etc.
                // These have no payload that needs validation here.
                break;
        }

        env.raw_json = json;
        result.ok    = true;
        return result;
    }

    // ── Fall back to legacy flat GestureEvent JSON ────────────────────────────
    // The old Python IPC client sends the flat format without protocol_version.
    gesture::GestureEvent ev{};
    std::string parse_error;
    if (pipeline::parse_gesture_event_json(json, ev, &parse_error)) {
        auto& env = result.envelope;
        env.protocol_version = 0;  // legacy
        env.session_id       = "legacy";
        env.sequence         = 0;
        env.type             = MessageType::GestureEvent;
        env.raw_json         = json;
        result.ok            = true;
        return result;
    }

    result.error = "Not a valid versioned envelope or legacy gesture event: " + parse_error;
    return result;
}

bool check_sequence(int64_t seq, int64_t& last_seq) {
    if (seq <= last_seq) return false;
    last_seq = seq;
    return true;
}

} // namespace protocol
} // namespace gestureflow
