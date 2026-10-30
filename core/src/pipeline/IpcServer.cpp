/**
 * @file IpcServer.cpp
 * @brief Winsock TCP server that receives GestureEvent JSON from the Python AI layer.
 *
 * Protocol:
 *   - Each message is a UTF-8 JSON string terminated by '\n'
 *   - Example: {"gesture_type":"POINT","cursor_x":0.5,"cursor_y":0.3,...}\n
 */

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <winsock2.h>
#include <ws2tcpip.h>
#pragma comment(lib, "ws2_32.lib")

#include "pipeline/IpcServer.hpp"
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <charconv>

// Minimal JSON key extractor (avoids pulling in a full JSON library for now)
// TODO: Replace with nlohmann/json once added to third_party/
static std::string json_get_string(const std::string& json, const std::string& key) {
    std::string search = "\"" + key + "\":\"";
    auto pos = json.find(search);
    if (pos == std::string::npos) return "";
    pos += search.size();
    auto end = json.find('"', pos);
    if (end == std::string::npos) return "";
    return json.substr(pos, end - pos);
}

static double json_get_double(const std::string& json, const std::string& key) {
    std::string search = "\"" + key + "\":";
    auto pos = json.find(search);
    if (pos == std::string::npos) return 0.0;
    pos += search.size();
    // Skip whitespace
    while (pos < json.size() && (json[pos] == ' ' || json[pos] == '\t')) ++pos;
    // Read until comma, '}', or end
    auto end = json.find_first_of(",}", pos);
    if (end == std::string::npos) end = json.size();
    try {
        return std::stod(json.substr(pos, end - pos));
    } catch (...) {
        return 0.0;
    }
}

static bool json_get_bool(const std::string& json, const std::string& key) {
    std::string search = "\"" + key + "\":";
    auto pos = json.find(search);
    if (pos == std::string::npos) return false;
    pos += search.size();
    while (pos < json.size() && json[pos] == ' ') ++pos;
    return json.substr(pos, 4) == "true";
}

static int64_t json_get_int64(const std::string& json, const std::string& key) {
    std::string search = "\"" + key + "\":";
    auto pos = json.find(search);
    if (pos == std::string::npos) return 0;
    pos += search.size();
    while (pos < json.size() && json[pos] == ' ') ++pos;
    auto end = json.find_first_of(",}", pos);
    if (end == std::string::npos) end = json.size();
    try {
        return std::stoll(json.substr(pos, end - pos));
    } catch (...) {
        return 0;
    }
}

// Map gesture type string to enum
static gestureflow::gesture::GestureType parse_gesture_type(const std::string& s) {
    using GT = gestureflow::gesture::GestureType;
    if (s == "POINT")              return GT::POINT;
    if (s == "PINCH")              return GT::PINCH;
    if (s == "OPEN_PALM")          return GT::OPEN_PALM;
    if (s == "INDEX_CLICK")        return GT::INDEX_CLICK;
    if (s == "MIDDLE_CLICK")       return GT::MIDDLE_CLICK;
    if (s == "TWO_FINGER_TAP")     return GT::TWO_FINGER_TAP;
    if (s == "TWO_FINGER_SWIPE")   return GT::TWO_FINGER_SWIPE;
    if (s == "THREE_FINGER_SWIPE") return GT::THREE_FINGER_SWIPE;
    if (s == "FIST")               return GT::FIST;
    if (s == "PEACE_SIGN")         return GT::PEACE_SIGN;
    if (s == "THUMBS_UP")          return GT::THUMBS_UP;
    if (s == "THUMBS_DOWN")        return GT::THUMBS_DOWN;
    if (s == "CUSTOM_1")           return GT::CUSTOM_1;
    if (s == "CUSTOM_2")           return GT::CUSTOM_2;
    if (s == "CUSTOM_3")           return GT::CUSTOM_3;
    return GT::NONE;
}

