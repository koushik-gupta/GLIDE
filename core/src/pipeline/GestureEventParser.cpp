/**
 * @file GestureEventParser.cpp
 * @brief Strict, dependency-free parser for GestureEvent JSON messages.
 */

#include "pipeline/GestureEventParser.hpp"

#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <limits>
#include <string>
#include <unordered_map>
#include <utility>

namespace gestureflow {
namespace pipeline {
namespace {

enum class JsonKind {
    STRING,
    NUMBER,
    BOOLEAN,
    OTHER
};

struct JsonValue {
    JsonKind kind = JsonKind::OTHER;
    std::string string_value;
    std::string number_token;
    bool bool_value = false;
};

void set_error(std::string* error, const char* message) {
    if (error != nullptr) {
        *error = message;
    }
}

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

class JsonReader {
public:
    explicit JsonReader(const std::string& input) : m_input(input) {}

    bool parse_object(std::unordered_map<std::string, JsonValue>& fields) {
        skip_whitespace();
        if (!consume('{')) return false;

        skip_whitespace();
        if (consume('}')) {
            skip_whitespace();
            return at_end();
        }

        while (m_pos < m_input.size()) {
            std::string key;
            if (!parse_string(key)) return false;
            skip_whitespace();
            if (!consume(':')) return false;
            skip_whitespace();

            JsonValue value;
            if (!parse_value(value)) return false;

            // Duplicate keys are ambiguous and therefore rejected.
            if (!fields.emplace(std::move(key), std::move(value)).second) {
                return false;
            }

            skip_whitespace();
            if (consume('}')) {
                skip_whitespace();
                return at_end();
            }
            if (!consume(',')) return false;
            skip_whitespace();
        }
        return false;
    }

private:
    bool at_end() const { return m_pos == m_input.size(); }

    void skip_whitespace() {
        while (m_pos < m_input.size()) {
            const char ch = m_input[m_pos];
            if (ch != ' ' && ch != '\t' && ch != '\r' && ch != '\n') break;
            ++m_pos;
        }
    }

    bool consume(char expected) {
        if (m_pos >= m_input.size() || m_input[m_pos] != expected) return false;
        ++m_pos;
        return true;
    }

    bool parse_hex_quad(std::uint32_t& value) {
        if (m_pos + 4 > m_input.size()) return false;
        value = 0;
        for (int i = 0; i < 4; ++i) {
            const char ch = m_input[m_pos++];
            value <<= 4U;
            if (ch >= '0' && ch <= '9') value |= static_cast<std::uint32_t>(ch - '0');
            else if (ch >= 'a' && ch <= 'f') value |= static_cast<std::uint32_t>(ch - 'a' + 10);
            else if (ch >= 'A' && ch <= 'F') value |= static_cast<std::uint32_t>(ch - 'A' + 10);
            else return false;
        }
        return true;
    }

    bool parse_string(std::string& output) {
        if (!consume('"')) return false;
        output.clear();

        while (m_pos < m_input.size()) {
            const unsigned char ch = static_cast<unsigned char>(m_input[m_pos++]);
            if (ch == '"') return true;
            if (ch < 0x20U) return false;

            if (ch != '\\') {
                output.push_back(static_cast<char>(ch));
                continue;
            }

            if (m_pos >= m_input.size()) return false;
            const char escaped = m_input[m_pos++];
            switch (escaped) {
                case '"': output.push_back('"'); break;
                case '\\': output.push_back('\\'); break;
                case '/': output.push_back('/'); break;
                case 'b': output.push_back('\b'); break;
                case 'f': output.push_back('\f'); break;
                case 'n': output.push_back('\n'); break;
                case 'r': output.push_back('\r'); break;
                case 't': output.push_back('\t'); break;
                case 'u': {
                    std::uint32_t codepoint = 0;
                    if (!parse_hex_quad(codepoint)) return false;

                    if (codepoint >= 0xD800U && codepoint <= 0xDBFFU) {
                        if (m_pos + 2 > m_input.size()
                            || m_input[m_pos] != '\\'
                            || m_input[m_pos + 1] != 'u') {
                            return false;
                        }
                        m_pos += 2;
                        std::uint32_t low = 0;
                        if (!parse_hex_quad(low) || low < 0xDC00U || low > 0xDFFFU) {
                            return false;
                        }
                        codepoint = 0x10000U
                            + ((codepoint - 0xD800U) << 10U)
                            + (low - 0xDC00U);
                    } else if (codepoint >= 0xDC00U && codepoint <= 0xDFFFU) {
                        return false;
                    }
                    append_utf8(output, codepoint);
                    break;
                }
                default:
                    return false;
            }
        }
        return false;
    }

