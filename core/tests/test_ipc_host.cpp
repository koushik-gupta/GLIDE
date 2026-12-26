/**
 * @file tests/test_ipc_host.cpp
 * @brief Cross-platform C++ IPC integration test host executable (§16 / Phase 2.2 §10).
 *
 * Uses the exact production IpcServer, MessageParser, and InputRouter classes
 * wired to a FakeBackend instead of a physical OS input backend.
 *
 * Exposes recorded FakeBackend operations and InputRouter state via:
 *   1. A JSON state snapshot file (--state-file <path>) updated on changes
 *   2. Interactive stdin commands ("DUMP", "FAIL_MOVE 1", "FAIL_BUTTON 1",
 *      "FAIL_SCROLL 1", "FAIL_KEY 1", "DROP_ACKS 1", "DROP_ACKS 0",
 *      "DROP_NEXT_ACKS <n>", "DELAY_ACK_MS <ms>",
 *      "SET_CURSOR <nx> <ny> <disp>", "MULTI_DISPLAY", "QUIT")
 *      for deterministic subprocess integration tests.
 */

#include "pipeline/IpcServer.hpp"
#include "pipeline/InputRouter.hpp"
#include "platform/FakeBackend.hpp"
#include "protocol/MessageParser.hpp"

#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <memory>
#include <sstream>
#include <string>
#include <thread>

#if defined(_WIN32)
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#else
#include <sys/select.h>
#include <unistd.h>
#endif

using namespace gestureflow;
using namespace gestureflow::platform;
using namespace gestureflow::pipeline;

static std::atomic<bool> g_host_running{true};

static void host_signal_handler(int /*sig*/) {
    g_host_running.store(false);
}

// std::getline() on a detached stdin thread can remain blocked forever when the
// test host receives session.shutdown. Poll stdin readiness so the reader can be
// joined during orderly process shutdown on both POSIX pipes and Windows pipes.
static bool stdin_has_data() {
#if defined(_WIN32)
    HANDLE input = GetStdHandle(STD_INPUT_HANDLE);
    if (!input || input == INVALID_HANDLE_VALUE) return false;

    DWORD available = 0;
    if (PeekNamedPipe(input, nullptr, 0, nullptr, &available, nullptr)) {
        return available > 0;
    }

    if (GetFileType(input) == FILE_TYPE_CHAR) {
        return WaitForSingleObject(input, 50) == WAIT_OBJECT_0;
    }

    // A broken/closed pipe is readable as EOF; let getline() observe it.
    return true;
#else
    fd_set read_set;
    FD_ZERO(&read_set);
    FD_SET(STDIN_FILENO, &read_set);
    timeval timeout{};
    timeout.tv_sec = 0;
    timeout.tv_usec = 50000;
    const int ready = ::select(STDIN_FILENO + 1, &read_set, nullptr, nullptr, &timeout);
    return ready > 0 && FD_ISSET(STDIN_FILENO, &read_set);
#endif
}

static std::string build_host_state_json(FakeBackend& backend, InputRouter& router, const std::string& endpoint) {
    auto calls = backend.calls_snapshot();
    std::ostringstream oss;
    oss << "{"
        << "\"endpoint\":\"" << protocol::json_escape(endpoint) << "\""
        << ",\"session_state\":\"" << session_state_str(router.session_state()) << "\""
        << ",\"emergency_stop_reason\":\"" << protocol::json_escape(router.emergency_stop_reason()) << "\""
        << ",\"active_session_id\":\"" << protocol::json_escape(router.active_session_id()) << "\""
        << ",\"router_enabled\":" << (router.is_enabled() ? "true" : "false")
        << ",\"backend_ready\":" << (router.backend_ready() ? "true" : "false")
        << ",\"move_count\":" << backend.move_count()
        << ",\"button_down_count\":" << backend.button_down_count()
        << ",\"button_up_count\":" << backend.button_up_count()
        << ",\"buttons_down_count\":" << backend.buttons_down_count()
        << ",\"keys_down_count\":" << backend.keys_down_count()
        << ",\"scroll_count\":" << backend.scroll_count()
        << ",\"key_down_count\":" << backend.key_down_count()
        << ",\"key_up_count\":" << backend.key_up_count()
        << ",\"chord_count\":" << backend.chord_count()
        << ",\"release_all_count\":" << backend.release_all_count()
        << ",\"cursor_x\":" << backend.cursor_x()
        << ",\"cursor_y\":" << backend.cursor_y()
        << ",\"cursor_display\":\"" << protocol::json_escape(backend.cursor_display()) << "\""
        << ",\"last_scroll_h\":" << backend.last_scroll_h()
        << ",\"last_scroll_v\":" << backend.last_scroll_v()
        << ",\"calls_count\":" << calls.size()
        << ",\"calls\":[";
    const std::size_t start_idx = calls.size() > 64 ? (calls.size() - 64) : 0;
    for (std::size_t i = start_idx; i < calls.size(); ++i) {
        if (i > start_idx) oss << ",";
        oss << "{\"method\":\"" << protocol::json_escape(calls[i].method) << "\""
            << ",\"args\":\"" << protocol::json_escape(calls[i].args) << "\"}";
    }
    oss << "]}";
    return oss.str();
}

