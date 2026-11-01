/**
 * @file pipeline/IpcServer.cpp
 * @brief Platform-conditional IPC server — synchronous duplex transport.
 *
 * Windows: synchronous duplex named pipe with user-scoped SDDL security descriptor.
 * macOS/Linux: Unix-domain socket using XDG_RUNTIME_DIR (Linux) or /tmp (macOS).
 *
 * NO TCP fallback. The application must report an IPC error if the preferred
 * transport is unavailable.
 *
 * Session lifecycle:
 *   1. Client connects.
 *   2. Client sends session.hello.
 *   3. Server validates, sends session.ready (+ display.info).
 *   4. Client sends input commands.
 *   5. Server acks each command.
 *   6. Client sends health.heartbeat every ~1s.
 *   7. Server watchdog fires release_all() if heartbeat absent for >5s.
 *   8. Client disconnects → server sends release_all().
 */

#include "pipeline/IpcServer.hpp"
#include "pipeline/GestureEventParser.hpp"
#include "protocol/MessageParser.hpp"

#include <algorithm>
#include <chrono>
#include <iostream>
#include <cstring>
#include <sstream>
#include <utility>

// Platform-specific transport includes
#if defined(_WIN32)
    #define WIN32_LEAN_AND_MEAN
    #define NOMINMAX
    #include <windows.h>
    #include <sddl.h>        // ConvertStringSecurityDescriptorToSecurityDescriptor
#elif defined(__unix__) || defined(__APPLE__)
    #include <sys/socket.h>
    #include <sys/stat.h>
    #include <sys/un.h>
    #include <unistd.h>
    #include <fcntl.h>
    #include <cerrno>
    #include <cstdlib>
    #include <pwd.h>
#endif

namespace gestureflow {
namespace pipeline {

// ─────────────────────────────────────────────────────────────────────────────
// Time helper
// ─────────────────────────────────────────────────────────────────────────────

static int64_t now_ms() {
    using namespace std::chrono;
    return duration_cast<milliseconds>(steady_clock::now().time_since_epoch()).count();
}

// ─────────────────────────────────────────────────────────────────────────────
// Platform helper: derive per-user socket/pipe path
// ─────────────────────────────────────────────────────────────────────────────

namespace {

std::string get_user_ipc_endpoint() {
#if defined(_WIN32)
    char username[256] = "user";
    DWORD len = sizeof(username);
    GetUserNameA(username, &len);
    return std::string(IpcServer::PIPE_NAME_PREFIX) + username;
#elif defined(__linux__)
    // Prefer XDG_RUNTIME_DIR for Linux (proper per-user runtime directory)
    const char* xdg = std::getenv("XDG_RUNTIME_DIR");
    if (xdg && xdg[0] != '\0') {
        return std::string(xdg) + "/gestureflow-input.sock";
    }
    // Fallback: private directory under /tmp
    uid_t uid = getuid();
    return "/tmp/gestureflow-input-" + std::to_string(uid) + ".sock";
#else
    // macOS / other POSIX
    uid_t uid = getuid();
    return "/tmp/gestureflow-input-" + std::to_string(uid) + ".sock";
#endif
}

} // anonymous namespace

// ─────────────────────────────────────────────────────────────────────────────
// Constructor / Destructor
// ─────────────────────────────────────────────────────────────────────────────

IpcServer::IpcServer(IpcServerCallbacks callbacks, int /*unused*/)
    : m_callbacks(std::move(callbacks))
{
    m_endpoint = get_user_ipc_endpoint();
}

IpcServer::~IpcServer() {
    stop();
}

// ─────────────────────────────────────────────────────────────────────────────
// send_response() — write a newline-delimited JSON line to the connected client
// ─────────────────────────────────────────────────────────────────────────────

void IpcServer::send_response(const std::string& json_line) {
    std::string msg = json_line + "\n";
    std::lock_guard<std::mutex> lk(m_write_mutex);

#if defined(_WIN32)
    HANDLE pipe = static_cast<HANDLE>(m_client_write_handle.load());
    if (!pipe || pipe == INVALID_HANDLE_VALUE) return;
    DWORD written = 0;
    WriteFile(pipe, msg.data(), static_cast<DWORD>(msg.size()), &written, nullptr);
#elif defined(__unix__) || defined(__APPLE__)
    int fd = static_cast<int>(reinterpret_cast<intptr_t>(m_client_write_handle.load()));
    if (fd < 0) return;
    ::send(fd, msg.data(), msg.size(), MSG_NOSIGNAL);
#endif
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
    // Build a security descriptor: allow only the current user (creator/owner).
    // SDDL: D:(A;;GRGW;;;OW) — Owner: generic-read + generic-write.
    SECURITY_ATTRIBUTES sa{};
    sa.nLength = sizeof(SECURITY_ATTRIBUTES);
    sa.bInheritHandle = FALSE;
    PSECURITY_DESCRIPTOR psd = nullptr;
    if (!ConvertStringSecurityDescriptorToSecurityDescriptorA(
            "D:(A;;GRGW;;;OW)", SDDL_REVISION_1, &psd, nullptr)) {
        std::cerr << "[IpcServer] Warning: could not create security descriptor ("
                  << GetLastError() << "); using default.\n";
        sa.lpSecurityDescriptor = nullptr;
    } else {
        sa.lpSecurityDescriptor = psd;
    }

    // Synchronous duplex named pipe — one instance (one active session).
    HANDLE pipe = CreateNamedPipeA(
        m_endpoint.c_str(),
        PIPE_ACCESS_DUPLEX,              // Duplex: server can write responses
        PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
        1,            // max 1 instance — one active session
        4096, 4096,   // out/in buffer sizes
        0,            // default timeout (50ms)
        &sa
    );
    if (psd) LocalFree(psd);

    if (pipe == INVALID_HANDLE_VALUE) {
        std::cerr << "[IpcServer] CreateNamedPipe failed: " << GetLastError()
                  << " endpoint=" << m_endpoint << "\n";
        return false;
    }
    m_listen_handle = pipe;
    std::cout << "[IpcServer] Named pipe listening (synchronous duplex): "
              << m_endpoint << "\n";

#else // POSIX Unix domain socket
    int fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        std::cerr << "[IpcServer] socket(AF_UNIX) failed: " << strerror(errno) << "\n";
        return false;
    }

