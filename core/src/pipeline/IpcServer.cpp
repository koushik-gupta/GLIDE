/**
 * @file IpcServer.cpp
 * @brief Bounded, stoppable Winsock server for GestureEvent JSON messages.
 */

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <winsock2.h>
#include <ws2tcpip.h>

#include "pipeline/IpcServer.hpp"
#include "pipeline/GestureEventParser.hpp"

#include <iostream>
#include <utility>

namespace gestureflow {
namespace pipeline {

IpcServer::IpcServer(
    std::function<void(gesture::GestureEvent)> on_event,
    int port
)
    : m_on_event(std::move(on_event)),
      m_port(port)
{}

IpcServer::~IpcServer() {
    stop();
}

bool IpcServer::start() {
    if (m_running.load() || m_thread.joinable()) {
        std::cerr << "[IpcServer] Server is already running or has not been joined.\n";
        return false;
    }
    if (!m_on_event) {
        std::cerr << "[IpcServer] No event callback was provided.\n";
        return false;
    }
    if (m_port < 1 || m_port > 65535) {
        std::cerr << "[IpcServer] Port must be between 1 and 65535.\n";
        return false;
    }

    WSADATA wsa_data{};
    const int startup_result = WSAStartup(MAKEWORD(2, 2), &wsa_data);
    if (startup_result != 0) {
        std::cerr << "[IpcServer] WSAStartup failed: " << startup_result << "\n";
        return false;
    }
    m_wsa_initialized = true;

    m_listen_socket = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (m_listen_socket == INVALID_SOCKET) {
        std::cerr << "[IpcServer] socket() failed: " << WSAGetLastError() << "\n";
        stop();
        return false;
    }

    sockaddr_in address{};
    address.sin_family = AF_INET;
    address.sin_port = htons(static_cast<u_short>(m_port));
    if (InetPtonA(AF_INET, "127.0.0.1", &address.sin_addr) != 1) {
        std::cerr << "[IpcServer] Could not parse localhost address.\n";
        stop();
        return false;
    }

    if (bind(
            m_listen_socket,
            reinterpret_cast<sockaddr*>(&address),
            static_cast<int>(sizeof(address))
        ) == SOCKET_ERROR) {
        std::cerr << "[IpcServer] bind() failed: " << WSAGetLastError() << "\n";
        stop();
        return false;
    }

    if (listen(m_listen_socket, SOMAXCONN) == SOCKET_ERROR) {
        std::cerr << "[IpcServer] listen() failed: " << WSAGetLastError() << "\n";
        stop();
        return false;
    }

    m_running.store(true);
    try {
        m_thread = std::thread(&IpcServer::listen_loop, this);
    } catch (const std::exception& error) {
        std::cerr << "[IpcServer] Could not start listener thread: "
                  << error.what() << "\n";
        stop();
        return false;
    }

    std::cout << "[IpcServer] Listening on 127.0.0.1:" << m_port << "\n";
    return true;
}

void IpcServer::stop() {
    m_running.store(false);

    // The listener uses select()/recv() timeouts, so it observes the stop flag
    // without requiring a cross-thread closesocket() on an active socket.
    if (m_thread.joinable()) {
        m_thread.join();
    }

    if (m_listen_socket != INVALID_SOCKET) {
        closesocket(m_listen_socket);
        m_listen_socket = INVALID_SOCKET;
    }

    if (m_wsa_initialized) {
        WSACleanup();
        m_wsa_initialized = false;
    }
}

void IpcServer::listen_loop() {
    while (m_running.load()) {
        fd_set readable;
        FD_ZERO(&readable);
        FD_SET(m_listen_socket, &readable);

        timeval timeout{};
        timeout.tv_sec = POLL_INTERVAL_MS / 1000;
        timeout.tv_usec = (POLL_INTERVAL_MS % 1000) * 1000;

        const int ready = select(0, &readable, nullptr, nullptr, &timeout);
        if (ready == 0) {
            continue;
        }
        if (ready == SOCKET_ERROR) {
            if (m_running.load()) {
                std::cerr << "[IpcServer] select() failed: " << WSAGetLastError() << "\n";
            }
            break;
        }
        if (!m_running.load()) {
            break;
        }

        sockaddr_in client_address{};
        int address_length = static_cast<int>(sizeof(client_address));
        SOCKET client = accept(
            m_listen_socket,
            reinterpret_cast<sockaddr*>(&client_address),
            &address_length
        );
        if (client == INVALID_SOCKET) {
            if (m_running.load()) {
                std::cerr << "[IpcServer] accept() failed: " << WSAGetLastError() << "\n";
            }
            continue;
        }

        // A timeout makes an idle connection stoppable and bounds shutdown
        // latency even when the peer stays connected but sends no data.
        const DWORD receive_timeout = static_cast<DWORD>(POLL_INTERVAL_MS);
        if (setsockopt(
                client,
                SOL_SOCKET,
                SO_RCVTIMEO,
                reinterpret_cast<const char*>(&receive_timeout),
                static_cast<int>(sizeof(receive_timeout))
            ) == SOCKET_ERROR) {
            std::cerr << "[IpcServer] Could not configure receive timeout: "
                      << WSAGetLastError() << "\n";
            closesocket(client);
            continue;
        }

        std::cout << "[IpcServer] Local AI client connected.\n";
        handle_client(client);
        closesocket(client);
        std::cout << "[IpcServer] Client disconnected.\n";
    }
    m_running.store(false);
}

void IpcServer::handle_client(SOCKET client_socket) {
    constexpr int BUFFER_SIZE = 4096;
    char buffer[BUFFER_SIZE];
    std::string accumulator;
    accumulator.reserve(BUFFER_SIZE);

    while (m_running.load()) {
        const int received = recv(client_socket, buffer, BUFFER_SIZE, 0);
        if (received == 0) {
            break; // Graceful peer shutdown.
        }
        if (received == SOCKET_ERROR) {
            const int error = WSAGetLastError();
            if (error == WSAETIMEDOUT || error == WSAEWOULDBLOCK) {
                continue;
            }
            if (m_running.load()) {
                std::cerr << "[IpcServer] recv() failed: " << error << "\n";
            }
            break;
        }

        accumulator.append(buffer, static_cast<std::size_t>(received));

        std::size_t newline = std::string::npos;
        while ((newline = accumulator.find('\n')) != std::string::npos) {
            std::string message = accumulator.substr(0, newline);
            accumulator.erase(0, newline + 1);

            if (!message.empty() && message.back() == '\r') {
                message.pop_back();
            }
            if (message.empty()) {
                continue;
            }
            if (message.size() > MAX_MESSAGE_BYTES) {
                std::cerr << "[IpcServer] Dropped oversized event message.\n";
                continue;
            }

            gesture::GestureEvent event{};
            std::string parse_error;
            if (!parse_gesture_event_json(message, event, &parse_error)) {
                std::cerr << "[IpcServer] Dropped invalid event: " << parse_error << "\n";
                continue;
            }

            try {
                m_on_event(std::move(event));
            } catch (const std::exception& error) {
                std::cerr << "[IpcServer] Event callback failed: " << error.what() << "\n";
            } catch (...) {
                std::cerr << "[IpcServer] Event callback failed with an unknown exception.\n";
            }
        }

        // No newline means this is one incomplete message. Close rather than
        // allowing an untrusted local client to grow memory without a bound.
        if (accumulator.size() > MAX_MESSAGE_BYTES) {
            std::cerr << "[IpcServer] Closing client that exceeded message limit.\n";
            break;
        }
    }
}

} // namespace pipeline
} // namespace gestureflow
