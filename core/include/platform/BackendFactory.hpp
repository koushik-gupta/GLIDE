/**
 * @file platform/BackendFactory.hpp
 * @brief Creates the correct IInputBackend for the current OS and session.
 *
 * This header has NO OS-specific includes. The factory selects at runtime
 * which backend to construct based on compile-time OS detection and runtime
 * session checks.
 */

#pragma once

#include "platform/IInputBackend.hpp"
#include <memory>
#include <string>

namespace gestureflow {
namespace platform {

enum class BackendKind {
    Win32,
    Quartz,
    X11,
    Wayland,
    Fake,      // test-only
    Unknown,
};

struct BackendSelection {
    BackendKind            kind    = BackendKind::Unknown;
    std::string            reason;
    std::unique_ptr<IInputBackend> backend;
};

/// Creates the appropriate backend for the current OS and session.
/// The caller owns the returned backend via unique_ptr.
/// On failure (no usable backend), returns a BackendSelection with
/// kind=Unknown and reason set to a diagnostic message.
BackendSelection create_backend();

/// Human-readable name for a BackendKind.
const char* backend_kind_name(BackendKind kind) noexcept;

} // namespace platform
} // namespace gestureflow
