/**
 * @file pipeline/IpcServer.cpp
 * @brief Secure cross-platform IPC server implementation.
 *
 * Implements:
 *   - Windows synchronous duplex Named Pipe with current-user SID DACL
 *     and PIPE_REJECT_REMOTE_CLIENTS (no permissive fallback).
 *   - Linux & macOS private Unix-domain socket (0600) in a verified private
 *     per-user directory (0700) with lstat symlink rejection and active-server
 *     connect probe before unlinking stale sockets.
 *   - Strict framing: multiple messages per read, partial reads, UTF-8 check,
 *     accumulator overflow disconnect policy.
 *   - Sequence monotonicity and single-session enforcement.
 *   - Correlated truthful responses (session.ready, session.reject, display.info,
 *     cursor.info, health.status, ack, error).
 *   - Heartbeat watchdog timer that releases held input on timeout.
 */

#include "pipeline/IpcServer.hpp"
#include "pipeline/GestureEventParser.hpp"
#include "protocol/MessageParser.hpp"

#include <algorithm>
#include <chrono>
#include <cstring>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <utility>
#include <vector>

#if defined(_WIN32)
    #define WIN32_LEAN_AND_MEAN
    #define NOMINMAX
    #include <windows.h>
    #include <accctrl.h>
    #include <aclapi.h>
    #include <sddl.h>
#elif defined(__unix__) || defined(__APPLE__)
    #include <sys/socket.h>
    #include <sys/stat.h>
    #include <sys/types.h>
    #include <sys/un.h>
    #include <unistd.h>
    #include <fcntl.h>
    #include <cerrno>
    #include <cstdlib>
    #include <pwd.h>
#endif

namespace gestureflow {
namespace pipeline {

namespace {

std::string build_capabilities_json(const platform::BackendCapabilities& caps) {
    auto has_cap = [&](platform::BackendCapability c) {
        return std::find(caps.begin(), caps.end(), c) != caps.end();
    };
    std::ostringstream oss;
    oss << "{"
        << "\"pointer_move\":"                << (has_cap(platform::BackendCapability::PointerMove) ? "true" : "false") << ","
        << "\"left_button\":"                 << (has_cap(platform::BackendCapability::LeftButton) ? "true" : "false") << ","
        << "\"right_button\":"                << (has_cap(platform::BackendCapability::RightButton) ? "true" : "false") << ","
        << "\"middle_button\":"               << (has_cap(platform::BackendCapability::MiddleButton) ? "true" : "false") << ","
        << "\"vertical_scroll\":"             << (has_cap(platform::BackendCapability::VerticalScroll) ? "true" : "false") << ","
        << "\"horizontal_scroll\":"           << (has_cap(platform::BackendCapability::HorizontalScroll) ? "true" : "false") << ","
        << "\"keyboard_input\":"              << (has_cap(platform::BackendCapability::KeyboardInput) ? "true" : "false") << ","
        << "\"cursor_position_readback\":"    << (has_cap(platform::BackendCapability::CursorPositionReadback) ? "true" : "false") << ","
        << "\"global_physical_input_monitor\":" << (has_cap(platform::BackendCapability::GlobalPhysicalInputMonitor) ? "true" : "false") << ","
        << "\"emergency_hotkey\":"            << (has_cap(platform::BackendCapability::EmergencyHotkey) ? "true" : "false") << ","
        << "\"multi_display_geometry\":"      << (has_cap(platform::BackendCapability::MultiDisplayGeometry) ? "true" : "false")
        << "}";
    return oss.str();
}

std::string build_displays_payload_json(InputRouter& router) {
    auto disp_res = router.displays();
    std::ostringstream oss;
    if (disp_res.is_error()) {
        oss << "{\"ok\":false"
            << ",\"status\":\"" << platform::result_status_str(disp_res.status()) << "\""
            << ",\"error\":\"" << protocol::json_escape(disp_res.error().message) << "\""
            << ",\"displays\":[]}";
        return oss.str();
    }

    oss << "{\"ok\":true,\"status\":\"SUCCESS\",\"displays\":[";
    const auto& list = disp_res.value();
    for (std::size_t i = 0; i < list.size(); ++i) {
        if (i > 0) oss << ",";
        const auto& d = list[i];
        oss << "{\"id\":\"" << protocol::json_escape(d.id) << "\""
            << ",\"origin_x\":" << d.origin_x
            << ",\"origin_y\":" << d.origin_y
            << ",\"width\":" << d.width
            << ",\"height\":" << d.height
            << ",\"scale_factor\":" << d.scale_factor
            << ",\"primary\":" << (d.primary ? "true" : "false")
            << "}";
    }
    oss << "]}";
    return oss.str();
}

std::string build_cursor_payload_json(InputRouter& router) {
    auto cur_res = router.query_cursor();
    std::ostringstream oss;
    if (cur_res.is_error()) {
        oss << "{\"ok\":false"
            << ",\"status\":\"" << platform::result_status_str(cur_res.status()) << "\""
            << ",\"error\":\"" << protocol::json_escape(cur_res.error().message) << "\""
            << ",\"fresh\":false}";
        return oss.str();
    }
    const auto& c = cur_res.value();
    const auto sstate = router.session_state();
    oss << "{\"ok\":true"
        << ",\"status\":\"SUCCESS\""
        << ",\"session_state\":\"" << session_state_str(sstate) << "\""
        << ",\"paused\":" << (sstate != SessionState::SESSION_ACTIVE ? "true" : "false")
        << ",\"display_id\":\"" << protocol::json_escape(c.display_id) << "\""
        << ",\"x\":" << c.normalized_x
        << ",\"y\":" << c.normalized_y
        << ",\"pixel_x\":" << c.pixel_x
        << ",\"pixel_y\":" << c.pixel_y
        << ",\"timestamp_ms\":" << c.timestamp_ms
        << ",\"coordinate_space\":\"" << protocol::json_escape(c.coordinate_space) << "\""
        << ",\"fresh\":" << (c.fresh ? "true" : "false")
        << ",\"age_ms\":" << c.age_ms
        << ",\"physical_button_down\":" << (c.physical_button_down ? "true" : "false")
        << ",\"physical_scroll\":" << (c.physical_scroll ? "true" : "false")
        << ",\"physical_key_down\":" << (c.physical_key_down ? "true" : "false")
        << "}";
    return oss.str();
}

#if !defined(_WIN32)
// Verify that a directory exists (or create it with 0700), is NOT a symlink,
// is owned by the current effective UID, and has private 0700 permissions.
bool ensure_secure_runtime_dir(const std::string& dir_path, bool create_if_missing) {
    struct stat st{};
    if (::lstat(dir_path.c_str(), &st) != 0) {
        if (!create_if_missing || errno != ENOENT) {
            return false;
        }
        if (::mkdir(dir_path.c_str(), 0700) != 0 && errno != EEXIST) {
            return false;
        }
        if (::lstat(dir_path.c_str(), &st) != 0) {
            return false;
        }
    }

    // Reject symlinks unconditionally
    if (S_ISLNK(st.st_mode) || !S_ISDIR(st.st_mode)) {
        std::cerr << "[IpcServer] Runtime directory is a symlink or not a directory: " << dir_path << "\n";
        return false;
    }

    // Must be owned by the current effective user
    if (st.st_uid != ::geteuid()) {
        std::cerr << "[IpcServer] Runtime directory is not owned by current user: " << dir_path << "\n";
        return false;
    }

    // Ensure no group/other permissions (0700)
    if ((st.st_mode & 0077) != 0) {
        if (::chmod(dir_path.c_str(), 0700) != 0) {
            std::cerr << "[IpcServer] Could not restrict permissions on runtime directory: " << dir_path << "\n";
            return false;
        }
        if (::lstat(dir_path.c_str(), &st) != 0 || (st.st_mode & 0077) != 0) {
            return false;
        }
    }
    return true;
}

// Verify parent directory of an explicit socket path is owned by current user and not a symlink
bool validate_socket_parent_dir(const std::string& socket_path) {
    auto slash = socket_path.find_last_of('/');
    std::string dir = (slash == std::string::npos) ? "." : (slash == 0 ? "/" : socket_path.substr(0, slash));
    struct stat st{};
    if (::lstat(dir.c_str(), &st) != 0) {
        return false;
    }
    if (S_ISLNK(st.st_mode) || !S_ISDIR(st.st_mode)) {
        std::cerr << "[IpcServer] Socket parent directory is a symlink or not a directory: " << dir << "\n";
        return false;
    }
    // Allow /tmp only if sticky bit is set or owned by current user; prefer private subdirs
    if (st.st_uid != ::geteuid() && dir != "/tmp" && dir != "/private/tmp") {
        std::cerr << "[IpcServer] Socket parent directory not owned by current user: " << dir << "\n";
        return false;
    }
    return true;
}

// Safely check if an existing socket path is stale before unlinking.
// Returns true if the path does not exist or was safely unlinked as stale.
// Returns false if the path is not a socket, is owned by another user, or has an active server.
bool cleanup_stale_socket_safely(const std::string& socket_path) {
    struct stat st{};
    if (::lstat(socket_path.c_str(), &st) != 0) {
        return (errno == ENOENT);
    }

    // Never unlink a regular file, directory, or symlink
    if (S_ISLNK(st.st_mode) || !S_ISSOCK(st.st_mode)) {
        std::cerr << "[IpcServer] Refusing to unlink non-socket path: " << socket_path << "\n";
        return false;
    }

    // Never unlink a socket owned by another user
    if (st.st_uid != ::geteuid()) {
        std::cerr << "[IpcServer] Refusing to unlink socket owned by another user: " << socket_path << "\n";
        return false;
    }

    // Probe whether an active server is listening on this socket
    int probe_fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
    if (probe_fd >= 0) {
        sockaddr_un addr{};
        addr.sun_family = AF_UNIX;
        std::strncpy(addr.sun_path, socket_path.c_str(), sizeof(addr.sun_path) - 1);
        int rc = ::connect(probe_fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr));
        int err = errno;
        ::close(probe_fd);
        if (rc == 0 || err == EAGAIN || err == EWOULDBLOCK || err == EINPROGRESS) {
            std::cerr << "[IpcServer] Active IPC server is already listening at: " << socket_path << "\n";
            return false;
        }
        if (err != ECONNREFUSED && err != ENOENT) {
            std::cerr << "[IpcServer] Unexpected error probing existing socket (" << strerror(err) << "): "
                      << socket_path << "\n";
            return false;
        }
    }

