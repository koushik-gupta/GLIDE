/**
 * @file test_gesture_event_parser.cpp
 * @brief Regression tests for the Python -> C++ GestureEvent JSON protocol.
 */

#include "pipeline/GestureEventParser.hpp"

#include <cmath>
#include <iostream>
#include <string>

static int passed = 0;
static int failed = 0;

#define CHECK(condition, message) \
    do { \
        if (condition) { std::cout << "[PASS] " << message << "\n"; ++passed; } \
        else { std::cerr << "[FAIL] " << message << "\n"; ++failed; } \
    } while (false)

using gestureflow::gesture::GestureEvent;
using gestureflow::gesture::GestureType;
using gestureflow::pipeline::parse_gesture_event_json;

void test_python_json_whitespace() {
    const std::string json =
        "{\n"
        "  \"gesture_type\": \"POINT\",\n"
        "  \"cursor_x\": 0.375, \"cursor_y\": 0.625,\n"
        "  \"confidence\": 0.93, \"is_right_hand\": true,\n"
        "  \"timestamp_ms\": 1730000000123, \"label\": \"Index pointing\"\n"
        "}";

    GestureEvent event{};
    std::string error;
    const bool ok = parse_gesture_event_json(json, event, &error);
    CHECK(ok, "Accepts standard pretty-printed Python JSON (spaces after colons)");
    CHECK(event.type == GestureType::POINT, "Maps gesture name to enum");
    CHECK(std::fabs(event.cursor_x - 0.375f) < 1e-6f, "Parses cursor_x");
    CHECK(std::fabs(event.cursor_y - 0.625f) < 1e-6f, "Parses cursor_y");
    CHECK(std::fabs(event.confidence - 0.93f) < 1e-6f, "Parses confidence");
    CHECK(event.is_right_hand, "Parses boolean handedness");
    CHECK(event.timestamp_ms == 1730000000123LL, "Parses 64-bit timestamp");
    CHECK(event.label == "Index pointing", "Parses label");
}

void test_compact_json_and_escaped_label() {
    const std::string json =
        "{\"gesture_type\":\"PINCH\",\"cursor_x\":0,\"cursor_y\":1,"
        "\"confidence\":1,\"is_right_hand\":false,\"timestamp_ms\":42,"
        "\"label\":\"Pinch: \\\"click\\\"\\nready\"}";

    GestureEvent event{};
    CHECK(parse_gesture_event_json(json, event), "Accepts compact JSON");
    CHECK(event.type == GestureType::PINCH, "Parses PINCH");
    CHECK(!event.is_right_hand, "Parses false handedness");
    CHECK(event.label == "Pinch: \"click\"\nready", "Decodes quoted and newline escapes");
}

void test_unknown_nested_fields() {
    const std::string json =
        "{\"gesture_type\":\"OPEN_PALM\",\"cursor_x\":0.5,"
        "\"cursor_y\":0.5,\"confidence\":0.8,\"is_right_hand\":true,"
        "\"timestamp_ms\":99,\"extra\":{\"ignored\":[1,true,null]}}";
    GestureEvent event{};
    CHECK(parse_gesture_event_json(json, event), "Skips valid unknown nested JSON fields");
    CHECK(event.type == GestureType::OPEN_PALM, "Preserves known field values");
}

void test_rejects_excessive_nesting() {
    std::string json =
        "{\\"gesture_type\\":\\"POINT\\",\\"cursor_x\\":0,"
        "\\"cursor_y\\":0,\\"confidence\\":1,"
        "\\"is_right_hand\\":true,\\"timestamp_ms\\":1,\\"extra\\":";
    for (int i = 0; i < 40; ++i) json += "[";
    json += "0";
    for (int i = 0; i < 40; ++i) json += "]";
    json += "}";

    GestureEvent event{};
    CHECK(!parse_gesture_event_json(json, event),
          "Rejects deeply nested untrusted fields without unbounded recursion");
}

void test_rejects_malformed_and_ambiguous_payloads() {
    GestureEvent event{};
    event.type = GestureType::THUMBS_UP;
    std::string error;

    CHECK(!parse_gesture_event_json("{\"gesture_type\":\"POINT\"", event, &error),
          "Rejects truncated JSON");
    CHECK(!error.empty(), "Returns a parse error message");
    CHECK(event.type == GestureType::THUMBS_UP, "Does not mutate output on failure");

    CHECK(!parse_gesture_event_json(
        "{\"gesture_type\":\"MYSTERY\",\"cursor_x\":0,\"cursor_y\":0,"
        "\"confidence\":1,\"is_right_hand\":true,\"timestamp_ms\":1}", event),
        "Rejects unknown gesture name");

    CHECK(!parse_gesture_event_json(
        "{\"gesture_type\":\"POINT\",\"gesture_type\":\"PINCH\","
        "\"cursor_x\":0,\"cursor_y\":0,\"confidence\":1,"
        "\"is_right_hand\":true,\"timestamp_ms\":1}", event),
        "Rejects duplicate fields");

    CHECK(!parse_gesture_event_json(
        "{\"gesture_type\":\"POINT\",\"cursor_x\":NaN,\"cursor_y\":0,"
        "\"confidence\":1,\"is_right_hand\":true,\"timestamp_ms\":1}", event),
        "Rejects non-JSON NaN numeric tokens");

    CHECK(!parse_gesture_event_json(
        "{\"gesture_type\":\"POINT\",\"cursor_x\":1.01,\"cursor_y\":0,"
        "\"confidence\":1,\"is_right_hand\":true,\"timestamp_ms\":1}", event),
        "Rejects cursor coordinates outside [0, 1]");

    CHECK(!parse_gesture_event_json(
        "{\"gesture_type\":\"POINT\",\"cursor_x\":0,\"cursor_y\":0,"
        "\"confidence\":1.1,\"is_right_hand\":true,\"timestamp_ms\":1}", event),
        "Rejects confidence outside [0, 1]");

    CHECK(!parse_gesture_event_json(
        "{\"gesture_type\":\"POINT\",\"cursor_x\":0,\"cursor_y\":0,"
        "\"confidence\":1,\"is_right_hand\":true,\"timestamp_ms\":1.5}", event),
        "Rejects fractional timestamps");

    CHECK(!parse_gesture_event_json(
        "{\"gesture_type\":\"POINT\",\"cursor_x\":0,\"cursor_y\":0,"
        "\"confidence\":1,\"is_right_hand\":true,\"timestamp_ms\":0}", event),
        "Rejects non-positive timestamps");
}

int main() {
    std::cout << "=== GestureEvent JSON Parser Tests ===\n";
    test_python_json_whitespace();
    test_compact_json_and_escaped_label();
    test_unknown_nested_fields();
    test_rejects_excessive_nesting();
    test_rejects_malformed_and_ambiguous_payloads();
    std::cout << "\nResults: " << passed << " passed, " << failed << " failed\n";
    return failed == 0 ? 0 : 1;
}
