# Core C++ unit tests.
# Run: cmake --build build --config Debug
#      ctest --test-dir build -C Debug --output-on-failure
#
# NOTE: Test executables compile individual .cpp files directly (not linking
# against gestureflow_core) so they remain independently buildable.

# ── Existing tests (platform-independent) ──────────────────────────────────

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

# ── IInputBackend contract tests (use FakeBackend -- platform-independent) ──

set(INPUT_BACKEND_SOURCES
    test_input_backend.cpp
    ../src/pipeline/InputRouter.cpp
    ../src/protocol/MessageParser.cpp
    ../src/pipeline/GestureEventParser.cpp
    ../src/utils/SmoothingFilter.cpp
    ../src/platform/BackendFactory.cpp
)

# Each platform needs its native backend compiled in even for tests that only
# use FakeBackend, because BackendFactory.cpp references backend headers.
if(WIN32)
    list(APPEND INPUT_BACKEND_SOURCES ../src/platform/windows/Win32Backend.cpp)
elseif(APPLE)
    list(APPEND INPUT_BACKEND_SOURCES ../src/platform/macos/QuartzBackend.cpp)
elseif(UNIX)
    list(APPEND INPUT_BACKEND_SOURCES
        ../src/platform/linux/X11Backend.cpp
        ../src/platform/linux/WaylandBackend.cpp
    )
endif()

add_executable(test_input_backend ${INPUT_BACKEND_SOURCES})
target_include_directories(test_input_backend PRIVATE
    ${CMAKE_SOURCE_DIR}/core/include
)
target_compile_definitions(test_input_backend PRIVATE GESTUREFLOW_TESTING)

if(MSVC)
    target_compile_options(test_input_backend PRIVATE
        /EHsc /wd4005 /wd4100 /wd4189
    )
endif()

# Platform link libraries for tests
if(WIN32)
    target_link_libraries(test_input_backend PRIVATE
        user32 kernel32 gdi32 ws2_32 winmm
    )
elseif(APPLE)
    target_link_libraries(test_input_backend PRIVATE
        "-framework ApplicationServices"
        "-framework Carbon"
    )
elseif(UNIX)
    find_package(X11 QUIET)
    if(X11_FOUND AND X11_Xtst_FOUND)
        target_compile_definitions(test_input_backend PRIVATE GESTUREFLOW_HAS_X11)
        target_link_libraries(test_input_backend PRIVATE
            ${X11_LIBRARIES} ${X11_Xtst_LIB}
        )
    endif()
endif()

add_test(NAME input_backend COMMAND test_input_backend)