    // Confirmed user-owned stale socket — unlink safely
    if (::unlink(socket_path.c_str()) != 0 && errno != ENOENT) {
        std::cerr << "[IpcServer] Failed to unlink stale socket: " << strerror(errno) << "\n";
        return false;
    }
    return true;
}
#endif

#if defined(_WIN32)
// Build a security descriptor granting pipe access ONLY to the current process token's user SID.
struct ScopedPipeSecurity {
    SECURITY_ATTRIBUTES sa{};
    PSECURITY_DESCRIPTOR pSD = nullptr;
    PACL pACL = nullptr;
    PTOKEN_USER pTokenUser = nullptr;
    bool valid = false;

    ScopedPipeSecurity() {
        HANDLE hToken = nullptr;
        if (!OpenProcessToken(GetCurrentProcess(), TOKEN_QUERY, &hToken)) {
            return;
        }
        DWORD len = 0;
        GetTokenInformation(hToken, TokenUser, nullptr, 0, &len);
        if (len == 0) {
            CloseHandle(hToken);
            return;
        }
        pTokenUser = static_cast<PTOKEN_USER>(LocalAlloc(LPTR, len));
        if (!pTokenUser || !GetTokenInformation(hToken, TokenUser, pTokenUser, len, &len)) {
            CloseHandle(hToken);
            return;
        }
        CloseHandle(hToken);

        pSD = LocalAlloc(LPTR, SECURITY_DESCRIPTOR_MIN_LENGTH);
        if (!pSD || !InitializeSecurityDescriptor(pSD, SECURITY_DESCRIPTOR_REVISION)) {
            return;
        }

        EXPLICIT_ACCESSA ea{};
        ea.grfAccessPermissions = GENERIC_READ | GENERIC_WRITE | SYNCHRONIZE | FILE_WRITE_ATTRIBUTES;
        ea.grfAccessMode        = SET_ACCESS;
        ea.grfInheritance       = NO_INHERITANCE;
        ea.Trustee.TrusteeForm  = TRUSTEE_IS_SID;
        ea.Trustee.TrusteeType  = TRUSTEE_IS_USER;
        ea.Trustee.ptstrName    = reinterpret_cast<LPSTR>(pTokenUser->User.Sid);

        if (SetEntriesInAclA(1, &ea, nullptr, &pACL) != ERROR_SUCCESS || !pACL) {
            return;
        }
        if (!SetSecurityDescriptorDacl(pSD, TRUE, pACL, FALSE)) {
            return;
        }

        sa.nLength              = sizeof(SECURITY_ATTRIBUTES);
        sa.lpSecurityDescriptor = pSD;
        sa.bInheritHandle       = FALSE;
        valid = true;
    }

