# Core C++ unit and integration tests.
# Run: cmake --build build --config Debug
#      ctest --test-dir build -C Debug --output-on-failure

find_package(Threads REQUIRED)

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

# ── Shared platform backend sources for test targets ───────────────────────

set(PLATFORM_BACKEND_SOURCES "")
if(WIN32)
    list(APPEND PLATFORM_BACKEND_SOURCES ../src/platform/windows/Win32Backend.cpp)
elseif(APPLE)
    list(APPEND PLATFORM_BACKEND_SOURCES ../src/platform/macos/QuartzBackend.cpp)
elseif(UNIX)
    list(APPEND PLATFORM_BACKEND_SOURCES
        ../src/platform/linux/X11Backend.cpp
        ../src/platform/linux/WaylandBackend.cpp
    )
endif()

function(configure_glide_test_target target_name)
    target_include_directories(${target_name} PRIVATE
        ${CMAKE_SOURCE_DIR}/core/include
    )
    target_compile_definitions(${target_name} PRIVATE GESTUREFLOW_TESTING)
    target_link_libraries(${target_name} PRIVATE Threads::Threads)

    if(MSVC)
        target_compile_options(${target_name} PRIVATE
            /EHsc /wd4005 /wd4100 /wd4189
        )
    endif()

    if(WIN32)
        target_link_libraries(${target_name} PRIVATE
            user32 kernel32 advapi32 gdi32 ws2_32 winmm
        )
    elseif(APPLE)
        target_link_libraries(${target_name} PRIVATE
            "-framework ApplicationServices"
            "-framework Carbon"
        )
    elseif(UNIX)
        find_package(X11 QUIET)
        if(X11_FOUND AND X11_Xtst_FOUND)
            target_compile_definitions(${target_name} PRIVATE GESTUREFLOW_HAS_X11)
            target_link_libraries(${target_name} PRIVATE
                ${X11_LIBRARIES} ${X11_Xtst_LIB}
            )
            if(X11_Xrandr_FOUND)
                target_compile_definitions(${target_name} PRIVATE GESTUREFLOW_HAS_XRANDR)
                target_link_libraries(${target_name} PRIVATE ${X11_Xrandr_LIB})
            endif()
        endif()
    endif()
endfunction()

# ── IInputBackend + InputRouter + MessageParser + IpcServer contract tests ─

add_executable(test_input_backend
    test_input_backend.cpp
    ../src/pipeline/InputRouter.cpp
    ../src/pipeline/IpcServer.cpp
    ../src/protocol/MessageParser.cpp
    ../src/pipeline/GestureEventParser.cpp
    ../src/utils/SmoothingFilter.cpp
    ../src/platform/BackendFactory.cpp
    ${PLATFORM_BACKEND_SOURCES}
)
configure_glide_test_target(test_input_backend)
add_test(NAME input_backend COMMAND test_input_backend)

# ── Production C++ IPC Test Host (links production IpcServer + InputRouter + FakeBackend) ─

add_executable(gestureflow_test_host
    test_ipc_host.cpp
    ../src/pipeline/InputRouter.cpp
    ../src/pipeline/IpcServer.cpp
    ../src/protocol/MessageParser.cpp
    ../src/pipeline/GestureEventParser.cpp
    ../src/utils/SmoothingFilter.cpp
    ../src/platform/BackendFactory.cpp
    ${PLATFORM_BACKEND_SOURCES}
)
configure_glide_test_target(gestureflow_test_host)

add_executable(test_hands_free test_hands_free.cpp)
target_include_directories(test_hands_free PRIVATE ${CMAKE_SOURCE_DIR}/core/include)
add_test(NAME hands_free_startup COMMAND test_hands_free)