    bool parse_number(JsonValue& value) {
        const std::size_t start = m_pos;

        if (m_pos < m_input.size() && m_input[m_pos] == '-') ++m_pos;

        if (m_pos >= m_input.size()) return false;
        if (m_input[m_pos] == '0') {
            ++m_pos;
        } else {
            if (m_input[m_pos] < '1' || m_input[m_pos] > '9') return false;
            while (m_pos < m_input.size()
                   && m_input[m_pos] >= '0' && m_input[m_pos] <= '9') {
                ++m_pos;
            }
        }

        if (m_pos < m_input.size() && m_input[m_pos] == '.') {
            ++m_pos;
            const std::size_t fraction_start = m_pos;
            while (m_pos < m_input.size()
                   && m_input[m_pos] >= '0' && m_input[m_pos] <= '9') {
                ++m_pos;
            }
            if (m_pos == fraction_start) return false;
        }

        if (m_pos < m_input.size() && (m_input[m_pos] == 'e' || m_input[m_pos] == 'E')) {
            ++m_pos;
            if (m_pos < m_input.size() && (m_input[m_pos] == '+' || m_input[m_pos] == '-')) {
                ++m_pos;
            }
            const std::size_t exponent_start = m_pos;
            while (m_pos < m_input.size()
                   && m_input[m_pos] >= '0' && m_input[m_pos] <= '9') {
                ++m_pos;
            }
            if (m_pos == exponent_start) return false;
        }

        value.kind = JsonKind::NUMBER;
        value.number_token = m_input.substr(start, m_pos - start);
        return true;
    }

    struct DepthGuard {
        explicit DepthGuard(int& depth) : m_depth(depth) { ++m_depth; }
        ~DepthGuard() { --m_depth; }
        int& m_depth;
    };

    bool parse_array() {
        if (m_depth >= MAX_NESTING_DEPTH || !consume('[')) return false;
        DepthGuard guard(m_depth);
        skip_whitespace();
        if (consume(']')) return true;

        while (m_pos < m_input.size()) {
            JsonValue ignored;
            if (!parse_value(ignored)) return false;
            skip_whitespace();
            if (consume(']')) return true;
            if (!consume(',')) return false;
            skip_whitespace();
        }
        return false;
    }

    bool parse_nested_object() {
        if (m_depth >= MAX_NESTING_DEPTH || !consume('{')) return false;
        DepthGuard guard(m_depth);
        skip_whitespace();
        if (consume('}')) return true;

        while (m_pos < m_input.size()) {
            std::string ignored_key;
            if (!parse_string(ignored_key)) return false;
            skip_whitespace();
            if (!consume(':')) return false;
            skip_whitespace();
            JsonValue ignored_value;
            if (!parse_value(ignored_value)) return false;
            skip_whitespace();
            if (consume('}')) return true;
            if (!consume(',')) return false;
            skip_whitespace();
        }
        return false;
    }

    bool parse_value(JsonValue& value) {
        skip_whitespace();
        if (m_pos >= m_input.size()) return false;

        if (m_input[m_pos] == '"') {
            value.kind = JsonKind::STRING;
            return parse_string(value.string_value);
        }
        if (m_input[m_pos] == '{') {
            value.kind = JsonKind::OTHER;
            return parse_nested_object();
        }
        if (m_input[m_pos] == '[') {
            value.kind = JsonKind::OTHER;
            return parse_array();
        }
        if (m_input.compare(m_pos, 4, "true") == 0) {
            m_pos += 4;
            value.kind = JsonKind::BOOLEAN;
            value.bool_value = true;
            return true;
        }
        if (m_input.compare(m_pos, 5, "false") == 0) {
            m_pos += 5;
            value.kind = JsonKind::BOOLEAN;
            value.bool_value = false;
            return true;
        }
        if (m_input.compare(m_pos, 4, "null") == 0) {
            m_pos += 4;
            value.kind = JsonKind::OTHER;
            return true;
        }
        return parse_number(value);
    }