    ~ScopedPipeSecurity() {
        if (pACL)       LocalFree(pACL);
        if (pSD)        LocalFree(pSD);
        if (pTokenUser) LocalFree(pTokenUser);
    }
};
#endif

} // anonymous namespace

// ─────────────────────────────────────────────────────────────────────────────
// Endpoint derivation
// ─────────────────────────────────────────────────────────────────────────────

std::string IpcServer::default_endpoint() {
    if (const char* env_ep = std::getenv("GLIDE_IPC_ENDPOINT")) {
        if (*env_ep != '\0') {
            return std::string(env_ep);
        }
    }

#if defined(_WIN32)
    char username[256] = "user";
    DWORD len = sizeof(username);
    if (!GetUserNameA(username, &len) || username[0] == '\0') {
        std::strcpy(username, "user");
    }
    return std::string(IpcServer::PIPE_NAME_PREFIX) + username;
#else
    const uid_t uid = ::geteuid();

    // 1. Prefer $XDG_RUNTIME_DIR when set and secure
    if (const char* xdg = std::getenv("XDG_RUNTIME_DIR")) {
        if (*xdg != '\0' && ensure_secure_runtime_dir(xdg, false)) {
            std::string sub = std::string(xdg) + "/glide";
            if (ensure_secure_runtime_dir(sub, true)) {
                std::string candidate = sub + "/" + UNIX_SOCKET_FILENAME;
                if (candidate.size() < sizeof(sockaddr_un::sun_path)) {
                    return candidate;
                }
            }
        }
    }

    // 2. Private per-user directory in /tmp with 0700 permissions
    std::string fallback_dir = "/tmp/glide-runtime-" + std::to_string(uid);
    ensure_secure_runtime_dir(fallback_dir, true);
    return fallback_dir + "/" + UNIX_SOCKET_FILENAME;
#endif
}

// ─────────────────────────────────────────────────────────────────────────────
// Standard InputRouter Callbacks
// ─────────────────────────────────────────────────────────────────────────────

IpcServerCallbacks IpcServer::make_router_callbacks(
    InputRouter&          router,
    std::function<void()> on_shutdown_requested
) {
    IpcServerCallbacks cbs;

    cbs.on_gesture_event = [&router](gesture::GestureEvent event) {
        router.route(event);
    };

    cbs.on_session_hello = [&router](const protocol::MessageEnvelope& env) -> DispatchOutcome {
        DispatchOutcome out;
        auto res = router.begin_session(env.session_id);
        if (res.is_error()) {
            out.status        = res.status();
            out.message       = res.error().message;
            out.response_type = "session.reject";
            out.close_session = true;
            return out;
        }

        const bool ready = router.backend_ready();
        const auto caps  = router.capabilities();
        std::ostringstream payload;
        payload << "{"
                << "\"ok\":true"
                << ",\"status\":\"SUCCESS\""
                << ",\"protocol_version\":" << protocol::PROTOCOL_VERSION
                << ",\"session_id\":\"" << protocol::json_escape(env.session_id) << "\""
                << ",\"backend\":\"" << protocol::json_escape(router.backend_name()) << "\""
                << ",\"backend_ready\":" << (ready ? "true" : "false")
                << ",\"session_state\":\"" << session_state_str(router.session_state()) << "\""
                << ",\"paused\":true"
                << ",\"capabilities\":" << build_capabilities_json(caps)
                << ",\"permissions\":{\"input_control\":\"" << (ready ? "granted" : "denied_or_unavailable") << "\"}"
                << ",\"error\":\"" << protocol::json_escape(ready ? "" : router.backend_reason()) << "\""
                << "}";

        out.status              = platform::ResultStatus::SUCCESS;
        out.response_type       = "session.ready";
        out.custom_payload_json = payload.str();
        return out;
    };

    cbs.on_message = [&router](const protocol::MessageEnvelope& env) -> DispatchOutcome {
        using Type = protocol::MessageType;
        DispatchOutcome out;

        switch (env.type) {
            case Type::PointerMove: {
                auto r = router.route_move(
                    {env.pointer_move.display_id, env.pointer_move.x, env.pointer_move.y},
                    env.session_id
                );
                out.status  = r.status();
                out.message = r.is_error() ? r.error().message : "";
                break;
            }
            case Type::ButtonSet: {
                auto r = router.route_button(
                    env.button_set.parsed_button,
                    env.button_set.down,
                    env.session_id
                );
                out.status  = r.status();
                out.message = r.is_error() ? r.error().message : "";
                break;
            }
            case Type::Scroll: {
                auto r = router.route_scroll(
                    env.scroll.horizontal,
                    env.scroll.vertical,
                    env.session_id
                );
                out.status  = r.status();
                out.message = r.is_error() ? r.error().message : "";
                break;
            }
            case Type::KeyChord:
            case Type::KeySet: {
                platform::KeyAction ka;
                ka.key          = env.key_chord.parsed_key;
                ka.modifiers    = env.key_chord.parsed_modifiers;
                ka.down         = env.key_chord.down;
                ka.atomic_chord = env.key_chord.atomic;
                auto r = router.route_key(ka, env.session_id);
                out.status  = r.status();
                out.message = r.is_error() ? r.error().message : "";
                break;
            }
            case Type::InputReleaseAll: {
                auto r = router.route_release_all(env.session_id);
                out.status  = r.status();
                out.message = r.is_error() ? r.error().message : "";
                break;
            }
            case Type::ControlPause: {
                auto r = router.pause_session(env.session_id);
                out.status  = r.status();
                out.message = r.is_error() ? r.error().message : "";
                break;
            }
            case Type::ControlResume: {
                auto r = router.resume_session(env.session_id);
                out.status  = r.status();
                out.message = r.is_error() ? r.error().message : "";
                break;
            }
            case Type::ControlEmergencyStop: {
                std::string reason = env.emergency_stop_reason.empty()
                    ? "IPC control.emergency_stop requested"
                    : env.emergency_stop_reason;
                auto r = router.emergency_stop(reason);
                out.status  = r.status();
                out.message = r.is_error() ? r.error().message : reason;
                break;
            }
            case Type::Heartbeat: {
                out.status = platform::ResultStatus::SUCCESS;
                break;
            }
            case Type::HealthStatus: {
                std::ostringstream payload;
                payload << "{"
                        << "\"ok\":true"
                        << ",\"status\":\"SUCCESS\""
                        << ",\"backend\":\"" << protocol::json_escape(router.backend_name()) << "\""
                        << ",\"backend_ready\":" << (router.backend_ready() ? "true" : "false")
                        << ",\"session_state\":\"" << session_state_str(router.session_state()) << "\""
                        << ",\"enabled\":" << (router.is_enabled() ? "true" : "false")
                        << ",\"held_buttons\":" << router.held_buttons_count()
                        << ",\"held_keys\":" << router.held_keys_count()
                        << ",\"emergency_stop_reason\":\"" << protocol::json_escape(router.emergency_stop_reason()) << "\""
                        << "}";
                out.status              = platform::ResultStatus::SUCCESS;
                out.response_type       = "health.status";
                out.custom_payload_json = payload.str();
                break;
            }
            case Type::DisplayQuery: {
                out.status              = platform::ResultStatus::SUCCESS;
                out.response_type       = "display.info";
                out.custom_payload_json = build_displays_payload_json(router);
                break;
            }
            case Type::CursorQuery: {
                out.status              = platform::ResultStatus::SUCCESS;
                out.response_type       = "cursor.info";
                out.custom_payload_json = build_cursor_payload_json(router);
                break;
            }
            case Type::SessionShutdown: {
                // Treat shutdown as the single authoritative release operation.
                // Propagate a backend release failure instead of acknowledging a
                // successful shutdown while an OS key/button may remain held.
                auto released = router.on_disconnect(env.session_id);
                out.status = released.status();
                out.message = released.is_error()
                    ? ("Session shutdown released the session with an input-release error: "
                       + released.error().message)
                    : "Session shutdown acknowledged; session invalidated and inputs released";
                out.close_session = true;
                break;
            }
            default: {
                out.status  = platform::ResultStatus::INVALID_REQUEST;
                out.message = "Unsupported message type for dispatch";
                break;
            }
        }
        return out;
    };

    cbs.on_disconnect = [&router](const std::string& session_id) {
        router.on_disconnect(session_id);
    };

    cbs.on_watchdog_timeout = [&router](const std::string& session_id) {
        router.on_watchdog_timeout(session_id);
    };

    cbs.on_shutdown_requested = std::move(on_shutdown_requested);
    return cbs;
}

// ─────────────────────────────────────────────────────────────────────────────
// Constructors / Destructor
// ─────────────────────────────────────────────────────────────────────────────

IpcServer::IpcServer(IpcServerCallbacks callbacks, std::string custom_endpoint)
    : m_callbacks(std::move(callbacks))
    , m_endpoint(custom_endpoint.empty() ? default_endpoint() : std::move(custom_endpoint))
{}

IpcServer::IpcServer(
    InputRouter&          router,
    std::string           custom_endpoint,
    std::function<void()> on_shutdown_requested
)
    : m_callbacks(make_router_callbacks(router, std::move(on_shutdown_requested)))
    , m_bound_router(&router)
    , m_endpoint(custom_endpoint.empty() ? default_endpoint() : std::move(custom_endpoint))
{}

IpcServer::~IpcServer() {
    stop();
}

// ─────────────────────────────────────────────────────────────────────────────
// start()
// ─────────────────────────────────────────────────────────────────────────────

bool IpcServer::start() {
    if (m_running.load() || m_thread.joinable()) {
        std::cerr << "[IpcServer] Already running.\n";
        return false;
    }

#if defined(_WIN32)
    ScopedPipeSecurity security;
    if (!security.valid) {
        std::cerr << "[IpcServer] Security descriptor construction failed; refusing permissive pipe creation.\n";
        return false;
    }

    DWORD pipe_mode = PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT;
    #ifdef PIPE_REJECT_REMOTE_CLIENTS
    pipe_mode |= PIPE_REJECT_REMOTE_CLIENTS;
    #endif

    HANDLE pipe = CreateNamedPipeA(
        m_endpoint.c_str(),
        PIPE_ACCESS_DUPLEX | FILE_FLAG_FIRST_PIPE_INSTANCE,
        pipe_mode,
        1,            // max 1 active control session
        65536, 65536, // out/in buffer sizes
        POLL_INTERVAL_MS,
        &security.sa
    );
    if (pipe == INVALID_HANDLE_VALUE) {
        DWORD err = GetLastError();
        std::cerr << "[IpcServer] CreateNamedPipeA failed (error=" << err << ") for " << m_endpoint << "\n";
        return false;
    }
    m_listen_handle = pipe;
    m_owns_endpoint = true;
    std::cout << "[IpcServer] Secure duplex named pipe listening: " << m_endpoint << "\n";

#else // ── macOS / Linux: Private Unix-domain socket ───────────────────────────
    sockaddr_un addr{};
    if (m_endpoint.empty() || m_endpoint.size() >= sizeof(addr.sun_path)) {
        std::cerr << "[IpcServer] Unix socket path is empty or exceeds maximum length ("
                  << (sizeof(addr.sun_path) - 1) << "): " << m_endpoint << "\n";
        return false;
    }

    // Ensure parent directory exists (if using default runtime dir) and is safe
    auto slash = m_endpoint.find_last_of('/');
    if (slash != std::string::npos && slash > 0) {
        std::string parent = m_endpoint.substr(0, slash);
        if (parent.find("/glide-runtime-") != std::string::npos ||
            parent.find("/glide") != std::string::npos) {
            if (!ensure_secure_runtime_dir(parent, true)) {
                return false;
            }
        }
    }
    if (!validate_socket_parent_dir(m_endpoint)) {
        return false;
    }

    if (!cleanup_stale_socket_safely(m_endpoint)) {
        return false;
    }

    int fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        std::cerr << "[IpcServer] socket(AF_UNIX) failed: " << strerror(errno) << "\n";
        return false;
    }