static void write_state_file(const std::string& path, const std::string& content) {
    if (path.empty()) return;
    std::string tmp_path = path + ".tmp";
    {
        std::ofstream ofs(tmp_path, std::ios::out | std::ios::trunc);
        if (!ofs) return;
        ofs << content << "\n";
        ofs.flush();
    }
    std::rename(tmp_path.c_str(), path.c_str());
}

int main(int argc, char* argv[]) {
    std::signal(SIGINT,  host_signal_handler);
    std::signal(SIGTERM, host_signal_handler);

    std::string custom_endpoint;
    std::string state_file;
    int64_t watchdog_ms = 2000;
    FakeBackend::Config cfg;
    bool multi_display = false;
    bool bridge_only = false;
    bool hand_only = false;
    bool hand_buttons = false;
    bool voice_controls = false;

    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--endpoint") == 0 && i + 1 < argc) {
            custom_endpoint = argv[++i];
        } else if (std::strcmp(argv[i], "--state-file") == 0 && i + 1 < argc) {
            state_file = argv[++i];
        } else if (std::strcmp(argv[i], "--watchdog-ms") == 0 && i + 1 < argc) {
            watchdog_ms = std::atoll(argv[++i]);
        } else if (std::strcmp(argv[i], "--permission-denied") == 0) {
            cfg.permission_denied = true;
        } else if (std::strcmp(argv[i], "--fail-move") == 0) {
            cfg.fail_move_to = true;
        } else if (std::strcmp(argv[i], "--fail-button") == 0) {
            cfg.fail_set_button = true;
        } else if (std::strcmp(argv[i], "--fail-scroll") == 0) {
            cfg.fail_scroll = true;
        } else if (std::strcmp(argv[i], "--fail-key") == 0) {
            cfg.fail_key_action = true;
        } else if (std::strcmp(argv[i], "--voice-controls") == 0) {
            voice_controls = true;
        } else if (std::strcmp(argv[i], "--enable-hand-buttons") == 0) {
            hand_buttons = true;
        } else if (std::strcmp(argv[i], "--hand-only") == 0) {
            bridge_only = hand_only = true;
        } else if (std::strcmp(argv[i], "--bridge-only") == 0) {
            bridge_only = true;
        } else if (std::strcmp(argv[i], "--multi-display") == 0) {
            multi_display = true;
        } else if (std::strcmp(argv[i], "--no-stdin") == 0) {
            // Flag accepted for compatibility
        }
    }

    auto backend_uptr = std::make_unique<FakeBackend>(cfg);
    FakeBackend* backend_ptr = backend_uptr.get();

    if (multi_display) {
        backend_ptr->set_fake_displays({
            {"primary",   0.0,    0.0,   1920.0, 1080.0, 1.0, true},
            {"secondary", 1920.0, -200.0, 2560.0, 1440.0, 2.0, false},
        });
    }

    InputRouter router(
        std::move(backend_uptr),
        "FakeBackend",
        cfg.permission_denied ? "Fake permission denied" : "FakeBackend ready"
    );

    BridgeGate gate;
    IpcServer server(router, custom_endpoint, []() {
        g_host_running.store(false);
    });
    if (hand_only) gate.enable_hand_mode(hand_buttons, voice_controls);
    if (bridge_only) server.restrict_to_bridge(gate);
    server.set_watchdog_timeout_ms(watchdog_ms);

    if (!server.start()) {
        std::cerr << "HOST_ERROR Failed to start IpcServer at " << server.endpoint() << "\n";
        return 1;
    }

    const std::string ep = server.endpoint();
    write_state_file(state_file, build_host_state_json(*backend_ptr, router, ep));

    // Print machine-readable ready line for subprocess test harness
    std::cout << "HOST_READY " << ep << "\n";
    std::cout.flush();

    // Background thread to periodic-sync state file so tests can read it anytime
    std::thread state_sync_thread([&]() {
        while (g_host_running.load() && server.is_running()) {
            if (!state_file.empty()) {
                write_state_file(state_file, build_host_state_json(*backend_ptr, router, ep));
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(15));
        }
    });

    // Optional stdin control reader thread for dynamic failure injection & state queries
    std::thread stdin_thread([&]() {
        while (g_host_running.load()) {
            if (!stdin_has_data()) continue;
            std::string line;
            if (!std::getline(std::cin, line)) break;
            if (!line.empty() && line.back() == '\r') line.pop_back();
            if (line == "DUMP") {
                std::string snap = build_host_state_json(*backend_ptr, router, ep);
                write_state_file(state_file, snap);
                std::cout << "STATE " << snap << "\n";
                std::cout.flush();
            } else if (line == "FAIL_MOVE 1") {
                backend_ptr->config().fail_move_to = true;
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "FAIL_MOVE 0") {
                backend_ptr->config().fail_move_to = false;
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "FAIL_BUTTON 1") {
                backend_ptr->config().fail_set_button = true;
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "FAIL_BUTTON 0") {
                backend_ptr->config().fail_set_button = false;
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "FAIL_KEY 1") {
                backend_ptr->config().fail_key_action = true;
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "FAIL_KEY 0") {
                backend_ptr->config().fail_key_action = false;
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "DROP_ACKS 1") {
                server.set_drop_all_acks(true);
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "DROP_ACKS 0") {
                server.set_drop_all_acks(false);
                server.set_drop_next_acks(0);
                std::cout << "OK\n"; std::cout.flush();
            } else if (line.rfind("DROP_NEXT_ACKS ", 0) == 0) {
                int count = std::atoi(line.substr(15).c_str());
                server.set_drop_next_acks(count);
                std::cout << "OK\n"; std::cout.flush();
            } else if (line.rfind("DELAY_ACK_MS ", 0) == 0) {
                int64_t delay_ms = std::atoll(line.substr(13).c_str());
                server.set_response_delay_ms(delay_ms);
                std::cout << "OK\n"; std::cout.flush();
            } else if (line.rfind("SET_CURSOR ", 0) == 0) {
                std::istringstream iss(line.substr(11));
                double nx = 0.5, ny = 0.5;
                std::string disp = "primary";
                iss >> nx >> ny;
                if (!(iss >> disp)) disp = "primary";
                backend_ptr->set_external_cursor_position(nx, ny, disp);
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "MULTI_DISPLAY") {
                backend_ptr->set_fake_displays({
                    {"primary",   0.0,    0.0,    1920.0, 1080.0, 1.0, true},
                    {"secondary", 1920.0, -200.0, 2560.0, 1440.0, 2.0, false},
                });
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "BRIDGE_TOGGLE" || line == "BRIDGE_CENTER" || line == "BRIDGE_MOUSE") {
                if (line == "BRIDGE_TOGGLE") gate.toggle();
                else if (line == "BRIDGE_CENTER") gate.recenter();
                else gate.pause();
                std::cout << "OK" << std::endl;
            } else if (line == "PAUSE_SESSION") {
                std::cerr << "[test-host] PAUSE_SESSION received; entering router.pause_session()" << std::endl;
                const auto result = router.pause_session();
                std::cerr << "[test-host] router.pause_session() returned: "
                          << (result.is_ok() ? "OK" : result.error().message) << std::endl;
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "RESUME_SESSION") {
                std::cerr << "[test-host] RESUME_SESSION received; entering router.resume_session()" << std::endl;
                const auto result = router.resume_session();
                std::cerr << "[test-host] router.resume_session() returned: "
                          << (result.is_ok() ? "OK" : result.error().message) << std::endl;
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "EMERGENCY_STOP") {
                router.emergency_stop("Host stdin EMERGENCY_STOP");
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "HOTKEY_STOP") {
                backend_ptr->trigger_fake_hotkey(EmergencyHotkeyAction::EmergencyStop);
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "HOTKEY_PAUSE") {
                backend_ptr->trigger_fake_hotkey(EmergencyHotkeyAction::TogglePause);
                std::cout << "OK\n"; std::cout.flush();
            } else if (line.rfind("SET_PHYSICAL_INPUT ", 0) == 0) {
                std::istringstream iss(line.substr(19));
                int btn = 0, scr = 0, key = 0;
                iss >> btn >> scr >> key;
                backend_ptr->set_external_physical_input(btn != 0, scr != 0, key != 0);
                std::cout << "OK\n"; std::cout.flush();
            } else if (line == "QUIT") {
                g_host_running.store(false);
                break;
            }
        }
    });

    while (g_host_running.load() && server.is_running()) {
        std::this_thread::sleep_for(std::chrono::milliseconds(15));
    }

    // Wake and join the bounded stdin reader before returning from main. This
    // avoids leaving a detached thread blocked inside the C++ iostream runtime.
    g_host_running.store(false);
    if (stdin_thread.joinable()) {
        stdin_thread.join();
    }
    router.shutdown();
    server.stop();
    if (state_sync_thread.joinable()) {
        state_sync_thread.join();
    }
    write_state_file(state_file, build_host_state_json(*backend_ptr, router, ep));
    return 0;
}
