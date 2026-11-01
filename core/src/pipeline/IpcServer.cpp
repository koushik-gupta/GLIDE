/**
 * @file pipeline/IpcServer.cpp
 * @brief Platform-conditional IPC server implementation.
 *
 * Implements two transport paths:
 *   1. Named pipe (Windows) / Unix-domain socket (macOS/Linux) — primary.
 *   2. Legacy TCP fallback for backwards compatibility.
 *
 * OS-specific socket/pipe code is in separate conditionally-compiled
 * sections. The message parsing and dispatch logic is shared.
 */

#include "pipeline/IpcServer.hpp"
#include "pipeline/GestureEventParser.hpp"
#include "protocol/MessageParser.hpp"

#include <algorithm>
#include <iostream>
#include <cstring>
#include <utility>

// ─── Platform-specific transport includes ────────────────────────────────────
#if defined(_WIN32)
    #define WIN32_LEAN_AND_MEAN
    #define NOMINMAX
    #include <windows.h>
    // Winsock for legacy TCP fallback
    #include <winsock2.h>
    #include <ws2tcpip.h>
#elif defined(__unix__) || defined(__APPLE__)
    #include <sys/socket.h>
    #include <sys/stat.h>  // chmod for private Unix-domain socket permissions
    #include <sys/un.h>
    #include <netinet/in.h>
    #include <arpa/inet.h>
    #include <unistd.h>
    #include <fcntl.h>
    #include <cerrno>
    #include <cstdlib>
    #include <pwd.h>
#endif

namespace gestureflow {
namespace pipeline {

// ─────────────────────────────────────────────────────────────────────────────
// Platform helper: derive per-user socket/pipe path
// ─────────────────────────────────────────────────────────────────────────────

namespace {

std::string get_user_ipc_endpoint() {
#if defined(_WIN32)
    // Named pipe: \\.\pipe\gestureflow-input-<username>
    char username[256] = "user";
    DWORD len = sizeof(username);
    GetUserNameA(username, &len);
    return std::string(IpcServer::PIPE_NAME_PREFIX) + username;
#else
    // Unix socket: /tmp/gestureflow-input-<uid>
    uid_t uid = getuid();
    return std::string(IpcServer::UNIX_SOCKET_PREFIX) + std::to_string(uid) + ".sock";
#endif
}

} // anonymous namespace

// ─────────────────────────────────────────────────────────────────────────────
// Constructor / Destructor
// ─────────────────────────────────────────────────────────────────────────────

IpcServer::IpcServer(IpcServerCallbacks callbacks, bool use_legacy_tcp, int tcp_port)
    : m_callbacks(std::move(callbacks))
    , m_use_legacy_tcp(use_legacy_tcp)
    , m_tcp_port(tcp_port)
{
    m_endpoint = get_user_ipc_endpoint();
}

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

    // ── Windows primary: Named Pipe ───────────────────────────────────────────
#if defined(_WIN32)
    if (!m_use_legacy_tcp) {
        HANDLE pipe = CreateNamedPipeA(
            m_endpoint.c_str(),
            PIPE_ACCESS_INBOUND | FILE_FLAG_OVERLAPPED,
            PIPE_TYPE_BYTE | PIPE_READMODE_BYTE | PIPE_WAIT,
            1,           // max instances (one active control session)
            4096, 4096,  // out/in buffer
            0,
            nullptr
        );
        if (pipe == INVALID_HANDLE_VALUE) {
            DWORD err = GetLastError();
            std::cerr << "[IpcServer] CreateNamedPipe failed: " << err
                      << ". Falling back to TCP.\n";
            m_use_legacy_tcp = true;
        } else {
            m_listen_handle = pipe;
            std::cout << "[IpcServer] Named pipe listening: " << m_endpoint << "\n";
        }
    }

