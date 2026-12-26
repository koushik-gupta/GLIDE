/**
 * @file protocol/MessageParser.cpp
 * @brief Strict JSON parser, validator, and serializer for versioned IPC messages.
 *
 * Implements a complete recursive-descent JSON DOM parser with:
 *   - Strict UTF-8 validation (rejects overlong encodings, surrogates, NULs)
 *   -Bounded nesting depth (MAX_NESTING_DEPTH = 32)
 *   - Duplicate key rejection at every object level
 *   - Strict JSON type checking (booleans vs numbers vs strings vs arrays)
 *   - Full modifier array and SemanticKey validation (never defaults to Escape)
 *   - Safe JSON string escaping for all outgoing server responses
 */

#include "protocol/MessageParser.hpp"
#include "pipeline/GestureEventParser.hpp"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <iomanip>
#include <limits>
#include <sstream>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace gestureflow {
namespace protocol {

// ─────────────────────────────────────────────────────────────────────────────
// Type string tables
// ─────────────────────────────────────────────────────────────────────────────

MessageType parse_message_type(const std::string& s) {
    if (s == "session.hello")     return MessageType::SessionHello;
    if (s == "session.ready")     return MessageType::SessionReady;
    if (s == "session.reject")    return MessageType::SessionReject;
    if (s == "pointer.move")      return MessageType::PointerMove;
    if (s == "button.set")        return MessageType::ButtonSet;
    if (s == "scroll")            return MessageType::Scroll;
    if (s == "key.chord")         return MessageType::KeyChord;
    if (s == "key.set")           return MessageType::KeySet;
    if (s == "input.release_all") return MessageType::InputReleaseAll;
    if (s == "control.pause")          return MessageType::ControlPause;
    if (s == "control.resume")         return MessageType::ControlResume;
    if (s == "control.emergency_stop") return MessageType::ControlEmergencyStop;
    if (s == "health.heartbeat")  return MessageType::Heartbeat;
    if (s == "health.status")     return MessageType::HealthStatus;
    if (s == "display.query")     return MessageType::DisplayQuery;
    if (s == "display.info")      return MessageType::DisplayInfo;
    if (s == "cursor.query")      return MessageType::CursorQuery;
    if (s == "cursor.info")       return MessageType::CursorInfo;
    if (s == "session.shutdown")  return MessageType::SessionShutdown;
    if (s == "ack")               return MessageType::Ack;
    if (s == "error")             return MessageType::Error;
    if (s == "gesture_event")     return MessageType::GestureEvent;
    return MessageType::Unknown;
}

const char* message_type_str(MessageType t) noexcept {
    switch (t) {
        case MessageType::SessionHello:    return "session.hello";
        case MessageType::SessionReady:    return "session.ready";
        case MessageType::SessionReject:   return "session.reject";
        case MessageType::PointerMove:     return "pointer.move";
        case MessageType::ButtonSet:       return "button.set";
        case MessageType::Scroll:          return "scroll";
        case MessageType::KeyChord:        return "key.chord";
        case MessageType::KeySet:          return "key.set";
        case MessageType::InputReleaseAll: return "input.release_all";
        case MessageType::ControlPause:         return "control.pause";
        case MessageType::ControlResume:        return "control.resume";
        case MessageType::ControlEmergencyStop: return "control.emergency_stop";
        case MessageType::Heartbeat:       return "health.heartbeat";
        case MessageType::HealthStatus:    return "health.status";
        case MessageType::DisplayQuery:    return "display.query";
        case MessageType::DisplayInfo:     return "display.info";
        case MessageType::CursorQuery:     return "cursor.query";
        case MessageType::CursorInfo:      return "cursor.info";
        case MessageType::SessionShutdown: return "session.shutdown";
        case MessageType::Ack:             return "ack";
        case MessageType::Error:           return "error";
        case MessageType::GestureEvent:    return "gesture_event";
        default:                           return "unknown";
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// UTF-8 validation & JSON escaping
// ─────────────────────────────────────────────────────────────────────────────

bool is_valid_utf8(std::string_view input) noexcept {
    std::size_t i = 0;
    const std::size_t n = input.size();
    while (i < n) {
        const unsigned char b0 = static_cast<unsigned char>(input[i]);
        if (b0 == 0x00U) {
            return false; // Reject embedded NUL bytes
        }
        if (b0 < 0x80U) {
            ++i;
            continue;
        }
        if ((b0 & 0xE0U) == 0xC0U) {
            if (i + 1 >= n) return false;
            const unsigned char b1 = static_cast<unsigned char>(input[i + 1]);
            if ((b1 & 0xC0U) != 0x80U) return false;
            const uint32_t cp = ((b0 & 0x1FU) << 6U) | (b1 & 0x3FU);
            if (cp < 0x80U) return false; // Overlong 2-byte sequence
            i += 2;
            continue;
        }
        if ((b0 & 0xF0U) == 0xE0U) {
            if (i + 2 >= n) return false;
            const unsigned char b1 = static_cast<unsigned char>(input[i + 1]);
            const unsigned char b2 = static_cast<unsigned char>(input[i + 2]);
            if ((b1 & 0xC0U) != 0x80U || (b2 & 0xC0U) != 0x80U) return false;
            const uint32_t cp = ((b0 & 0x0FU) << 12U) | ((b1 & 0x3FU) << 6U) | (b2 & 0x3FU);
            if (cp < 0x800U) return false; // Overlong 3-byte sequence
            if (cp >= 0xD800U && cp <= 0xDFFFU) return false; // UTF-16 surrogates invalid in UTF-8
            i += 3;
            continue;
        }
        if ((b0 & 0xF8U) == 0xF0U) {
            if (i + 3 >= n) return false;
            const unsigned char b1 = static_cast<unsigned char>(input[i + 1]);
            const unsigned char b2 = static_cast<unsigned char>(input[i + 2]);
            const unsigned char b3 = static_cast<unsigned char>(input[i + 3]);
            if ((b1 & 0xC0U) != 0x80U || (b2 & 0xC0U) != 0x80U || (b3 & 0xC0U) != 0x80U) return false;
            const uint32_t cp = ((b0 & 0x07U) << 18U) | ((b1 & 0x3FU) << 12U)
                              | ((b2 & 0x3FU) << 6U)  | (b3 & 0x3FU);
            if (cp < 0x10000U || cp > 0x10FFFFU) return false;
            i += 4;
            continue;
        }
        return false;
    }
    return true;
}

std::string json_escape(std::string_view raw) {
    std::string out;
    out.reserve(raw.size() + 8);
    static constexpr char hex_digits[] = "0123456789abcdef";
    for (unsigned char ch : raw) {
        switch (ch) {
            case '"':  out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b";  break;
            case '\f': out += "\\f";  break;
            case '\n': out += "\\n";  break;
            case '\r': out += "\\r";  break;
            case '\t': out += "\\t";  break;
            default:
                if (ch < 0x20U) {
                    out += "\\u00";
                    out.push_back(hex_digits[(ch >> 4U) & 0x0FU]);
                    out.push_back(hex_digits[ch & 0x0FU]);
                } else {
                    out.push_back(static_cast<char>(ch));
                }
                break;
        }
    }
    return out;
}

// ─────────────────────────────────────────────────────────────────────────────
// Recursive-descent JSON DOM parser
// ─────────────────────────────────────────────────────────────────────────────

namespace {

enum class JsonKind {
    NULL_VAL,
    BOOL,
    NUMBER,
    STRING,
    ARRAY,
    OBJECT,
};

struct JsonValue {
    JsonKind                                      kind       = JsonKind::NULL_VAL;
    bool                                          bool_val   = false;
    std::string                                   str_val;
    std::string                                   num_token;
    std::vector<JsonValue>                        arr_val;
    std::unordered_map<std::string, JsonValue>    obj_val;
};

void append_utf8(std::string& output, std::uint32_t codepoint) {
    if (codepoint <= 0x7FU) {
        output.push_back(static_cast<char>(codepoint));
    } else if (codepoint <= 0x7FFU) {
        output.push_back(static_cast<char>(0xC0U | (codepoint >> 6U)));
        output.push_back(static_cast<char>(0x80U | (codepoint & 0x3FU)));
    } else if (codepoint <= 0xFFFFU) {
        output.push_back(static_cast<char>(0xE0U | (codepoint >> 12U)));
        output.push_back(static_cast<char>(0x80U | ((codepoint >> 6U) & 0x3FU)));
        output.push_back(static_cast<char>(0x80U | (codepoint & 0x3FU)));
    } else {
        output.push_back(static_cast<char>(0xF0U | (codepoint >> 18U)));
        output.push_back(static_cast<char>(0x80U | ((codepoint >> 12U) & 0x3FU)));
        output.push_back(static_cast<char>(0x80U | ((codepoint >> 6U) & 0x3FU)));
        output.push_back(static_cast<char>(0x80U | (codepoint & 0x3FU)));
    }
}

class StrictJsonParser {
public:
    explicit StrictJsonParser(std::string_view input) : m_input(input) {}

    bool parse_root_object(JsonValue& root, std::string& err) {
        skip_ws();
        if (!parse_value(root, err)) return false;
        skip_ws();
        if (m_pos != m_input.size()) {
            err = "Trailing characters after JSON root value";
            return false;
        }
        if (root.kind != JsonKind::OBJECT) {
            err = "Root JSON value must be an object";
            return false;
        }
        return true;
    }

private:
    static constexpr int MAX_NESTING_DEPTH = 32;

    void skip_ws() {
        while (m_pos < m_input.size()) {
            const char c = m_input[m_pos];
            if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
                ++m_pos;
            } else {
                break;
            }
        }
    }

    bool consume(char expected) {
        if (m_pos < m_input.size() && m_input[m_pos] == expected) {
            ++m_pos;
            return true;
        }
        return false;
    }

    bool parse_hex4(uint32_t& out) {
        if (m_pos + 4 > m_input.size()) return false;
        out = 0;
        for (int i = 0; i < 4; ++i) {
            char c = m_input[m_pos++];
            out <<= 4U;
            if (c >= '0' && c <= '9')      out |= static_cast<uint32_t>(c - '0');
            else if (c >= 'a' && c <= 'f') out |= static_cast<uint32_t>(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') out |= static_cast<uint32_t>(c - 'A' + 10);
            else return false;
        }
        return true;
    }

    bool parse_string(std::string& out, std::string& err) {
        if (!consume('"')) {
            err = "Expected '\"' to start string";
            return false;
        }
        out.clear();
        while (m_pos < m_input.size()) {
            unsigned char ch = static_cast<unsigned char>(m_input[m_pos++]);
            if (ch == '"') return true;
            if (ch < 0x20U) {
                err = "Unescaped control character in string";
                return false;
            }
            if (ch != '\\') {
                out.push_back(static_cast<char>(ch));
                continue;
            }
            if (m_pos >= m_input.size()) {
                err = "Unterminated escape sequence in string";
                return false;
            }
            char esc = m_input[m_pos++];
            switch (esc) {
                case '"':  out.push_back('"');  break;
                case '\\': out.push_back('\\'); break;
                case '/':  out.push_back('/');  break;
                case 'b':  out.push_back('\b'); break;
                case 'f':  out.push_back('\f'); break;
                case 'n':  out.push_back('\n'); break;
                case 'r':  out.push_back('\r'); break;
                case 't':  out.push_back('\t'); break;
                case 'u': {
                    uint32_t cp = 0;
                    if (!parse_hex4(cp)) {
                        err = "Invalid \\uXXXX hex escape";
                        return false;
                    }
                    if (cp == 0) {
                        err = "Null codepoint \\u0000 is not permitted";
                        return false;
                    }
                    if (cp >= 0xD800U && cp <= 0xDBFFU) {
                        if (m_pos + 2 > m_input.size() || m_input[m_pos] != '\\' || m_input[m_pos + 1] != 'u') {
                            err = "Unpaired high surrogate in \\u escape";
                            return false;
                        }
                        m_pos += 2;
                        uint32_t low = 0;
                        if (!parse_hex4(low) || low < 0xDC00U || low > 0xDFFFU) {
                            err = "Invalid low surrogate in \\u escape";
                            return false;
                        }
                        cp = 0x10000U + ((cp - 0xD800U) << 10U) + (low - 0xDC00U);
                    } else if (cp >= 0xDC00U && cp <= 0xDFFFU) {
                        err = "Unpaired low surrogate in \\u escape";
                        return false;
                    }
                    append_utf8(out, cp);
                    break;
                }
                default:
                    err = "Invalid escape character in string";
                    return false;
            }
        }
        err = "Unterminated string literal";
        return false;
    }

    bool parse_number(JsonValue& val, std::string& err) {
        std::size_t start = m_pos;
        if (m_pos < m_input.size() && m_input[m_pos] == '-') ++m_pos;
        if (m_pos >= m_input.size()) {
            err = "Malformed number token";
            return false;
        }
        if (m_input[m_pos] == '0') {
            ++m_pos;
            if (m_pos < m_input.size() && std::isdigit(static_cast<unsigned char>(m_input[m_pos]))) {
                err = "Leading zeros are not permitted in JSON numbers";
                return false;
            }
        } else if (m_input[m_pos] >= '1' && m_input[m_pos] <= '9') {
            while (m_pos < m_input.size() && std::isdigit(static_cast<unsigned char>(m_input[m_pos]))) {
                ++m_pos;
            }
        } else {
            err = "Invalid number token";
            return false;
        }

        if (m_pos < m_input.size() && m_input[m_pos] == '.') {
            ++m_pos;
            std::size_t frac_start = m_pos;
            while (m_pos < m_input.size() && std::isdigit(static_cast<unsigned char>(m_input[m_pos]))) {
                ++m_pos;
            }
            if (m_pos == frac_start) {
                err = "Missing fractional digits after decimal point";
                return false;
            }
        }

        if (m_pos < m_input.size() && (m_input[m_pos] == 'e' || m_input[m_pos] == 'E')) {
            ++m_pos;
            if (m_pos < m_input.size() && (m_input[m_pos] == '+' || m_input[m_pos] == '-')) {
                ++m_pos;
            }
            std::size_t exp_start = m_pos;
            while (m_pos < m_input.size() && std::isdigit(static_cast<unsigned char>(m_input[m_pos]))) {
                ++m_pos;
            }
            if (m_pos == exp_start) {
                err = "Missing exponent digits in number";
                return false;
            }
        }

        val.kind = JsonKind::NUMBER;
        val.num_token = std::string(m_input.substr(start, m_pos - start));
        return true;
    }

    bool parse_array(JsonValue& val, std::string& err) {
        if (m_depth >= MAX_NESTING_DEPTH) {
            err = "Maximum JSON nesting depth exceeded";
            return false;
        }
        if (!consume('[')) {
            err = "Expected '['";
            return false;
        }
        ++m_depth;
        val.kind = JsonKind::ARRAY;
        val.arr_val.clear();

        skip_ws();
        if (consume(']')) {
            --m_depth;
            return true;
        }

        while (m_pos < m_input.size()) {
            JsonValue elem;
            if (!parse_value(elem, err)) {
                --m_depth;
                return false;
            }
            val.arr_val.push_back(std::move(elem));
            skip_ws();
            if (consume(']')) {
                --m_depth;
                return true;
            }
            if (!consume(',')) {
                --m_depth;
                err = "Expected ',' or ']' in array";
                return false;
            }
            skip_ws();
        }
        --m_depth;
        err = "Unterminated JSON array";
        return false;
    }

    bool parse_object(JsonValue& val, std::string& err) {
        if (m_depth >= MAX_NESTING_DEPTH) {
            err = "Maximum JSON nesting depth exceeded";
            return false;
        }
        if (!consume('{')) {
            err = "Expected '{'";
            return false;
        }
        ++m_depth;
        val.kind = JsonKind::OBJECT;
        val.obj_val.clear();

        skip_ws();
        if (consume('}')) {
            --m_depth;
            return true;
        }

        while (m_pos < m_input.size()) {
            skip_ws();
            std::string key;
            if (!parse_string(key, err)) {
                --m_depth;
                return false;
            }
            skip_ws();
            if (!consume(':')) {
                --m_depth;
                err = "Expected ':' after object key";
                return false;
            }
            skip_ws();
            JsonValue child;
            if (!parse_value(child, err)) {
                --m_depth;
                return false;
            }
            if (!val.obj_val.emplace(std::move(key), std::move(child)).second) {
                --m_depth;
                err = "Duplicate key in JSON object";
                return false;
            }
            skip_ws();
            if (consume('}')) {
                --m_depth;
                return true;
            }
            if (!consume(',')) {
                --m_depth;
                err = "Expected ',' or '}' in object";
                return false;
            }
            skip_ws();
        }
        --m_depth;
        err = "Unterminated JSON object";
        return false;
    }

    bool parse_value(JsonValue& val, std::string& err) {
        skip_ws();
        if (m_pos >= m_input.size()) {
            err = "Unexpected end of JSON input";
            return false;
        }
        char c = m_input[m_pos];
        if (c == '"') {
            val.kind = JsonKind::STRING;
            return parse_string(val.str_val, err);
        }
        if (c == '{') {
            return parse_object(val, err);
        }
        if (c == '[') {
            return parse_array(val, err);
        }
        if (m_input.substr(m_pos, 4) == "true") {
            m_pos += 4;
            val.kind = JsonKind::BOOL;
            val.bool_val = true;
            return true;
        }
        if (m_input.substr(m_pos, 5) == "false") {
            m_pos += 5;
            val.kind = JsonKind::BOOL;
            val.bool_val = false;
            return true;
        }
        if (m_input.substr(m_pos, 4) == "null") {
            m_pos += 4;
            val.kind = JsonKind::NULL_VAL;
            return true;
        }
        return parse_number(val, err);
    }

    std::string_view m_input;
    std::size_t      m_pos   = 0;
    int              m_depth = 0;
};

bool get_strict_int64(
    const std::unordered_map<std::string, JsonValue>& obj,
    const std::string& key,
    int64_t& out
) {
    auto it = obj.find(key);
    if (it == obj.end() || it->second.kind != JsonKind::NUMBER) return false;
    const std::string& tok = it->second.num_token;
    if (tok.find_first_of(".eE") != std::string::npos) return false;
    try {
        std::size_t idx = 0;
        long long v = std::stoll(tok, &idx, 10);
        if (idx != tok.size()) return false;
        out = static_cast<int64_t>(v);
        return true;
    } catch (...) {
        return false;
    }
}

bool get_strict_double(
    const std::unordered_map<std::string, JsonValue>& obj,
    const std::string& key,
    double& out
) {
    auto it = obj.find(key);
    if (it == obj.end() || it->second.kind != JsonKind::NUMBER) return false;
    const std::string& tok = it->second.num_token;
    char* endp = nullptr;
    double val = std::strtod(tok.c_str(), &endp);
    if (endp == tok.c_str() || endp == nullptr || *endp != '\0' || !std::isfinite(val)) {
        return false;
    }
    out = val;
    return true;
}

bool get_strict_string(
    const std::unordered_map<std::string, JsonValue>& obj,
    const std::string& key,
    std::string& out
) {
    auto it = obj.find(key);
    if (it == obj.end() || it->second.kind != JsonKind::STRING) return false;
    out = it->second.str_val;
    return true;
}

bool get_strict_bool(
    const std::unordered_map<std::string, JsonValue>& obj,
    const std::string& key,
    bool& out
) {
    auto it = obj.find(key);
    if (it == obj.end() || it->second.kind != JsonKind::BOOL) return false;
    out = it->second.bool_val;
    return true;
}

bool parse_modifiers_array(
    const std::unordered_map<std::string, JsonValue>& payload_obj,
    std::vector<std::string>& out_names,
    std::vector<platform::SemanticKey>& out_keys,
    std::string& err
) {
    out_names.clear();
    out_keys.clear();
    auto it = payload_obj.find("modifiers");
    if (it == payload_obj.end()) {
        return true; // optional field, defaults to empty
    }
    if (it->second.kind != JsonKind::ARRAY) {
        err = "modifiers must be an array of strings";
        return false;
    }
    std::unordered_set<uint16_t> seen;
    for (const auto& elem : it->second.arr_val) {
        if (elem.kind != JsonKind::STRING || elem.str_val.empty()) {
            err = "modifiers elements must be non-empty strings";
            return false;
        }
        auto parsed = platform::parse_semantic_key(elem.str_val);
        if (!parsed.has_value()) {
            err = "Unknown modifier key: '" + elem.str_val + "'";
            return false;
        }
        if (!platform::is_modifier_key(*parsed)) {
            err = "Key '" + elem.str_val + "' is not a valid modifier key";
            return false;
        }
        uint16_t code = static_cast<uint16_t>(*parsed);
        if (!seen.insert(code).second) {
            err = "Duplicate modifier key in modifiers array: '" + elem.str_val + "'";
            return false;
        }
        out_names.push_back(elem.str_val);
        out_keys.push_back(*parsed);
    }
    return true;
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
    if (!is_valid_utf8(json)) {
        result.error = "Message contains invalid UTF-8 bytes or NUL characters";
        return result;
    }

    JsonValue root;
    std::string parse_err;
    StrictJsonParser parser(json);
    if (!parser.parse_root_object(root, parse_err)) {
        result.error = "Malformed JSON: " + parse_err;
        return result;
    }

    const auto& top = root.obj_val;

    // Check if this is a versioned envelope (contains "protocol_version" or "type" or "session_id")
    const bool has_versioned_fields =
        top.find("protocol_version") != top.end() ||
        top.find("type") != top.end() ||
        top.find("session_id") != top.end() ||
        top.find("sequence") != top.end();

    if (has_versioned_fields) {
        auto& env = result.envelope;

        int64_t pv = -1;
        if (!get_strict_int64(top, "protocol_version", pv)) {
            result.error = "Missing or non-integer protocol_version";
            return result;
        }
        env.protocol_version = static_cast<int>(pv);
        if (env.protocol_version != PROTOCOL_VERSION) {
            result.error = "Unsupported protocol_version: " + std::to_string(env.protocol_version)
                         + " (expected " + std::to_string(PROTOCOL_VERSION) + ")";
            return result;
        }

        if (!get_strict_string(top, "session_id", env.session_id) || env.session_id.empty()) {
            result.error = "Missing or invalid session_id";
            result.status = platform::ResultStatus::INVALID_SESSION;
            return result;
        }
        if (env.session_id.size() > 128) {
            result.error = "session_id exceeds maximum length (128)";
            result.status = platform::ResultStatus::INVALID_SESSION;
            return result;
        }

        if (!get_strict_int64(top, "sequence", env.sequence) || env.sequence < 0) {
            result.error = "Missing or negative sequence number";
            return result;
        }

        std::string type_str;
        if (!get_strict_string(top, "type", type_str) || type_str.empty()) {
            result.error = "Missing or non-string message type";
            return result;
        }
        env.type = parse_message_type(type_str);
        if (env.type == MessageType::Unknown) {
            result.error = "Unknown message type: " + type_str;
            return result;
        }

        auto payload_it = top.find("payload");
        if (payload_it == top.end() || payload_it->second.kind != JsonKind::OBJECT) {
            result.error = "Missing or non-object payload field";
            return result;
        }
        const auto& p_obj = payload_it->second.obj_val;

        switch (env.type) {
            case MessageType::SessionHello: {
                auto client_it = p_obj.find("client");
                if (client_it != p_obj.end()) {
                    if (client_it->second.kind != JsonKind::STRING || client_it->second.str_val.empty()) {
                        result.error = "session.hello: client must be a non-empty string";
                        return result;
                    }
                    env.session_hello.client = client_it->second.str_val;
                }
                auto pv_it = p_obj.find("protocol_version");
                if (pv_it != p_obj.end()) {
                    int64_t inner_pv = -1;
                    if (!get_strict_int64(p_obj, "protocol_version", inner_pv) || inner_pv != PROTOCOL_VERSION) {
                        result.error = "session.hello: unsupported payload protocol_version";
                        return result;
                    }
                    env.session_hello.protocol_version = static_cast<int>(inner_pv);
                }
                break;
            }

            case MessageType::PointerMove: {
                auto disp_it = p_obj.find("display_id");
                if (disp_it != p_obj.end()) {
                    if (disp_it->second.kind != JsonKind::STRING || disp_it->second.str_val.empty()) {
                        result.error = "pointer.move: display_id must be a non-empty string";
                        return result;
                    }
                    env.pointer_move.display_id = disp_it->second.str_val;
                } else {
                    env.pointer_move.display_id = "primary";
                }

                if (!get_strict_double(p_obj, "x", env.pointer_move.x) ||
                    !get_strict_double(p_obj, "y", env.pointer_move.y)) {
                    result.error = "pointer.move: x and y are required finite numbers";
                    return result;
                }
                if (env.pointer_move.x < 0.0 || env.pointer_move.x > 1.0 ||
                    env.pointer_move.y < 0.0 || env.pointer_move.y > 1.0) {
                    result.error = "pointer.move: x/y out of [0,1] range";
                    return result;
                }

                auto src_it = p_obj.find("source");
                if (src_it != p_obj.end()) {
                    if (src_it->second.kind != JsonKind::STRING) {
                        result.error = "pointer.move: source must be a string";
                        return result;
                    }
                    env.pointer_move.source = src_it->second.str_val;
                }
                break;
            }

            case MessageType::ButtonSet: {
                if (!get_strict_string(p_obj, "button", env.button_set.button)) {
                    result.error = "button.set: missing or non-string 'button' field";
                    return result;
                }
                if (env.button_set.button == "left") {
                    env.button_set.parsed_button = platform::MouseButton::Left;
                } else if (env.button_set.button == "right") {
                    env.button_set.parsed_button = platform::MouseButton::Right;
                } else if (env.button_set.button == "middle") {
                    env.button_set.parsed_button = platform::MouseButton::Middle;
                } else {
                    result.error = "button.set: unknown button '" + env.button_set.button + "'";
                    return result;
                }

                if (p_obj.count("source") && !get_strict_string(p_obj, "source", env.button_set.source)) {
                    result.error = "button.set: invalid source";
                    return result;
                }
                if (!get_strict_bool(p_obj, "down", env.button_set.down)) {
                    result.error = "button.set: missing or non-boolean 'down' field";
                    return result;
                }
                break;
            }

            case MessageType::Scroll: {
                if (p_obj.count("source") && !get_strict_string(p_obj, "source", env.scroll.source)) {
                    result.error = "scroll: invalid source";
                    return result;
                }
                const bool has_h = p_obj.find("horizontal") != p_obj.end();
                const bool has_v = p_obj.find("vertical") != p_obj.end();
                if (!has_h && !has_v) {
                    result.error = "scroll: requires at least 'horizontal' or 'vertical'";
                    return result;
                }
                if (has_h) {
                    if (!get_strict_double(p_obj, "horizontal", env.scroll.horizontal)) {
                        result.error = "scroll: 'horizontal' must be a finite number";
                        return result;
                    }
                    if (env.scroll.horizontal < -10.0 || env.scroll.horizontal > 10.0) {
                        result.error = "scroll: 'horizontal' exceeds [-10, 10] bounds";
                        return result;
                    }
                }
                if (has_v) {
                    if (!get_strict_double(p_obj, "vertical", env.scroll.vertical)) {
                        result.error = "scroll: 'vertical' must be a finite number";
                        return result;
                    }
                    if (env.scroll.vertical < -10.0 || env.scroll.vertical > 10.0) {
                        result.error = "scroll: 'vertical' exceeds [-10, 10] bounds";
                        return result;
                    }
                }
                break;
            }

            case MessageType::KeyChord:
            case MessageType::KeySet: {
                if (!get_strict_string(p_obj, "key", env.key_chord.key) || env.key_chord.key.empty()) {
                    result.error = std::string(message_type_str(env.type)) + ": missing or non-string 'key'";
                    return result;
                }
                auto parsed_k = platform::parse_semantic_key(env.key_chord.key);
                if (!parsed_k.has_value()) {
                    result.error = std::string(message_type_str(env.type)) + ": unknown semantic key '" + env.key_chord.key + "'";
                    return result;
                }
                env.key_chord.parsed_key = *parsed_k;

                std::string mod_err;
                if (!parse_modifiers_array(p_obj, env.key_chord.modifiers, env.key_chord.parsed_modifiers, mod_err)) {
                    result.error = std::string(message_type_str(env.type)) + ": " + mod_err;
                    return result;
                }

                if (env.type == MessageType::KeySet) {
                    if (!get_strict_bool(p_obj, "down", env.key_chord.down)) {
                        result.error = "key.set: missing or non-boolean 'down' field";
                        return result;
                    }
                    env.key_chord.atomic = false;
                } else {
                    env.key_chord.down   = true;
                    env.key_chord.atomic = true;
                }
                break;
            }

            case MessageType::ControlEmergencyStop: {
                auto r_it = p_obj.find("reason");
                if (r_it != p_obj.end() && r_it->second.kind == JsonKind::STRING) {
                    env.emergency_stop_reason = r_it->second.str_val;
                }
                break;
            }

            default:
                break;
        }

        env.raw_json  = json;
        result.ok     = true;
        result.status = platform::ResultStatus::SUCCESS;
        return result;
    }

    // ── Fall back to legacy flat GestureEvent JSON ────────────────────────────
    gesture::GestureEvent ev{};
    std::string legacy_error;
    if (pipeline::parse_gesture_event_json(json, ev, &legacy_error)) {
        auto& env = result.envelope;
        env.protocol_version = 0;  // legacy
        env.session_id       = "legacy";
        env.sequence         = 0;
        env.type             = MessageType::GestureEvent;
        env.raw_json         = json;
        result.ok            = true;
        result.status        = platform::ResultStatus::SUCCESS;
        return result;
    }

    result.error = "Not a valid versioned envelope or legacy gesture event: " + legacy_error;
    return result;
}

bool check_sequence(int64_t seq, int64_t& last_seq) noexcept {
    if (seq < 0 || seq <= last_seq) return false;
    last_seq = seq;
    return true;
}

std::string build_response_json(
    const std::string& session_id,
    int64_t            sequence,
    const std::string& type,
    const std::string& payload_json
) {
    std::ostringstream oss;
    oss << "{\"protocol_version\":" << PROTOCOL_VERSION
        << ",\"session_id\":\"" << json_escape(session_id) << "\""
        << ",\"sequence\":" << sequence
        << ",\"type\":\"" << json_escape(type) << "\""
        << ",\"payload\":" << (payload_json.empty() ? "{}" : payload_json)
        << "}\n";
    return oss.str();
}

std::string build_status_response_json(
    const std::string&     session_id,
    int64_t                sequence,
    const std::string&     request_type,
    platform::ResultStatus status,
    std::string_view       message,
    std::string_view       extra_fields_json
) {
    const bool is_ok = (status == platform::ResultStatus::SUCCESS);
    const char* resp_type = is_ok ? "ack" : "error";

    std::ostringstream payload;
    payload << "{\"ok\":" << (is_ok ? "true" : "false")
            << ",\"status\":\"" << platform::result_status_str(status) << "\""
            << ",\"request_type\":\"" << json_escape(request_type) << "\"";
    if (!message.empty()) {
        payload << ",\"message\":\"" << json_escape(message) << "\"";
        if (!is_ok) {
            payload << ",\"error\":\"" << json_escape(message) << "\"";
        }
    }
    if (!extra_fields_json.empty()) {
        payload << "," << extra_fields_json;
    }
    payload << "}";

    return build_response_json(session_id, sequence, resp_type, payload.str());
}

} // namespace protocol
} // namespace gestureflow
