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
    XWayland,
    Wayland,
    Fake,      // test-only
    Unknown,
};

struct BackendOptions {
    /// Under a Wayland session, XWayland is NEVER selected automatically.
    /// Set allow_xwayland = true (or GLIDE_ALLOW_XWAYLAND=1) to explicitly
    /// opt into XWayland compatibility mode.
    bool allow_xwayland = false;
};

struct BackendSelection {
    BackendKind                    kind         = BackendKind::Unknown;
    std::string                    session_type = "unknown";
    std::string                    reason;
    std::unique_ptr<IInputBackend> backend;
};

/// Creates the appropriate backend for the current OS and session.
BackendSelection create_backend(const BackendOptions& options = {});

/// Human-readable name for a BackendKind.
const char* backend_kind_name(BackendKind kind) noexcept;

} // namespace platform
} // namespace gestureflow
