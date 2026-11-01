/**
 * @file pipeline/IpcServer.hpp
 * @brief Platform-neutral IPC server for versioned GestureFlow input messages.
 *
 * On Windows: uses a named pipe (\\.\pipe\gestureflow-input-<user>).
 * On macOS/Linux: uses a Unix-domain socket in a private per-user directory.
 *
 * Falls back to the legacy TCP socket for backwards compatibility when
 * use_legacy_tcp is set, so the old Python client continues to work.
 *
 * NO OS-specific headers in this file.
 */

#pragma once

#include "gesture/GestureEvent.hpp"
#include "protocol/MessageEnvelope.hpp"
#include "platform/IInputBackend.hpp"

#include <atomic>
#include <cstddef>
#include <functional>
#include <mutex>
#include <string>
#include <thread>

namespace gestureflow {
namespace pipeline {

/// Callbacks the IpcServer delivers to the engine.
struct IpcServerCallbacks {
    /// Called for a valid legacy GestureEvent (backwards compat).
    std::function<void(gesture::GestureEvent)> on_gesture_event;
    /// Called for a versioned envelope message.
    std::function<void(protocol::MessageEnvelope)> on_message;
};

class IpcServer {
public:
    static constexpr int         DEFAULT_TCP_PORT    = 7878;
    static constexpr std::size_t MAX_MESSAGE_BYTES   = 8192;
    static constexpr long        POLL_INTERVAL_MS    = 200;
    static constexpr const char* PIPE_NAME_PREFIX    = "\\\\.\\pipe\\gestureflow-input-";
    static constexpr const char* UNIX_SOCKET_PREFIX  = "/tmp/gestureflow-input-";

    /// @param callbacks   Event and message delivery.
    /// @param use_legacy_tcp  If true, fall back to TCP on 127.0.0.1:port.
    explicit IpcServer(
        IpcServerCallbacks callbacks,
        bool use_legacy_tcp = false,
        int  tcp_port       = DEFAULT_TCP_PORT
    );
    ~IpcServer();

    IpcServer(const IpcServer&)            = delete;
    IpcServer& operator=(const IpcServer&) = delete;

    bool start();
    void stop();
    bool is_running() const noexcept { return m_running.load(); }

    /// Returns the IPC endpoint path or address for client connection.
    std::string endpoint() const { return m_endpoint; }

private:
    void listen_loop();
    void handle_client_data(const char* buf, std::size_t len, std::string& accumulator,
                            std::string& session_id, int64_t& last_seq);
    void dispatch_message(const protocol::MessageEnvelope& env);

    IpcServerCallbacks   m_callbacks;
    bool                 m_use_legacy_tcp;
    int                  m_tcp_port;
    std::string          m_endpoint;
    std::thread          m_thread;
    std::atomic<bool>    m_running{false};

    // OS-specific socket handle storage (opaque void* to avoid OS headers here)
    void* m_listen_handle = nullptr;
};

} // namespace pipeline
} // namespace gestureflow
