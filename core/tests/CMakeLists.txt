# ── Core Unit Tests ──────────────────────────────────────────

add_executable(test_smoothing_filter
    test_smoothing_filter.cpp
    ../src/utils/SmoothingFilter.cpp
)

# Link against the utils library (or the whole core library if needed)
# In this architecture, core is built as a set of object files or static libs.
# If test_smoothing_filter.cpp includes SmoothingFilter.cpp directly, we don't even need to link.
# But since we have targets, let's just compile the test and include the directories.

target_include_directories(test_smoothing_filter PRIVATE
    ${CMAKE_SOURCE_DIR}/core/include
)

# test_smoothing_filter.cpp currently #includes the implementation directly (unity build style for tests)
# or we can link the utils object.