    addr.sun_family = AF_UNIX;
    std::strncpy(addr.sun_path, m_endpoint.c_str(), sizeof(addr.sun_path) - 1);

    mode_t old_umask = ::umask(0077);
    int bind_rc = ::bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr));
    int bind_err = errno;
    ::umask(old_umask);

    if (bind_rc < 0) {
        std::cerr << "[IpcServer] Unix socket bind failed: " << strerror(bind_err) << "\n";
        ::close(fd);
        return false;
    }

    if (::chmod(m_endpoint.c_str(), 0600) != 0) {
        std::cerr << "[IpcServer] chmod(0600) failed: " << strerror(errno) << "\n";
        ::close(fd);
        ::unlink(m_endpoint.c_str());
        return false;
    }

    if (::listen(fd, 4) < 0) {
        std::cerr << "[IpcServer] Unix socket listen failed: " << strerror(errno) << "\n";
        ::close(fd);
        ::unlink(m_endpoint.c_str());
        return false;
    }

    m_listen_handle = reinterpret_cast<void*>(static_cast<intptr_t>(fd));
    m_owns_endpoint = true;
    std::cout << "[IpcServer] Unix socket listening: " << m_endpoint << "\n";
#endif

    m_running.store(true);
    try {
        m_thread = std::thread(&IpcServer::listen_loop, this);
    } catch (const std::exception& e) {
        std::cerr << "[IpcServer] Thread start failed: " << e.what() << "\n";
        stop();
        return false;
    }
    return true;
}

