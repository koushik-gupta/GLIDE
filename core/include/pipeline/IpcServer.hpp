/**
 * @file IpcServer.hpp
 * @brief Winsock localhost IPC server for newline-delimited GestureEvent JSON.
 */

#pragma once

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <winsock2.h>
#include <ws2tcpip.h>

#include "gesture/GestureEvent.hpp"
#include <atomic>
#include <cstddef>
#include <functional>
#include <mutex>
#include <string>
#include <thread>

namespace gestureflow {
namespace pipeline {

class IpcServer {
public:
    static constexpr int DEFAULT_PORT = 7878;
    static constexpr std::size_t MAX_MESSAGE_BYTES = 8192;
    static constexpr long POLL_INTERVAL_MS = 200;

    explicit IpcServer(
        std::function<void(gesture::GestureEvent)> on_event,
        int port = DEFAULT_PORT
    );
    ~IpcServer();

    IpcServer(const IpcServer&) = delete;
    IpcServer& operator=(const IpcServer&) = delete;

    bool start();
    void stop();

    bool is_running() const noexcept { return m_running.load(); }

private:
    void listen_loop();
    void handle_client(SOCKET client_socket);

    std::function<void(gesture::GestureEvent)> m_on_event;
    int m_port;
    SOCKET m_listen_socket = INVALID_SOCKET;
    std::thread m_thread;
    std::atomic<bool> m_running{false};
    bool m_wsa_initialized = false;
};

} // namespace pipeline
} // namespace gestureflow