    // Windows legacy TCP fallback
    if (m_use_legacy_tcp) {
        WSADATA wsa{};
        if (WSAStartup(MAKEWORD(2, 2), &wsa) != 0) {
            std::cerr << "[IpcServer] WSAStartup failed.\n";
            return false;
        }
        SOCKET sock = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
        if (sock == INVALID_SOCKET) {
            std::cerr << "[IpcServer] socket() failed: " << WSAGetLastError() << "\n";
            WSACleanup();
            return false;
        }
        sockaddr_in addr{};
        addr.sin_family = AF_INET;
        addr.sin_port   = htons(static_cast<u_short>(m_tcp_port));
        InetPtonA(AF_INET, "127.0.0.1", &addr.sin_addr);
        if (bind(sock, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == SOCKET_ERROR
            || listen(sock, 1) == SOCKET_ERROR) {
            std::cerr << "[IpcServer] TCP bind/listen failed: " << WSAGetLastError() << "\n";
            closesocket(sock);
            WSACleanup();
            return false;
        }
        m_listen_handle = reinterpret_cast<void*>(static_cast<uintptr_t>(sock));
        m_endpoint = "tcp://127.0.0.1:" + std::to_string(m_tcp_port);
        std::cout << "[IpcServer] TCP listening: " << m_endpoint << "\n";
    }

#else // ── macOS / Linux: Unix-domain socket ───────────────────────────────────
    int fd = -1;
    if (!m_use_legacy_tcp) {
        fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
        if (fd < 0) {
            std::cerr << "[IpcServer] socket(AF_UNIX) failed: " << strerror(errno)
                      << ". Falling back to TCP.\n";
            m_use_legacy_tcp = true;
        } else {
            ::unlink(m_endpoint.c_str());  // Remove stale socket
            sockaddr_un addr{};
            addr.sun_family = AF_UNIX;
            std::strncpy(addr.sun_path, m_endpoint.c_str(), sizeof(addr.sun_path) - 1);
            if (::bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0
                || ::listen(fd, 1) < 0) {
                std::cerr << "[IpcServer] Unix socket bind/listen failed: " << strerror(errno)
                          << ". Falling back to TCP.\n";
                ::close(fd);
                fd = -1;
                m_use_legacy_tcp = true;
            } else {
                // Private permissions: only owner can connect
                ::chmod(m_endpoint.c_str(), 0600);
                m_listen_handle = reinterpret_cast<void*>(static_cast<intptr_t>(fd));
                std::cout << "[IpcServer] Unix socket listening: " << m_endpoint << "\n";
            }
        }
    }

    if (m_use_legacy_tcp) {
        // POSIX TCP fallback
        fd = ::socket(AF_INET, SOCK_STREAM, 0);
        if (fd < 0) {
            std::cerr << "[IpcServer] TCP socket() failed: " << strerror(errno) << "\n";
            return false;
        }
        int opt = 1;
        ::setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));
        sockaddr_in addr{};
        addr.sin_family      = AF_INET;
        addr.sin_port        = htons(static_cast<uint16_t>(m_tcp_port));
        addr.sin_addr.s_addr = ::inet_addr("127.0.0.1");
        if (::bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) < 0
            || ::listen(fd, 1) < 0) {
            std::cerr << "[IpcServer] TCP bind/listen failed: " << strerror(errno) << "\n";
            ::close(fd);
            return false;
        }
        m_listen_handle = reinterpret_cast<void*>(static_cast<intptr_t>(fd));
        m_endpoint = "tcp://127.0.0.1:" + std::to_string(m_tcp_port);
        std::cout << "[IpcServer] TCP listening: " << m_endpoint << "\n";
    }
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

    // Interrupt the accept() call by closing the listen socket/pipe
#if defined(_WIN32)
    if (m_listen_handle) {
        if (m_use_legacy_tcp) {
            SOCKET s = static_cast<SOCKET>(reinterpret_cast<uintptr_t>(m_listen_handle));
            closesocket(s);
            WSACleanup();
        } else {
            CloseHandle(static_cast<HANDLE>(m_listen_handle));
        }
        m_listen_handle = nullptr;
    }
#else
    if (m_listen_handle) {
        int fd = static_cast<int>(reinterpret_cast<intptr_t>(m_listen_handle));
        ::close(fd);
        m_listen_handle = nullptr;
    }
    if (!m_use_legacy_tcp) {
        ::unlink(m_endpoint.c_str());
    }
#endif

    if (m_thread.joinable()) m_thread.join();
}

// ─────────────────────────────────────────────────────────────────────────────
// listen_loop()
// ─────────────────────────────────────────────────────────────────────────────