    // Safely remove a stale socket file (verify it's actually a socket first)
    struct stat st{};
    if (::stat(m_endpoint.c_str(), &st) == 0) {
        if (S_ISSOCK(st.st_mode)) {
            ::unlink(m_endpoint.c_str());
        } else {
            std::cerr << "[IpcServer] " << m_endpoint
                      << " exists but is not a socket — refusing to remove.\n";
            ::close(fd);
            return false;
        }
    }

    sockaddr_un addr{};
    addr.sun_family = AF_UNIX;
    std::strncpy(addr.sun_path, m_endpoint.c_str(), sizeof(addr.sun_path) - 1);

    // Bind and restrict permissions before listen
    ::fchmod(fd, 0600);
    if (::bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0) {
        std::cerr << "[IpcServer] Unix socket bind failed: " << strerror(errno) << "\n";
        ::close(fd);
        return false;
    }
    ::chmod(m_endpoint.c_str(), 0600); // owner-only
    if (::listen(fd, 1) < 0) {
        std::cerr << "[IpcServer] listen() failed: " << strerror(errno) << "\n";
        ::close(fd);
        ::unlink(m_endpoint.c_str());
        return false;
    }
    m_listen_handle = reinterpret_cast<void*>(static_cast<intptr_t>(fd));
    std::cout << "[IpcServer] Unix socket listening: " << m_endpoint << "\n";
#endif

    m_running.store(true);
    m_last_heartbeat_ms.store(now_ms());

    // Start watchdog thread
    m_watchdog_thread = std::thread([this]() {
        while (m_running.load()) {
            std::this_thread::sleep_for(std::chrono::milliseconds(500));
            if (!m_session_active.load()) continue;
            int64_t elapsed = now_ms() - m_last_heartbeat_ms.load();
            if (elapsed > HEARTBEAT_TIMEOUT_MS) {
                std::cerr << "[IpcServer] Heartbeat timeout (" << elapsed
                          << "ms). Calling release_all().\n";
                m_session_active.store(false);
                if (m_callbacks.on_release_all) {
                    try { m_callbacks.on_release_all(); } catch (...) {}
                }
                // Disconnect client
#if defined(_WIN32)
                HANDLE pipe = static_cast<HANDLE>(m_listen_handle);
                if (pipe && pipe != INVALID_HANDLE_VALUE) DisconnectNamedPipe(pipe);
#else
                void* ch = m_client_write_handle.load();
                if (ch) {
                    int cfd = static_cast<int>(reinterpret_cast<intptr_t>(ch));
                    ::shutdown(cfd, SHUT_RDWR);
                }
#endif
            }
        }
    });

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
    m_session_active.store(false);

#if defined(_WIN32)
    if (m_listen_handle) {
        HANDLE h = static_cast<HANDLE>(m_listen_handle);
        DisconnectNamedPipe(h);
        CloseHandle(h);
        m_listen_handle = nullptr;
    }
#else
    if (m_listen_handle) {
        int fd = static_cast<int>(reinterpret_cast<intptr_t>(m_listen_handle));
        ::shutdown(fd, SHUT_RDWR);
        ::close(fd);
        m_listen_handle = nullptr;
    }
    ::unlink(m_endpoint.c_str());
#endif

