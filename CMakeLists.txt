cmake_minimum_required(VERSION 3.20)
project(GestureFlow VERSION 0.1.0 LANGUAGES CXX)

include(CTest)

# ---------------------------------------------
# Global C++ Standard
# ---------------------------------------------
set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# ---------------------------------------------
# Output directories
# ---------------------------------------------
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/bin)
set(CMAKE_LIBRARY_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/lib)
set(CMAKE_ARCHIVE_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/lib)

# ---------------------------------------------
# Platform detection
# ---------------------------------------------
if(WIN32)
    message(STATUS "GestureFlow: targeting Windows (Win32 backend)")
elseif(APPLE)
    message(STATUS "GestureFlow: targeting macOS (Quartz backend)")
elseif(UNIX)
    message(STATUS "GestureFlow: targeting Linux (X11/Wayland backend)")
else()
    message(WARNING "GestureFlow: unknown platform -- shared/fake-backend tests only")
endif()

# ---------------------------------------------
# Compiler flags
# ---------------------------------------------
if(MSVC)
    add_compile_options(
        /W4         # High warning level
        /WX-        # Don't treat warnings as errors (during early dev)
        /MP         # Multi-processor compilation
        /utf-8      # UTF-8 source
    )
    add_compile_definitions(
        _WIN32_WINNT=0x0A00   # Target Windows 10+
        NOMINMAX              # Don't let windows.h define min/max macros
        WIN32_LEAN_AND_MEAN   # Exclude rarely-used Windows headers
        UNICODE
        _UNICODE
    )
endif()

# ---------------------------------------------
# Find packages
# ---------------------------------------------
# OpenCV -- vision processing on C++ side
find_package(OpenCV QUIET)
if(OpenCV_FOUND)
    message(STATUS "OpenCV found: ${OpenCV_VERSION}")
else()
    message(WARNING "OpenCV not found. Vision components will be disabled.")
endif()

# ---------------------------------------------
# Include project headers globally
# ---------------------------------------------
include_directories(
    ${CMAKE_SOURCE_DIR}/core/include
)

# ---------------------------------------------
# Subdirectories
# ---------------------------------------------
add_subdirectory(core)

# ---------------------------------------------
# Installation rules (for packaging later)
# ---------------------------------------------
install(TARGETS gestureflow_core
    RUNTIME DESTINATION bin
    LIBRARY DESTINATION lib
    ARCHIVE DESTINATION lib
)

if(WIN32 AND MSVC)
    add_executable(glide_perception core/src/perception.cpp)
    target_link_libraries(glide_perception PRIVATE windowsapp d3d11 ole32 oleaut32 uiautomationcore)
    add_executable(glide_browser browser/relay.cpp)
    target_link_libraries(glide_browser PRIVATE advapi32)
endif()