    static constexpr int MAX_NESTING_DEPTH = 32;
    const std::string& m_input;
    std::size_t m_pos = 0;
    int m_depth = 0;
};

bool get_number(
    const std::unordered_map<std::string, JsonValue>& fields,
    const char* key,
    double& output
) {
    const auto it = fields.find(key);
    if (it == fields.end() || it->second.kind != JsonKind::NUMBER) return false;

    char* end = nullptr;
    output = std::strtod(it->second.number_token.c_str(), &end);
    return end != it->second.number_token.c_str()
        && end != nullptr && *end == '\0' && std::isfinite(output);
}

bool get_integer(
    const std::unordered_map<std::string, JsonValue>& fields,
    const char* key,
    std::int64_t& output
) {
    const auto it = fields.find(key);
    if (it == fields.end() || it->second.kind != JsonKind::NUMBER) return false;

    const std::string& token = it->second.number_token;
    if (token.find_first_of(".eE") != std::string::npos) return false;

    try {
        std::size_t parsed = 0;
        const long long value = std::stoll(token, &parsed, 10);
        if (parsed != token.size()) return false;
        output = static_cast<std::int64_t>(value);
        return true;
    } catch (...) {
        return false;
    }
}

bool parse_gesture_type(
    const std::string& name,
    gesture::GestureType& type
) {
    using GT = gesture::GestureType;
    if (name == "NONE") type = GT::NONE;
    else if (name == "POINT") type = GT::POINT;
    else if (name == "PINCH") type = GT::PINCH;
    else if (name == "OPEN_PALM") type = GT::OPEN_PALM;
    else if (name == "INDEX_CLICK") type = GT::INDEX_CLICK;
    else if (name == "MIDDLE_CLICK") type = GT::MIDDLE_CLICK;
    else if (name == "TWO_FINGER_TAP") type = GT::TWO_FINGER_TAP;
    else if (name == "TWO_FINGER_SWIPE") type = GT::TWO_FINGER_SWIPE;
    else if (name == "THREE_FINGER_SWIPE") type = GT::THREE_FINGER_SWIPE;
    else if (name == "FIST") type = GT::FIST;
    else if (name == "PEACE_SIGN") type = GT::PEACE_SIGN;
    else if (name == "THUMBS_UP") type = GT::THUMBS_UP;
    else if (name == "THUMBS_DOWN") type = GT::THUMBS_DOWN;
    else if (name == "CUSTOM_1") type = GT::CUSTOM_1;
    else if (name == "CUSTOM_2") type = GT::CUSTOM_2;
    else if (name == "CUSTOM_3") type = GT::CUSTOM_3;
    else return false;
    return true;
}

} // namespace

bool parse_gesture_event_json(
    const std::string& json,
    gesture::GestureEvent& event,
    std::string* error
) {
    std::unordered_map<std::string, JsonValue> fields;
    JsonReader reader(json);
    if (!reader.parse_object(fields)) {
        set_error(error, "message is not a valid JSON object");
        return false;
    }

    const auto type_it = fields.find("gesture_type");
    if (type_it == fields.end() || type_it->second.kind != JsonKind::STRING) {
        set_error(error, "gesture_type is missing or is not a string");
        return false;
    }

    gesture::GestureEvent parsed{};
    if (!parse_gesture_type(type_it->second.string_value, parsed.type)) {
        set_error(error, "gesture_type is not recognised");
        return false;
    }

    double cursor_x = 0.0;
    double cursor_y = 0.0;
    double confidence = 0.0;
    std::int64_t timestamp_ms = 0;

    if (!get_number(fields, "cursor_x", cursor_x)
        || !get_number(fields, "cursor_y", cursor_y)
        || !get_number(fields, "confidence", confidence)) {
        set_error(error, "cursor_x, cursor_y and confidence must be finite numbers");
        return false;
    }
    if (cursor_x < 0.0 || cursor_x > 1.0
        || cursor_y < 0.0 || cursor_y > 1.0) {
        set_error(error, "cursor coordinates must be in the range [0, 1]");
        return false;
    }
    if (confidence < 0.0 || confidence > 1.0) {
        set_error(error, "confidence must be in the range [0, 1]");
        return false;
    }

    const auto hand_it = fields.find("is_right_hand");
    if (hand_it == fields.end() || hand_it->second.kind != JsonKind::BOOLEAN) {
        set_error(error, "is_right_hand is missing or is not a boolean");
        return false;
    }

    if (!get_integer(fields, "timestamp_ms", timestamp_ms) || timestamp_ms <= 0) {
        set_error(error, "timestamp_ms must be a positive integer");
        return false;
    }

    const auto label_it = fields.find("label");
    if (label_it != fields.end()) {
        if (label_it->second.kind != JsonKind::STRING) {
            set_error(error, "label must be a string when provided");
            return false;
        }
        parsed.label = label_it->second.string_value;
    }

    parsed.cursor_x = static_cast<float>(cursor_x);
    parsed.cursor_y = static_cast<float>(cursor_y);
    parsed.confidence = static_cast<float>(confidence);
    parsed.is_right_hand = hand_it->second.bool_value;
    parsed.timestamp_ms = timestamp_ms;

    event = std::move(parsed);
    if (error != nullptr) error->clear();
    return true;
}

} // namespace pipeline
} // namespace gestureflow