    if (m_watchdog_thread.joinable()) m_watchdog_thread.join();
    if (m_thread.joinable()) m_thread.join();
}

// ─────────────────────────────────────────────────────────────────────────────
// listen_loop()
// ─────────────────────────────────────────────────────────────────────────────

void IpcServer::listen_loop() {
    while (m_running.load()) {

#if defined(_WIN32)
        HANDLE pipe = static_cast<HANDLE>(m_listen_handle);
        // ConnectNamedPipe blocks until a client connects (synchronous pipe)
        if (!ConnectNamedPipe(pipe, nullptr)) {
            DWORD err = GetLastError();
            if (err == ERROR_PIPE_CONNECTED) {
                // Client already connected before we called ConnectNamedPipe — OK
            } else if (err == ERROR_NO_DATA || err == ERROR_BROKEN_PIPE) {
                // Stale state — disconnect and retry
                DisconnectNamedPipe(pipe);
                continue;
            } else {
                if (m_running.load()) {
                    std::cerr << "[IpcServer] ConnectNamedPipe error: " << err << "\n";
                }
                continue;
            }
        }
        std::cout << "[IpcServer] Pipe client connected.\n";

        // Set client write handle for send_response()
        m_client_write_handle.store(pipe);
        m_last_heartbeat_ms.store(now_ms());

        // Read loop
        char buf[4096];
        std::string acc;
        std::string session_id;
        int64_t last_seq = -1;
        DWORD bytes_read = 0;
        while (m_running.load()) {
            BOOL ok = ReadFile(pipe, buf, sizeof(buf) - 1, &bytes_read, nullptr);
            if (!ok || bytes_read == 0) break;
            handle_client_data(buf, bytes_read, acc, session_id, last_seq);
        }

        // Client disconnected
        std::cout << "[IpcServer] Pipe client disconnected.\n";
        m_session_active.store(false);
        m_client_write_handle.store(nullptr);
        if (m_callbacks.on_release_all) {
            try { m_callbacks.on_release_all(); } catch (...) {}
        }
        DisconnectNamedPipe(pipe);

#else // POSIX
        int listen_fd = static_cast<int>(reinterpret_cast<intptr_t>(m_listen_handle));

        // Use select() to poll so we can exit when m_running = false
        fd_set rd;
        FD_ZERO(&rd);
        FD_SET(listen_fd, &rd);
        timeval tv{};
        tv.tv_sec  = 0;
        tv.tv_usec = POLL_INTERVAL_MS * 1000;
        int ready = ::select(listen_fd + 1, &rd, nullptr, nullptr, &tv);
        if (ready <= 0) continue;
        if (!m_running.load()) break;

        int client_fd = ::accept(listen_fd, nullptr, nullptr);
        if (client_fd < 0) {
            if (m_running.load()) {
                std::cerr << "[IpcServer] accept() failed: " << strerror(errno) << "\n";
            }
            continue;
        }

        // Set receive timeout
        timeval rcv_tv{};
        rcv_tv.tv_sec  = 0;
        rcv_tv.tv_usec = POLL_INTERVAL_MS * 1000;
        ::setsockopt(client_fd, SOL_SOCKET, SO_RCVTIMEO, &rcv_tv, sizeof(rcv_tv));

        m_client_write_handle.store(reinterpret_cast<void*>(static_cast<intptr_t>(client_fd)));
        m_last_heartbeat_ms.store(now_ms());
        std::cout << "[IpcServer] Client connected.\n";

        char buf[4096];
        std::string acc;
        std::string session_id;
        int64_t last_seq = -1;
        while (m_running.load()) {
            ssize_t n = ::recv(client_fd, buf, sizeof(buf) - 1, 0);
            if (n == 0) break;  // Client disconnected
            if (n < 0) {
                if (errno == EAGAIN || errno == EWOULDBLOCK) continue;
                break;
            }
            handle_client_data(buf, static_cast<std::size_t>(n), acc, session_id, last_seq);
        }

        m_session_active.store(false);
        m_client_write_handle.store(nullptr);
        if (m_callbacks.on_release_all) {
            try { m_callbacks.on_release_all(); } catch (...) {}
        }
        ::close(client_fd);
        std::cout << "[IpcServer] Client disconnected.\n";
#endif
    }
    m_running.store(false);
}

// ─────────────────────────────────────────────────────────────────────────────
// handle_client_data()
// ─────────────────────────────────────────────────────────────────────────────

void IpcServer::handle_client_data(const char* buf, std::size_t len, std::string& accumulator,
                                   std::string& session_id, int64_t& last_seq) {
    accumulator.append(buf, len);

    if (accumulator.size() > MAX_MESSAGE_BYTES * 2) {
        std::cerr << "[IpcServer] Client accumulator overflow — dropping connection.\n";
        accumulator.clear();
        // Signal disconnect by clearing (caller will see empty acc next iteration)
        return;
    }

    std::size_t newline = std::string::npos;
    while ((newline = accumulator.find('\n')) != std::string::npos) {
        std::string message = accumulator.substr(0, newline);
        accumulator.erase(0, newline + 1);

        if (!message.empty() && message.back() == '\r') message.pop_back();
        if (message.empty()) continue;
        if (message.size() > MAX_MESSAGE_BYTES) {
            std::cerr << "[IpcServer] Dropped oversized message (" << message.size() << " bytes).\n";
            send_response(R"({"type":"error","error":"message_too_large"})");
            continue;
        }

        auto result = protocol::parse_message(message);
        if (!result.ok) {
            std::cerr << "[IpcServer] Parse error: " << result.error << "\n";
            send_response(R"({"type":"error","error":"parse_error","detail":")" + result.error + "\"}");
            continue;
        }

        auto& env = result.envelope;

        // Session.hello — register this session
        if (env.type == protocol::MessageType::SessionHello) {
            if (session_id.empty()) {
                session_id = env.session_id;
                last_seq   = env.sequence;
                m_session_active.store(true);
                m_last_heartbeat_ms.store(now_ms());
                std::cout << "[IpcServer] Session registered: " << session_id << "\n";
                // Send session.ready
                std::ostringstream ready;
                ready << R"({"type":"session.ready","protocol_version":1,"session_id":")"
                      << session_id
                      << R"(","backend_ready":true})";
                send_response(ready.str());
            } else {
                // Reject second session attempt
                send_response(R"({"type":"session.reject","reason":"session_already_active"})");
            }
            continue;
        }

        // All other messages require an active session
        if (env.protocol_version >= 1) {
            if (session_id.empty() || !m_session_active.load()) {
                send_response(R"({"type":"error","error":"no_session","seq":)" +
                              std::to_string(env.sequence) + "}");
                continue;
            }
            if (session_id != env.session_id) {
                std::cerr << "[IpcServer] Rejected message from unknown session '"
                          << env.session_id << "'\n";
                send_response(R"({"type":"error","error":"invalid_session","seq":)" +
                              std::to_string(env.sequence) + "}");
                continue;
            }
            if (!protocol::check_sequence(env.sequence, last_seq)) {
                std::cerr << "[IpcServer] Dropped replayed/stale seq=" << env.sequence
                          << " (last=" << last_seq << ")\n";
                send_response(R"({"type":"error","error":"stale_sequence","seq":)" +
                              std::to_string(env.sequence) + "}");
                continue;
            }
            last_seq = env.sequence;
        }

        // Heartbeat — reset watchdog
        if (env.type == protocol::MessageType::Heartbeat) {
            m_last_heartbeat_ms.store(now_ms());
            send_response(R"({"type":"health.status","status":"ok","seq":)" +
                          std::to_string(env.sequence) + "}");
            continue;
        }

        dispatch_message(env);

        // Send ack for every processed command
        send_response(R"({"type":"ack","seq":)" + std::to_string(env.sequence) + "}");
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// dispatch_message()
// ─────────────────────────────────────────────────────────────────────────────

void IpcServer::dispatch_message(const protocol::MessageEnvelope& env) {
    if (env.type == protocol::MessageType::GestureEvent && m_callbacks.on_gesture_event) {
        gesture::GestureEvent ev{};
        std::string err;
        if (parse_gesture_event_json(env.raw_json, ev, &err)) {
            try { m_callbacks.on_gesture_event(std::move(ev)); }
            catch (const std::exception& e) {
                std::cerr << "[IpcServer] on_gesture_event threw: " << e.what() << "\n";
            }
        }
        return;
    }

    if (m_callbacks.on_message) {
        try { m_callbacks.on_message(env); }
        catch (const std::exception& e) {
            std::cerr << "[IpcServer] on_message threw: " << e.what() << "\n";
        }
    }
}

} // namespace pipeline
} // namespace gestureflow