namespace gestureflow {
namespace pipeline {

IpcServer::IpcServer(
    std::function<void(gesture::GestureEvent)> on_event,
    int port
)
    : m_on_event(std::move(on_event))
    , m_port(port)
    , m_listen_socket(INVALID_SOCKET)
{}

IpcServer::~IpcServer() {
    stop();
}

bool IpcServer::start() {
    // ── Init Winsock ─────────────────────────────────────────────────────────
    WSADATA wsa_data;
    int result = WSAStartup(MAKEWORD(2, 2), &wsa_data);
    if (result != 0) {
        std::cerr << "[IpcServer] WSAStartup failed: " << result << "\n";
        return false;
    }

    // ── Create listen socket ─────────────────────────────────────────────────
    m_listen_socket = socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (m_listen_socket == INVALID_SOCKET) {
        std::cerr << "[IpcServer] socket() failed: " << WSAGetLastError() << "\n";
        WSACleanup();
        return false;
    }

    // Allow reuse of port immediately after restart
    int opt = 1;
    setsockopt(m_listen_socket, SOL_SOCKET, SO_REUSEADDR,
               reinterpret_cast<const char*>(&opt), sizeof(opt));

    // ── Bind to localhost ────────────────────────────────────────────────────
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    // BUG-007 FIX: inet_addr is deprecated. Use InetPton() (requires ws2tcpip.h).
    InetPton(AF_INET, TEXT("127.0.0.1"), &addr.sin_addr);
    addr.sin_port = htons(static_cast<u_short>(m_port));

    if (bind(m_listen_socket, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == SOCKET_ERROR) {
        std::cerr << "[IpcServer] bind() failed: " << WSAGetLastError() << "\n";
        closesocket(m_listen_socket);
        WSACleanup();
        return false;
    }

    // ── Start listening ──────────────────────────────────────────────────────
    if (listen(m_listen_socket, SOMAXCONN) == SOCKET_ERROR) {
        std::cerr << "[IpcServer] listen() failed: " << WSAGetLastError() << "\n";
        closesocket(m_listen_socket);
        WSACleanup();
        return false;
    }

    m_running.store(true);
    m_thread = std::thread(&IpcServer::listen_loop, this);

    return true;
}

void IpcServer::stop() {
    m_running.store(false);
    if (m_listen_socket != INVALID_SOCKET) {
        closesocket(m_listen_socket);
        m_listen_socket = INVALID_SOCKET;
    }
    if (m_thread.joinable()) {
        m_thread.join();
    }
    WSACleanup();
}

void IpcServer::listen_loop() {
    std::cout << "[IpcServer] Listening on 127.0.0.1:" << m_port << "\n";

    while (m_running.load()) {
        // accept() blocks until a client connects
        sockaddr_in client_addr{};
        int addr_len = sizeof(client_addr);
        SOCKET client = accept(m_listen_socket,
                               reinterpret_cast<sockaddr*>(&client_addr),
                               &addr_len);
        if (client == INVALID_SOCKET) {
            if (m_running.load()) {
                std::cerr << "[IpcServer] accept() failed: " << WSAGetLastError() << "\n";
            }
            break;
        }
        std::cout << "[IpcServer] Python AI layer connected.\n";
        handle_client(client);
        std::cout << "[IpcServer] Python AI layer disconnected. Waiting for reconnect...\n";
    }
}

void IpcServer::handle_client(SOCKET client_socket) {
    constexpr int BUFFER_SIZE = 4096;
    char buf[BUFFER_SIZE];
    std::string accumulator;  // Holds partial messages across recv() calls

    while (m_running.load()) {
        int bytes = recv(client_socket, buf, BUFFER_SIZE - 1, 0);
        if (bytes <= 0) break;  // Client disconnected or error

        buf[bytes] = '\0';
        accumulator += buf;

        // Process complete newline-delimited messages
        size_t newline_pos;
        while ((newline_pos = accumulator.find('\n')) != std::string::npos) {
            std::string message = accumulator.substr(0, newline_pos);
            accumulator.erase(0, newline_pos + 1);

            if (!message.empty()) {
                try {
                    gesture::GestureEvent event = deserialize_event(message);
                    m_on_event(std::move(event));
                } catch (const std::exception& e) {
                    std::cerr << "[IpcServer] Parse error: " << e.what()
                              << " | Raw: " << message.substr(0, 80) << "\n";
                }
            }
        }
    }

    closesocket(client_socket);
}

gesture::GestureEvent IpcServer::deserialize_event(const std::string& json) {
    gesture::GestureEvent event;
    event.type         = parse_gesture_type(json_get_string(json, "gesture_type"));
    event.cursor_x     = static_cast<float>(json_get_double(json, "cursor_x"));
    event.cursor_y     = static_cast<float>(json_get_double(json, "cursor_y"));
    event.confidence   = static_cast<float>(json_get_double(json, "confidence"));
    event.is_right_hand= json_get_bool(json, "is_right_hand");
    event.timestamp_ms = json_get_int64(json, "timestamp_ms");
    event.label        = json_get_string(json, "label");
    return event;
}

} // namespace pipeline
} // namespace gestureflow
