# Core C++ unit tests.
# Run: cmake --build build --config Debug
#      ctest --test-dir build -C Debug --output-on-failure

add_executable(test_smoothing_filter
    test_smoothing_filter.cpp
    ../src/utils/SmoothingFilter.cpp
)
target_include_directories(test_smoothing_filter PRIVATE
    ${CMAKE_SOURCE_DIR}/core/include
)
add_test(NAME smoothing_filter COMMAND test_smoothing_filter)

add_executable(test_gesture_event_parser
    test_gesture_event_parser.cpp
    ../src/pipeline/GestureEventParser.cpp
)
target_include_directories(test_gesture_event_parser PRIVATE
    ${CMAKE_SOURCE_DIR}/core/include
)
add_test(NAME gesture_event_parser COMMAND test_gesture_event_parser)
