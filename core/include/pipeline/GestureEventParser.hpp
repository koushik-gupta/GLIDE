/**
 * @file GestureEventParser.hpp
 * @brief Strict parser for the line-delimited GestureEvent JSON protocol.
 *
 * This parser intentionally supports the flat message shape emitted by the
 * Python GestureEvent.to_json() method. Unknown JSON fields are skipped so
 * the protocol can grow without making the C++ engine accept malformed input.
 */

#pragma once

#include "gesture/GestureEvent.hpp"

#include <string>

namespace gestureflow {
namespace pipeline {

/**
 * @brief Parse one JSON object into a GestureEvent.
 *
 * Required fields: gesture_type, cursor_x, cursor_y, confidence,
 * is_right_hand and timestamp_ms. label is optional.
 *
 * Numeric values must be finite, coordinates/confidence must be in [0, 1],
 * and timestamps must be positive integer milliseconds.
 */
bool parse_gesture_event_json(
    const std::string& json,
    gesture::GestureEvent& event,
    std::string* error = nullptr
);

} // namespace pipeline
} // namespace gestureflow