// ─────────────────────────────────────────────────────────────────────────────
// stop()
// ─────────────────────────────────────────────────────────────────────────────

void IpcServer::stop() {
    m_running.store(false);

#if defined(_WIN32)
    if (m_listen_handle) {
        HANDLE pipe = static_cast<HANDLE>(m_listen_handle);
        // Wake ConnectNamedPipe if blocked waiting for a client
        HANDLE wake = CreateFileA(
            m_endpoint.c_str(),
            GENERIC_READ | GENERIC_WRITE,
            0, nullptr, OPEN_EXISTING, 0, nullptr
        );
        if (wake != INVALID_HANDLE_VALUE) {
            CloseHandle(wake);
        }
        if (m_thread.joinable()) {
            m_thread.join();
        }
        CloseHandle(pipe);
        m_listen_handle = nullptr;
        m_active_client_handle.store(nullptr);
        m_owns_endpoint = false;
    } else if (m_thread.joinable()) {
        m_thread.join();
    }
#else
    if (void* active = m_active_client_handle.load()) {
        int active_fd = static_cast<int>(reinterpret_cast<intptr_t>(active));
        if (active_fd >= 0) {
            ::shutdown(active_fd, SHUT_RDWR);
        }
    }
    if (m_listen_handle) {
        int fd = static_cast<int>(reinterpret_cast<intptr_t>(m_listen_handle));
        ::shutdown(fd, SHUT_RDWR);
        ::close(fd);
        m_listen_handle = nullptr;
    }
    if (m_thread.joinable()) {
        m_thread.join();
    }
    m_active_client_handle.store(nullptr);
    if (m_owns_endpoint && !m_endpoint.empty()) {
        struct stat st{};
        if (::lstat(m_endpoint.c_str(), &st) == 0 && S_ISSOCK(st.st_mode) && st.st_uid == ::geteuid()) {
            ::unlink(m_endpoint.c_str());
        }
        m_owns_endpoint = false;
    }
#endif
}

// ─────────────────────────────────────────────────────────────────────────────
// Write helper (handles partial writes, EINTR, broken pipes, thread safety)
// ─────────────────────────────────────────────────────────────────────────────

bool IpcServer::send_raw(void* client_handle, const std::string& data) {
    if (!client_handle || data.empty()) return false;
    std::lock_guard<std::mutex> lock(m_write_mutex);

#if defined(_WIN32)
    HANDLE pipe = static_cast<HANDLE>(client_handle);
    const char* ptr = data.data();
    std::size_t remaining = data.size();
    while (remaining > 0) {
        DWORD chunk = static_cast<DWORD>(std::min<std::size_t>(remaining, 65536));
        DWORD written = 0;
        if (!WriteFile(pipe, ptr, chunk, &written, nullptr) || written == 0) {
            return false;
        }
        ptr       += written;
        remaining -= written;
    }
    return true;
#else
    int fd = static_cast<int>(reinterpret_cast<intptr_t>(client_handle));
    const char* ptr = data.data();
    std::size_t remaining = data.size();
    int flags = 0;
    #ifdef MSG_NOSIGNAL
    flags |= MSG_NOSIGNAL;
    #endif
    while (remaining > 0) {
        ssize_t n = ::send(fd, ptr, remaining, flags);
        if (n < 0) {
            if (errno == EINTR) continue;
            if (errno == EAGAIN || errno == EWOULDBLOCK) {
                fd_set wfds;
                FD_ZERO(&wfds);
                FD_SET(fd, &wfds);
                timeval tv{1, 0};
                if (::select(fd + 1, nullptr, &wfds, nullptr, &tv) <= 0) {
                    return false;
                }
                continue;
            }
            return false;
        }
        if (n == 0) return false;
        ptr       += static_cast<std::size_t>(n);
        remaining -= static_cast<std::size_t>(n);
    }
    return true;
#endif
}

bool IpcServer::should_suppress_ack() noexcept {
    if (m_drop_all_acks.load(std::memory_order_relaxed)) {
        return true;
    }
    int cur = m_drop_next_acks.load(std::memory_order_relaxed);
    while (cur > 0) {
        if (m_drop_next_acks.compare_exchange_weak(cur, cur - 1, std::memory_order_relaxed)) {
            return true;
        }
    }
    return false;
}

// ─────────────────────────────────────────────────────────────────────────────
// listen_loop()
// ─────────────────────────────────────────────────────────────────────────────