void IpcServer::listen_loop() {
    while (m_running.load()) {

#if defined(_WIN32)
        if (!m_use_legacy_tcp) {
            // Named pipe — wait for a client connection
            HANDLE pipe = static_cast<HANDLE>(m_listen_handle);
            if (!ConnectNamedPipe(pipe, nullptr)) {
                DWORD err = GetLastError();
                if (err != ERROR_PIPE_CONNECTED && m_running.load()) {
                    std::cerr << "[IpcServer] ConnectNamedPipe failed: " << err << "\n";
                }
                if (!m_running.load()) break;
                continue;
            }
            std::cout << "[IpcServer] Pipe client connected.\n";

            // Read loop
            char buf[4096];
            std::string acc;
            std::string session_id;
            int64_t last_seq = -1;
            DWORD bytes_read = 0;
            while (m_running.load()) {
                BOOL ok = ReadFile(pipe, buf, sizeof(buf), &bytes_read, nullptr);
                if (!ok || bytes_read == 0) break;
                handle_client_data(buf, bytes_read, acc, session_id, last_seq);
            }
            std::cout << "[IpcServer] Pipe client disconnected.\n";
            DisconnectNamedPipe(pipe);

        } else {
            // TCP fallback
            SOCKET listen_sock = static_cast<SOCKET>(reinterpret_cast<uintptr_t>(m_listen_handle));
            fd_set rd; FD_ZERO(&rd); FD_SET(listen_sock, &rd);
            timeval tv{}; tv.tv_sec = 0; tv.tv_usec = POLL_INTERVAL_MS * 1000;
            int ready = select(0, &rd, nullptr, nullptr, &tv);
            if (ready <= 0) continue;
            if (!m_running.load()) break;
            SOCKET client = accept(listen_sock, nullptr, nullptr);
            if (client == INVALID_SOCKET) continue;
            const DWORD rcv_timeout = POLL_INTERVAL_MS;
            setsockopt(client, SOL_SOCKET, SO_RCVTIMEO,
                       reinterpret_cast<const char*>(&rcv_timeout), sizeof(rcv_timeout));
            std::cout << "[IpcServer] TCP client connected.\n";
            char buf[4096];
            std::string acc;
            std::string session_id;
            int64_t last_seq = -1;
            while (m_running.load()) {
                int n = recv(client, buf, sizeof(buf), 0);
                if (n <= 0) break;
                handle_client_data(buf, static_cast<std::size_t>(n), acc, session_id, last_seq);
            }
            closesocket(client);
            std::cout << "[IpcServer] TCP client disconnected.\n";
        }

#else // ── POSIX (Unix socket or TCP) ─────────────────────────────────────────
        int listen_fd = static_cast<int>(reinterpret_cast<intptr_t>(m_listen_handle));
        // Poll with select so we can exit on m_running = false
        fd_set rd; FD_ZERO(&rd); FD_SET(listen_fd, &rd);
        timeval tv{}; tv.tv_sec = 0; tv.tv_usec = POLL_INTERVAL_MS * 1000;
        int ready = ::select(listen_fd + 1, &rd, nullptr, nullptr, &tv);
        if (ready <= 0) continue;
        if (!m_running.load()) break;

        int client_fd = ::accept(listen_fd, nullptr, nullptr);
        if (client_fd < 0) {
            if (m_running.load()) std::cerr << "[IpcServer] accept() failed: " << strerror(errno) << "\n";
            continue;
        }
        // Set receive timeout
        timeval rcv_tv{}; rcv_tv.tv_sec = 0; rcv_tv.tv_usec = POLL_INTERVAL_MS * 1000;
        ::setsockopt(client_fd, SOL_SOCKET, SO_RCVTIMEO, &rcv_tv, sizeof(rcv_tv));
        std::cout << "[IpcServer] Client connected.\n";

        char buf[4096];
        std::string acc;
        std::string session_id;
        int64_t last_seq = -1;
        while (m_running.load()) {
            ssize_t n = ::recv(client_fd, buf, sizeof(buf), 0);
            if (n == 0) break;
            if (n < 0) {
                if (errno == EAGAIN || errno == EWOULDBLOCK) continue;
                break;
            }
            handle_client_data(buf, static_cast<std::size_t>(n), acc, session_id, last_seq);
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

    if (accumulator.size() > MAX_MESSAGE_BYTES) {
        std::cerr << "[IpcServer] Client exceeded message limit — disconnecting.\n";
        accumulator.clear();
        return;
    }

    std::size_t newline = std::string::npos;
    while ((newline = accumulator.find('\n')) != std::string::npos) {
        std::string message = accumulator.substr(0, newline);
        accumulator.erase(0, newline + 1);

        if (!message.empty() && message.back() == '\r') message.pop_back();
        if (message.empty()) continue;
        if (message.size() > MAX_MESSAGE_BYTES) {
            std::cerr << "[IpcServer] Dropped oversized message.\n";
            continue;
        }

        auto result = protocol::parse_message(message);
        if (!result.ok) {
            std::cerr << "[IpcServer] Dropped invalid message: " << result.error << "\n";
            continue;
        }

        auto& env = result.envelope;

        // Validate sequence (skip for legacy messages)
        if (env.protocol_version >= 1) {
            if (!protocol::check_sequence(env.sequence, last_seq)) {
                std::cerr << "[IpcServer] Dropped replayed/stale message seq=" << env.sequence
                          << " (last=" << last_seq << ")\n";
                continue;
            }
            // Single active session enforcement
            if (session_id.empty()) {
                session_id = env.session_id;
            } else if (session_id != env.session_id) {
                std::cerr << "[IpcServer] Rejected message from unknown session '"
                          << env.session_id << "' (active: '" << session_id << "')\n";
                continue;
            }
        }

        dispatch_message(env);
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// dispatch_message()
// ─────────────────────────────────────────────────────────────────────────────

void IpcServer::dispatch_message(const protocol::MessageEnvelope& env) {
    // Legacy gesture event — dispatch via on_gesture_event callback
    if (env.type == protocol::MessageType::GestureEvent && m_callbacks.on_gesture_event) {
        gesture::GestureEvent ev{};
        std::string err;
        if (parse_gesture_event_json(env.raw_json, ev, &err)) {
            try {
                m_callbacks.on_gesture_event(std::move(ev));
            } catch (const std::exception& e) {
                std::cerr << "[IpcServer] on_gesture_event threw: " << e.what() << "\n";
            }
        }
        return;
    }

    // Versioned message — dispatch via on_message callback
    if (m_callbacks.on_message) {
        try {
            m_callbacks.on_message(env);
        } catch (const std::exception& e) {
            std::cerr << "[IpcServer] on_message threw: " << e.what() << "\n";
        }
    }
}

} // namespace pipeline
} // namespace gestureflow
