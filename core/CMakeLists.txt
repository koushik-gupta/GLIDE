# ─────────────────────────────────────────────
# core/CMakeLists.txt
# Builds the GestureFlow C++ core engine
# ─────────────────────────────────────────────

# Collect all source files
file(GLOB_RECURSE CORE_SOURCES
    "${CMAKE_CURRENT_SOURCE_DIR}/src/*.cpp"
)

# Create the core executable
add_executable(gestureflow_core ${CORE_SOURCES})

# Include the core's own headers
target_include_directories(gestureflow_core PRIVATE
    ${CMAKE_CURRENT_SOURCE_DIR}/include
)

# MSVC-specific compile options for the core target
if(MSVC)
    target_compile_options(gestureflow_core PRIVATE
        /EHsc       # Enable C++ exception handling (required for std::chrono)
        /wd4005     # Suppress macro redefinition warnings (WIN32_LEAN_AND_MEAN / NOMINMAX
                    # defined globally by CMake AND again inside some headers — harmless)
        /wd4100     # Suppress unreferenced formal parameter (argc/argv in main)
        /wd4189     # Suppress initialized but unreferenced local variable (start_paused)
    )
endif()

# Link Windows system libraries (always available on MSVC)
target_link_libraries(gestureflow_core PRIVATE
    user32        # SendInput, mouse/keyboard simulation
    kernel32      # Process, thread management
    gdi32         # Screen capture hooks
    ws2_32        # Winsock — for IPC with Python/Rust layers
    winmm         # Multimedia timers (high-res timing)
)

# Link OpenCV if available
if(OpenCV_FOUND)
    target_link_libraries(gestureflow_core PRIVATE ${OpenCV_LIBS})
    target_include_directories(gestureflow_core PRIVATE ${OpenCV_INCLUDE_DIRS})
    target_compile_definitions(gestureflow_core PRIVATE GESTUREFLOW_HAS_OPENCV)
endif()

# Enable testing
if(BUILD_TESTING)
    add_subdirectory(tests)
endif()
