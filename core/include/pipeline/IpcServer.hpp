/**
 * @file pipeline/IpcServer.hpp
 * @brief Secure local IPC server for versioned GLIDE input messages.
 *
 * Transport policy (Phase 2.1 §9 / Phase 2.2 §9):
 *   - Windows: synchronous duplex named pipe with current-user SID DACL
 *              and PIPE_REJECT_REMOTE_CLIENTS (max 1 active session).
 *   - Linux/macOS: private Unix-domain socket (0600) inside a verified
 *                  user-owned runtime directory (0700), with safe stale-socket
 *                  probing before unlink.
 *   - Production TCP fallback is strictly prohibited.
 */

#pragma once

#include "gesture/GestureEvent.hpp"
#include "pipeline/InputRouter.hpp"
#include "pipeline/BridgeGate.hpp"
#include "platform/IInputBackend.hpp"
#include "protocol/MessageEnvelope.hpp"

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <thread>

namespace gestureflow {
namespace pipeline {

struct DispatchOutcome {
    platform::ResultStatus status       = platform::ResultStatus::SUCCESS;
    std::string            message;
    std::string            response_type; // empty = default ("ack" on SUCCESS, "error" on failure)
    std::string            custom_payload_json;
    bool                   close_session = false;
};

/// Callbacks the IpcServer delivers to the engine.
struct IpcServerCallbacks {
    /// Called for a valid legacy GestureEvent (backwards compat).
    std::function<void(gesture::GestureEvent)> on_gesture_event;
    /// Called for session.hello handshake validation.
    std::function<DispatchOutcome(const protocol::MessageEnvelope&)> on_session_hello;
    /// Called for a versioned envelope message after handshake.
    std::function<DispatchOutcome(const protocol::MessageEnvelope&)> on_message;
    /// Called when the client disconnects.
    std::function<void(const std::string& session_id)> on_disconnect;
    /// Called when the heartbeat watchdog expires.
    std::function<void(const std::string& session_id)> on_watchdog_timeout;
    /// Called when session.shutdown requests process exit.
    std::function<void()> on_shutdown_requested;
};

class IpcServer {
public:
    static constexpr std::size_t MAX_MESSAGE_BYTES       = 8192;
    static constexpr long        POLL_INTERVAL_MS        = 50;
    static constexpr int64_t     DEFAULT_WATCHDOG_MS     = 3000;
    static constexpr const char* PIPE_NAME_PREFIX        = "\\\\.\\pipe\\gestureflow-input-";
    static constexpr const char* UNIX_SOCKET_FILENAME    = "gestureflow-input.sock";

    /// Construct with explicit callbacks and optional custom endpoint path.
    explicit IpcServer(
        IpcServerCallbacks callbacks,
        std::string        custom_endpoint = ""
    );

    /// Construct directly bound to an InputRouter (wires all lifecycle & routing callbacks).
    explicit IpcServer(
        InputRouter&          router,
        std::string           custom_endpoint = "",
        std::function<void()> on_shutdown_requested = nullptr
    );

    ~IpcServer();

    IpcServer(const IpcServer&)            = delete;
    IpcServer& operator=(const IpcServer&) = delete;

    /// Build standard callbacks wired to an InputRouter instance.
    static IpcServerCallbacks make_router_callbacks(
        InputRouter&          router,
        std::function<void()> on_shutdown_requested = nullptr
    );

    /// Resolve the default secure per-user IPC endpoint for the current platform.
    static std::string default_endpoint();

    // Configure before start. The gate must outlive the server.
    void restrict_to_bridge(BridgeGate& gate) { m_bridge = &gate; }
    bool start();
    void stop();
    bool is_running() const noexcept { return m_running.load(); }

    void set_watchdog_timeout_ms(int64_t timeout_ms) noexcept {
        m_watchdog_timeout_ms.store(timeout_ms);
    }
    int64_t watchdog_timeout_ms() const noexcept {
        return m_watchdog_timeout_ms.load();
    }

    /// Fault-injection hooks for deterministic IPC integration testing.
    void set_drop_all_acks(bool drop) noexcept {
        m_drop_all_acks.store(drop);
    }
    void set_drop_next_acks(int count) noexcept {
        m_drop_next_acks.store(count);
    }
    void set_response_delay_ms(int64_t delay_ms) noexcept {
        m_response_delay_ms.store(delay_ms);
    }

    /// Returns the IPC endpoint path for client connection.
    std::string endpoint() const { return m_endpoint; }

private:
    void listen_loop();
    bool handle_client_data(
        const char*  buf,
        std::size_t  len,
        std::string& accumulator,
        bool&        handshake_done,
        std::string& session_id,
        int64_t&     last_seq,
        int64_t&     last_heartbeat_ms,
        void*        client_handle
    );
    bool process_single_line(
        const std::string& line,
        bool&              handshake_done,
        std::string&       session_id,
        int64_t&           last_seq,
        int64_t&           last_heartbeat_ms,
        void*              client_handle
    );
    bool send_raw(void* client_handle, const std::string& data);
    bool should_suppress_ack() noexcept;
    static int64_t now_ms() noexcept;

    IpcServerCallbacks   m_callbacks;
    // Accessed only by the IPC thread. Heartbeats do not renew camera liveness.
    void check_hand_hold();
    uint64_t m_hand_epoch = 0;
    int64_t m_last_frame_ms = 0;
    BridgeGate*          m_bridge = nullptr;
    InputRouter*         m_bound_router = nullptr;
    std::string          m_endpoint;
    bool                 m_owns_endpoint = false;
    std::thread          m_thread;
    std::atomic<bool>    m_running{false};
    std::atomic<int64_t> m_watchdog_timeout_ms{DEFAULT_WATCHDOG_MS};
    std::atomic<bool>    m_drop_all_acks{false};
    std::atomic<int>     m_drop_next_acks{0};
    std::atomic<int64_t> m_response_delay_ms{0};
    std::mutex           m_write_mutex;

    // OS-specific listen and active client socket/pipe handles
    void*                m_listen_handle = nullptr;
    std::atomic<void*>   m_active_client_handle{nullptr};
};

} // namespace pipeline
} // namespace gestureflow
