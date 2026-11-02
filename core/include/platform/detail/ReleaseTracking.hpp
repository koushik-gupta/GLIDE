/**
 * @file platform/detail/ReleaseTracking.hpp
 * @brief Small, testable helpers for preserving native input-release state.
 *
 * An input is removed from the held-state set only after its release callback
 * reports success. Failed releases remain visible to the next retry.
 */
#pragma once

namespace gestureflow {
namespace platform {
namespace detail {

template <typename HeldSet, typename PressFn, typename ReleaseFn, typename Value>
bool press_release_tracked(
    HeldSet& held,
    const Value& value,
    PressFn&& press,
    ReleaseFn&& release
) {
    // Record before injecting the press so allocation cannot fail after input
    // is already held by the operating system.
    auto inserted = held.insert(value);
    if (!press(value)) {
        if (inserted.second) {
            held.erase(inserted.first);
        }
        return false;
    }
    if (!release(value)) {
        return false;
    }
    held.erase(value);
    return true;
}

template <typename HeldSet, typename ReleaseFn>
bool release_tracked(HeldSet& held, ReleaseFn&& release) {
    bool all_released = true;
    for (auto it = held.begin(); it != held.end();) {
        if (release(*it)) {
            it = held.erase(it);
        } else {
            all_released = false;
            ++it;
        }
    }
    return all_released;
}

} // namespace detail
} // namespace platform
} // namespace gestureflow