void IpcServer::listen_loop() {
    while (m_running.load()) {
        if (m_bound_router) {
            m_bound_router->poll_emergency_hotkey();
        }
#if defined(_WIN32)
        HANDLE pipe = static_cast<HANDLE>(m_listen_handle);
        if (!pipe || pipe == INVALID_HANDLE_VALUE) break;

        BOOL connected = ConnectNamedPipe(pipe, nullptr);
        if (!connected) {
            DWORD err = GetLastError();
            if (err != ERROR_PIPE_CONNECTED) {
                if (!m_running.load()) break;
                Sleep(20);
                continue;
            }
        }
        if (!m_running.load()) {
            DisconnectNamedPipe(pipe);
            break;
        }

        m_active_client_handle.store(pipe);

        char buf[4096];
        std::string acc;
        bool handshake_done = false;
        std::string session_id;
        int64_t last_seq = -1;
        int64_t last_hb_ms = now_ms();
        bool watchdog_fired = false;

        while (m_running.load()) {
            check_hand_hold();
            DWORD avail = 0;
            if (!PeekNamedPipe(pipe, nullptr, 0, nullptr, &avail, nullptr)) {
                break; // Client disconnected or broken pipe
            }
            if (avail > 0) {
                DWORD to_read = std::min<DWORD>(sizeof(buf), avail);
                DWORD bytes_read = 0;
                if (!ReadFile(pipe, buf, to_read, &bytes_read, nullptr) || bytes_read == 0) {
                    break;
                }
                if (!handle_client_data(buf, bytes_read, acc, handshake_done, session_id, last_seq, last_hb_ms, pipe)) {
                    break;
                }
            } else {
                if (m_bound_router) {
                    const auto hk = m_bound_router->poll_emergency_hotkey();
                    if (hk == platform::EmergencyHotkeyAction::EmergencyStop && handshake_done) {
                        send_raw(pipe, protocol::build_status_response_json(
                            session_id, last_seq >= 0 ? last_seq : 0, "control.emergency_stop",
                            platform::ResultStatus::EMERGENCY_STOPPED,
                            m_bound_router->emergency_stop_reason(), "\"session_state\":\"STOPPED\""
                        ));
                    }
                }
                const int64_t wd_ms = m_watchdog_timeout_ms.load();
                if (handshake_done && wd_ms > 0 && (now_ms() - last_hb_ms) > wd_ms) {
                    watchdog_fired = true;
                    if (m_callbacks.on_watchdog_timeout) {
                        m_callbacks.on_watchdog_timeout(session_id);
                    }
                    send_raw(pipe, protocol::build_status_response_json(
                        session_id, last_seq, "health.heartbeat",
                        platform::ResultStatus::TIMEOUT,
                        "Heartbeat watchdog timeout; held inputs released and session terminated"
                    ));
                    break;
                }
                Sleep(10);
            }
        }

        m_active_client_handle.store(nullptr);
        if (!watchdog_fired && m_callbacks.on_disconnect) {
            m_callbacks.on_disconnect(session_id);
        }
        // Do not call FlushFileBuffers here: on a named pipe it can block until
        // the client consumes every buffered byte. DisconnectNamedPipe safely
        // discards any unread data and keeps client disconnect/shutdown bounded.
        DisconnectNamedPipe(pipe);

#else // ── POSIX (Unix-domain socket) ─────────────────────────────────────────
        if (!m_listen_handle) break;
        int listen_fd = static_cast<int>(reinterpret_cast<intptr_t>(m_listen_handle));
        if (listen_fd < 0) break;

        fd_set rd;
        FD_ZERO(&rd);
        FD_SET(listen_fd, &rd);
        timeval tv{};
        tv.tv_sec  = 0;
        tv.tv_usec = POLL_INTERVAL_MS * 1000;
        int ready = ::select(listen_fd + 1, &rd, nullptr, nullptr, &tv);
        if (ready < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (ready == 0 || !m_running.load()) continue;

        int client_fd = ::accept(listen_fd, nullptr, nullptr);
        if (client_fd < 0) {
            if (errno == EINTR || errno == EAGAIN || errno == EWOULDBLOCK) continue;
            if (!m_running.load()) break;
            continue;
        }

        #ifdef SO_NOSIGPIPE
        int one = 1;
        ::setsockopt(client_fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
        #endif

        timeval rcv_tv{};
        rcv_tv.tv_sec  = 0;
        rcv_tv.tv_usec = POLL_INTERVAL_MS * 1000;
        ::setsockopt(client_fd, SOL_SOCKET, SO_RCVTIMEO, &rcv_tv, sizeof(rcv_tv));

        void* client_handle = reinterpret_cast<void*>(static_cast<intptr_t>(client_fd));
        m_active_client_handle.store(client_handle);

        char buf[4096];
        std::string acc;
        bool handshake_done = false;
        std::string session_id;
        int64_t last_seq = -1;
        int64_t last_hb_ms = now_ms();
        bool watchdog_fired = false;

        while (m_running.load()) {
            check_hand_hold();
            if (m_bound_router) {
                const auto hk = m_bound_router->poll_emergency_hotkey();
                if (hk == platform::EmergencyHotkeyAction::EmergencyStop && handshake_done) {
                    send_raw(client_handle, protocol::build_status_response_json(
                        session_id, last_seq >= 0 ? last_seq : 0, "control.emergency_stop",
                        platform::ResultStatus::EMERGENCY_STOPPED,
                        m_bound_router->emergency_stop_reason(), "\"session_state\":\"STOPPED\""
                    ));
                }
            }
            // Also check if a second client tried to connect while this session is active,
            // and reject it immediately so one active input session is strictly enforced.
            fd_set lrd;
            FD_ZERO(&lrd);
            FD_SET(listen_fd, &lrd);
            timeval zero_tv{0, 0};
            if (::select(listen_fd + 1, &lrd, nullptr, nullptr, &zero_tv) > 0) {
                int extra_fd = ::accept(listen_fd, nullptr, nullptr);
                if (extra_fd >= 0) {
                    void* extra_handle = reinterpret_cast<void*>(static_cast<intptr_t>(extra_fd));
                    std::string reject_msg = protocol::build_response_json(
                        "", 0, "session.reject",
                        "{\"ok\":false,\"status\":\"INVALID_SESSION\",\"error\":\"Another active input session is already connected\"}"
                    );
                    send_raw(extra_handle, reject_msg);
                    ::shutdown(extra_fd, SHUT_RDWR);
                    ::close(extra_fd);
                }
            }

            ssize_t n = ::recv(client_fd, buf, sizeof(buf), 0);
            if (n == 0) {
                break; // Peer closed connection cleanly
            }
            if (n < 0) {
                if (errno == EINTR) continue;
                if (errno == EAGAIN || errno == EWOULDBLOCK) {
                    const int64_t wd_ms = m_watchdog_timeout_ms.load();
                    if (handshake_done && wd_ms > 0 && (now_ms() - last_hb_ms) > wd_ms) {
                        watchdog_fired = true;
                        if (m_callbacks.on_watchdog_timeout) {
                            m_callbacks.on_watchdog_timeout(session_id);
                        }
                        send_raw(client_handle, protocol::build_status_response_json(
                            session_id, last_seq, "health.heartbeat",
                            platform::ResultStatus::TIMEOUT,
                            "Heartbeat watchdog timeout; held inputs released and session terminated"
                        ));
                        break;
                    }
                    continue;
                }
                break;
            }

            if (!handle_client_data(
                    buf, static_cast<std::size_t>(n), acc,
                    handshake_done, session_id, last_seq, last_hb_ms, client_handle)) {
                break;
            }

            const int64_t wd_ms = m_watchdog_timeout_ms.load();
            if (handshake_done && wd_ms > 0 && (now_ms() - last_hb_ms) > wd_ms) {
                watchdog_fired = true;
                if (m_callbacks.on_watchdog_timeout) {
                    m_callbacks.on_watchdog_timeout(session_id);
                }
                send_raw(client_handle, protocol::build_status_response_json(
                    session_id, last_seq, "health.heartbeat",
                    platform::ResultStatus::TIMEOUT,
                    "Heartbeat watchdog timeout; held inputs released and session terminated"
                ));
                break;
            }
        }

        m_active_client_handle.store(nullptr);
        if (!watchdog_fired && m_callbacks.on_disconnect) {
            m_callbacks.on_disconnect(session_id);
        }
        ::shutdown(client_fd, SHUT_RDWR);
        ::close(client_fd);
#endif
    }
    m_running.store(false);
}

// ─────────────────────────────────────────────────────────────────────────────
// Framing & Message Dispatch
// ─────────────────────────────────────────────────────────────────────────────

bool IpcServer::handle_client_data(
    const char*  buf,
    std::size_t  len,
    std::string& accumulator,
    bool&        handshake_done,
    std::string& session_id,
    int64_t&     last_seq,
    int64_t&     last_heartbeat_ms,
    void*        client_handle
) {
    accumulator.append(buf, len);

    std::size_t newline = std::string::npos;
    while ((newline = accumulator.find('\n')) != std::string::npos) {
        std::string line = accumulator.substr(0, newline);
        accumulator.erase(0, newline + 1);

        if (!line.empty() && line.back() == '\r') {
            line.pop_back();
        }
        if (line.empty()) {
            continue;
        }
        if (line.size() > MAX_MESSAGE_BYTES) {
            send_raw(client_handle, protocol::build_status_response_json(
                session_id, last_seq >= 0 ? last_seq : 0, "unknown",
                platform::ResultStatus::INVALID_REQUEST,
                "Message exceeds MAX_MESSAGE_BYTES limit; terminating connection"
            ));
            accumulator.clear();
            return false; // Disconnect peer on oversized message
        }

        if (!process_single_line(line, handshake_done, session_id, last_seq, last_heartbeat_ms, client_handle)) {
            return false;
        }
    }

    // Policy: if unframed data in accumulator exceeds MAX_MESSAGE_BYTES without a newline,
    // reject and disconnect the client immediately instead of clearing and continuing silently.
    if (accumulator.size() > MAX_MESSAGE_BYTES) {
        std::cerr << "[IpcServer] Client exceeded accumulator limit without newline — disconnecting.\n";
        send_raw(client_handle, protocol::build_status_response_json(
            session_id, last_seq >= 0 ? last_seq : 0, "unknown",
            platform::ResultStatus::INVALID_REQUEST,
            "Accumulator overflow (missing newline or oversized frame); disconnecting"
        ));
        accumulator.clear();
        return false;
    }

    return true;
}

void IpcServer::check_hand_hold() {
    if (!m_bridge || !m_bridge->hand_mode() || !m_bound_router || !m_hand_epoch) return;
    if (m_bridge->epoch() == m_hand_epoch) {
        if (now_ms() - m_last_frame_ms <= 450) return;
        m_bridge->pause();
    }
    if (m_bound_router->route_release_all("").is_error()) {
        m_bridge->pause();
        m_bound_router->emergency_stop("Hand release failed");
    }
    m_hand_epoch = 0;
}

bool IpcServer::process_single_line(
    const std::string& line,
    bool&              handshake_done,
    std::string&       session_id,
    int64_t&           last_seq,
    int64_t&           last_heartbeat_ms,
    void*              client_handle
) {
    auto parsed = protocol::parse_message(line);
    if (!parsed.ok) {
        std::cerr << "[IpcServer] Rejected malformed/invalid message: " << parsed.error << "\n";
        send_raw(client_handle, protocol::build_status_response_json(
            session_id,
            parsed.envelope.sequence >= 0 ? parsed.envelope.sequence : 0,
            protocol::message_type_str(parsed.envelope.type),
            parsed.status,
            parsed.error
        ));
        return true; // Do NOT advance last_seq on invalid message
    }

    const auto& env = parsed.envelope;

    // Legacy v0 GestureEvent path
    if (env.type == protocol::MessageType::GestureEvent) {
        if (!m_bridge && m_callbacks.on_gesture_event) {
            gesture::GestureEvent ev{};
            std::string err;
            if (parse_gesture_event_json(env.raw_json, ev, &err)) {
                last_heartbeat_ms = now_ms();
                m_callbacks.on_gesture_event(std::move(ev));
            }
        }
        return true;
    }

    // 1. Handshake gate: session.hello must be the first versioned command
    if (!handshake_done) {
        if (env.type != protocol::MessageType::SessionHello) {
            send_raw(client_handle, protocol::build_response_json(
                env.session_id,
                env.sequence,
                "session.reject",
                "{\"ok\":false,\"status\":\"INVALID_SESSION\",\"error\":\"Handshake (session.hello) required before commands\"}"
            ));
            return true; // Do NOT advance last_seq
        }

        DispatchOutcome hello_out;
        if (m_callbacks.on_session_hello) {
            hello_out = m_callbacks.on_session_hello(env);
        } else {
            hello_out.status        = platform::ResultStatus::SUCCESS;
            hello_out.response_type = "session.ready";
            hello_out.custom_payload_json =
                "{\"ok\":true,\"status\":\"SUCCESS\",\"protocol_version\":1,\"session_id\":\""
                + protocol::json_escape(env.session_id)
                + "\",\"backend\":\"Custom\",\"backend_ready\":true,\"session_state\":\"SESSION_READY_PAUSED\",\"paused\":true}";
        }

        if (hello_out.status != platform::ResultStatus::SUCCESS) {
            std::string reject_payload = hello_out.custom_payload_json.empty()
                ? ("{\"ok\":false,\"status\":\"" + std::string(platform::result_status_str(hello_out.status))
                   + "\",\"error\":\"" + protocol::json_escape(hello_out.message) + "\"}")
                : hello_out.custom_payload_json;
            send_raw(client_handle, protocol::build_response_json(
                env.session_id, env.sequence, "session.reject", reject_payload
            ));
            return false;
        }

        if (m_bridge) m_bridge->begin_session();
        handshake_done    = true;
        session_id        = env.session_id;
        last_seq          = env.sequence;
        last_heartbeat_ms = now_ms();

        // Send session.ready
        send_raw(client_handle, protocol::build_response_json(
            session_id, env.sequence, "session.ready", hello_out.custom_payload_json
        ));

        // Immediately send display.info if bound to a router
        if (m_bound_router) {
            send_raw(client_handle, protocol::build_response_json(
                session_id, env.sequence, "display.info", build_displays_payload_json(*m_bound_router)
            ));
        }

        return !hello_out.close_session;
    }

    // 2. Reject duplicate session.hello on an already-established connection
    if (env.type == protocol::MessageType::SessionHello) {
        send_raw(client_handle, protocol::build_status_response_json(
            session_id, env.sequence, "session.hello",
            platform::ResultStatus::INVALID_SESSION,
            "Session already established on this connection"
        ));
        return true; // Do not advance last_seq
    }

    // 3. Validate session_id ownership BEFORE checking/advancing sequence
    if (env.session_id != session_id) {
        send_raw(client_handle, protocol::build_status_response_json(
            session_id, env.sequence, protocol::message_type_str(env.type),
            platform::ResultStatus::INVALID_SESSION,
            "Session ID mismatch"
        ));
        return true; // Do not advance last_seq
    }

    // 4. Validate strict sequence monotonicity
    if (!protocol::check_sequence(env.sequence, last_seq)) {
        send_raw(client_handle, protocol::build_status_response_json(
            session_id, env.sequence, protocol::message_type_str(env.type),
            platform::ResultStatus::INVALID_REQUEST,
            "Duplicate or stale sequence number"
        ));
        return true;
    }

    last_heartbeat_ms = now_ms();

    // 5. Dispatch message and propagate structured outcome
    DispatchOutcome outcome;
    check_hand_hold();
    const auto epoch = m_bridge ? m_bridge->epoch() : 0;
    if (m_bridge && !m_bridge->allows(env)) {
        outcome.status = platform::ResultStatus::PERMISSION_DENIED;
        outcome.message = "Bridge control paused, stale or unsupported command";
    } else if (m_callbacks.on_message) {
        try {
            outcome = m_callbacks.on_message(env);
            if (m_bridge && m_bridge->hand_mode() && outcome.status == platform::ResultStatus::SUCCESS) {
                using Type = protocol::MessageType;
                if (env.type == Type::HealthStatus) m_last_frame_ms = now_ms();
                if (env.type == Type::ButtonSet && env.button_set.down) {
                    m_hand_epoch = epoch;
                    m_last_frame_ms = now_ms();
                }
                if (!m_bound_router->held_buttons_count()) m_hand_epoch = 0;
                check_hand_hold();
            }
            if (m_bridge && env.type == protocol::MessageType::HealthStatus
                    && !outcome.custom_payload_json.empty()) {
                outcome.custom_payload_json.insert(outcome.custom_payload_json.size() - 1,
                                                   m_bridge->health_fields());
            }
        } catch (const std::exception& e) {
            outcome.status  = platform::ResultStatus::INTERNAL_ERROR;
            outcome.message = std::string("Exception during dispatch: ") + e.what();
        }
    }

    // Optional fault-injection delay/drop for deterministic integration tests
    const int64_t delay_ms = m_response_delay_ms.load(std::memory_order_relaxed);
    if (delay_ms > 0 && env.type != protocol::MessageType::Heartbeat) {
        std::this_thread::sleep_for(std::chrono::milliseconds(delay_ms));
    }

    if (env.type != protocol::MessageType::Heartbeat && should_suppress_ack()) {
        return !outcome.close_session;
    }

    if (!outcome.custom_payload_json.empty() && !outcome.response_type.empty()) {
        send_raw(client_handle, protocol::build_response_json(
            session_id, env.sequence, outcome.response_type, outcome.custom_payload_json
        ));
    } else {
        std::string extra;
        if (m_bound_router) {
            extra = "\"session_state\":\"" + std::string(session_state_str(m_bound_router->session_state())) + "\"";
        }
        send_raw(client_handle, protocol::build_status_response_json(
            session_id,
            env.sequence,
            protocol::message_type_str(env.type),
            outcome.status,
            outcome.message,
            extra
        ));
    }

    if (env.type == protocol::MessageType::SessionShutdown) {
        // Stop accepting new IPC sessions as soon as the shutdown acknowledgement
        // has been written. The active listener loop will finish this client,
        // release its handle, and exit before the owning process joins it.
        m_running.store(false);
        if (m_callbacks.on_shutdown_requested) {
            m_callbacks.on_shutdown_requested();
        }
    }

    return !outcome.close_session;
}

int64_t IpcServer::now_ms() noexcept {
    using namespace std::chrono;
    return duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count();
}

} // namespace pipeline
} // namespace gestureflow
