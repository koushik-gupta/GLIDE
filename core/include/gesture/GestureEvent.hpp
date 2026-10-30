/**
 * @file GestureEvent.hpp
 * @brief Core data structure representing a single detected gesture event.
 *
 * This struct is the central "message" that flows through the entire pipeline.
 * The Python AI layer produces these, the C++ engine consumes them.
 */

#pragma once

#include <cstdint>
#include <string>
#include <array>

namespace gestureflow {
namespace gesture {

/**
 * @enum GestureType
 * @brief All recognized gesture types in the system.
 */
enum class GestureType : uint8_t {
    NONE             = 0,

    // Cursor control
    POINT            = 1,  ///< Index finger pointing — moves cursor
    PINCH            = 2,  ///< Thumb + index pinch — primary click / drag
    OPEN_PALM        = 3,  ///< Full open hand — stop / release

    // Click gestures
    INDEX_CLICK      = 4,  ///< Index tap — left click
    MIDDLE_CLICK     = 5,  ///< Middle finger tap — middle click
    TWO_FINGER_TAP   = 6,  ///< Index + middle tap — right click

    // Scroll gestures
    TWO_FINGER_SWIPE = 7,  ///< Two-finger vertical move — scroll
    THREE_FINGER_SWIPE = 8, ///< Three-finger horizontal — switch workspace

    // System gestures
    FIST             = 9,  ///< Closed fist — grab / window drag
    PEACE_SIGN       = 10, ///< V sign — wake system / activate
    THUMBS_UP        = 11, ///< Volume up / confirm
    THUMBS_DOWN      = 12, ///< Volume down / cancel

    // Reserved for custom user-defined gestures
    CUSTOM_1         = 100,
    CUSTOM_2         = 101,
    CUSTOM_3         = 102,
};

/**
 * @struct HandLandmark
 * @brief Normalized 3D position of a single hand landmark (0.0 to 1.0).
 */
struct HandLandmark {
    float x = 0.0f;  ///< Horizontal, 0 = left, 1 = right
    float y = 0.0f;  ///< Vertical,   0 = top,  1 = bottom
    float z = 0.0f;  ///< Depth,      0 = near camera
};

/**
 * @struct GestureEvent
 * @brief A complete gesture event produced by the AI layer and consumed by the engine.
 */
struct GestureEvent {
    GestureType type = GestureType::NONE;

    /// Raw cursor position in normalized coords [0.0, 1.0]
    float cursor_x = 0.0f;
    float cursor_y = 0.0f;

    /// All 21 MediaPipe hand landmarks
    std::array<HandLandmark, 21> landmarks = {};

    /// Gesture confidence score [0.0, 1.0]
    float confidence = 0.0f;

    /// Which hand (true = right hand, false = left hand)
    bool is_right_hand = true;

    /// Timestamp in milliseconds since epoch
    int64_t timestamp_ms = 0;

    /// Human-readable gesture label (for debugging/logging)
    std::string label;
};

} // namespace gesture
} // namespace gestureflow
