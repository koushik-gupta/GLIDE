/**
 * @file IpcServer.hpp
 * @brief Winsock-based IPC server that receives GestureEvents from the Python AI layer.
 *
 * The Python AI layer serializes GestureEvent structs as JSON over a localhost
 * TCP socket. This server listens, deserializes, and feeds events into the pipeline.
 *
 * Protocol:
 *   - Transport: TCP localhost (127.0.0.1), default port 7878
 *   - Framing:   Each message is a newline-delimited JSON string
 *   - Direction: Python → C++ (one-way for now, bidirectional planned)
 */

#pragma once

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <winsock2.h>
#include <ws2tcpip.h>

#include "gesture/GestureEvent.hpp"
#include <functional>
#include <thread>
#include <atomic>
#include <string>

namespace gestureflow {
namespace pipeline {

/**
 * @class IpcServer
 * @brief Listens for incoming GestureEvent messages from the Python process.
 */
class IpcServer {
public:
    static constexpr int DEFAULT_PORT = 7878;

    /**
     * @param on_event Callback invoked on the server thread for each received event.
     * @param port     TCP port to listen on.
     */
    explicit IpcServer(
        std::function<void(gesture::GestureEvent)> on_event,
        int port = DEFAULT_PORT
    );
    ~IpcServer();

    /**
     * @brief Start listening for connections (non-blocking, spawns a thread).
     * @return true if server started successfully.
     */
    bool start();

    /**
     * @brief Stop the server and close all connections.
     */
    void stop();

    bool is_running() const noexcept { return m_running.load(); }

private:
    void listen_loop();
    void handle_client(SOCKET client_socket);
    gesture::GestureEvent deserialize_event(const std::string& json);

    std::function<void(gesture::GestureEvent)> m_on_event;
    int            m_port;
    SOCKET         m_listen_socket = INVALID_SOCKET;
    std::thread    m_thread;
    std::atomic<bool> m_running{false};
};

} // namespace pipeline
} // namespace gestureflow
