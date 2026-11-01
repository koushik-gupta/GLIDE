/**
 * @file pipeline/IpcServer.hpp
 * @brief Platform-neutral IPC server for versioned GestureFlow input messages.
 *
 * Windows:      synchronous duplex named pipe, user-scoped SDDL security.
 * macOS/Linux:  private Unix-domain socket (XDG_RUNTIME_DIR on Linux).
 *
 * NO TCP fallback in the production path.
 * NO OS-specific headers in this file.
 */

#pragma once

#include "gesture/GestureEvent.hpp"
#include "protocol/MessageEnvelope.hpp"
#include "platform/IInputBackend.hpp"

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <thread>

namespace gestureflow {
namespace pipeline {

/// Callbacks delivered by IpcServer to the engine.
struct IpcServerCallbacks {
    /// Called for a valid legacy GestureEvent (backwards compat).
    std::function<void(gesture::GestureEvent)> on_gesture_event;
    /// Called for a versioned envelope message.
    std::function<void(protocol::MessageEnvelope)> on_message;
    /// Called when a client disconnects or heartbeat times out.
    /// The engine must call release_all() in this callback.
    std::function<void()> on_release_all;
};

class IpcServer {
public:
    static constexpr std::size_t MAX_MESSAGE_BYTES    = 8192;
    static constexpr long        POLL_INTERVAL_MS     = 200;
    static constexpr long        HEARTBEAT_TIMEOUT_MS = 5000;
    static constexpr const char* PIPE_NAME_PREFIX     = "\\\\.\\pipe\\gestureflow-input-";
    static constexpr const char* UNIX_SOCKET_PREFIX   = "/tmp/gestureflow-input-";

    explicit IpcServer(IpcServerCallbacks callbacks, int /*reserved*/ = 0);
    ~IpcServer();

    IpcServer(const IpcServer&)            = delete;
    IpcServer& operator=(const IpcServer&) = delete;

    bool start();
    void stop();
    bool is_running() const noexcept { return m_running.load(); }
    bool session_active() const noexcept { return m_session_active.load(); }

    std::string endpoint() const { return m_endpoint; }

private:
    void listen_loop();
    void handle_client_data(const char* buf, std::size_t len, std::string& accumulator,
                            std::string& session_id, int64_t& last_seq);
    void dispatch_message(const protocol::MessageEnvelope& env);
    void send_response(const std::string& json_line);

    IpcServerCallbacks      m_callbacks;
    std::string             m_endpoint;
    std::thread             m_thread;
    std::thread             m_watchdog_thread;
    std::atomic<bool>       m_running{false};
    std::atomic<bool>       m_session_active{false};
    std::atomic<int64_t>    m_last_heartbeat_ms{0};

    // OS-specific handles (opaque void* to avoid OS headers in this file)
    void*                   m_listen_handle      = nullptr;
    std::atomic<void*>      m_client_write_handle{nullptr};
    std::mutex              m_write_mutex;
};

} // namespace pipeline
} // namespace gestureflow
