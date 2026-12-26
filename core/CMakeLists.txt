# ---------------------------------------------
# core/CMakeLists.txt
# Builds the GestureFlow C++ core engine
# ---------------------------------------------

# Shared platform-independent sources
set(CORE_SOURCES
    src/pipeline/GestureEventParser.cpp
    src/pipeline/InputRouter.cpp
    src/pipeline/IpcServer.cpp
    src/protocol/MessageParser.cpp
    src/platform/BackendFactory.cpp
    src/utils/SmoothingFilter.cpp
    src/main.cpp
)

# Platform-specific backend sources
if(WIN32)
    list(APPEND CORE_SOURCES src/platform/windows/Win32Backend.cpp)
elseif(APPLE)
    list(APPEND CORE_SOURCES src/platform/macos/QuartzBackend.cpp)
elseif(UNIX)
    list(APPEND CORE_SOURCES
        src/platform/linux/X11Backend.cpp
        src/platform/linux/WaylandBackend.cpp
    )
endif()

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
        /wd4005     # Suppress macro redefinition warnings
        /wd4100     # Suppress unreferenced formal parameter
        /wd4189     # Suppress initialized but unreferenced local variable
    )
endif()

# Platform link libraries
if(WIN32)
    target_link_libraries(gestureflow_core PRIVATE
        user32        # SendInput, mouse/keyboard simulation, EnumDisplayMonitors
        kernel32      # Process, thread, named pipe management
        advapi32      # Security descriptors, DACLs, token SID queries
        gdi32         # Display DPI / device caps
        ws2_32        # Socket utilities
        winmm         # Multimedia timers
    )
elseif(APPLE)
    target_link_libraries(gestureflow_core PRIVATE
        "-framework ApplicationServices"
        "-framework Carbon"
    )
elseif(UNIX)
    find_package(Threads REQUIRED)
    target_link_libraries(gestureflow_core PRIVATE Threads::Threads)
    find_package(X11 QUIET)
    if(X11_FOUND AND X11_Xtst_FOUND)
        target_compile_definitions(gestureflow_core PRIVATE GESTUREFLOW_HAS_X11)
        target_link_libraries(gestureflow_core PRIVATE
            ${X11_LIBRARIES}
            ${X11_Xtst_LIB}
        )
        if(X11_Xrandr_FOUND)
            target_compile_definitions(gestureflow_core PRIVATE GESTUREFLOW_HAS_XRANDR)
            target_link_libraries(gestureflow_core PRIVATE ${X11_Xrandr_LIB})
        endif()
        message(STATUS "GestureFlow: X11/XTest found -- X11Backend enabled")
    else()
        message(STATUS "GestureFlow: X11/XTest not found -- X11Backend will be a stub")
    endif()
endif()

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

# Optional, input-free visual layer for the floating Qt assistant.
if(WIN32 AND MSVC)
    add_library(glide_glass SHARED src/platform/windows/IslandGlass.cpp)
    target_link_libraries(glide_glass PRIVATE windowsapp CoreMessaging dwmapi user32)
    target_compile_options(glide_glass PRIVATE /EHsc /bigobj)
endif()
