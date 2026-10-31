/**
 * @file main.cpp
 * @brief GestureFlow C++ Engine entry point.
 */

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include "pipeline/IpcServer.hpp"
#include "pipeline/InputRouter.hpp"

#include <atomic>
#include <csignal>
#include <iostream>

static std::atomic<bool> g_running{true};

void signal_handler(int /*signal*/) {
    g_running.store(false);
}

namespace {
constexpr int HOTKEY_PAUSE = 1; // Ctrl+Shift+G
constexpr int HOTKEY_STOP = 2;  // Ctrl+Shift+Q
}

int main() {
    constexpr int port = gestureflow::pipeline::IpcServer::DEFAULT_PORT;

    std::cout << "[GestureFlow Engine] Starting up...\n";
    std::signal(SIGINT, signal_handler);
    std::signal(SIGTERM, signal_handler);

    gestureflow::pipeline::InputRouter router;

    const bool pause_hotkey_registered =
        RegisterHotKey(nullptr, HOTKEY_PAUSE, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 'G') != 0;
    const bool stop_hotkey_registered =
        RegisterHotKey(nullptr, HOTKEY_STOP, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 'Q') != 0;

    if (!pause_hotkey_registered) {
        std::cerr << "[GestureFlow Engine] Warning: Ctrl+Shift+G could not be registered. "
                  << "It may be reserved by another application.\n";
    }
    if (!stop_hotkey_registered) {
        std::cerr << "[GestureFlow Engine] Warning: Ctrl+Shift+Q could not be registered. "
                  << "Use Ctrl+C or close the process to stop the engine.\n";
    }

    gestureflow::pipeline::IpcServer ipc_server(
        [&router](gestureflow::gesture::GestureEvent event) {
            router.route(event);
        },
        port
    );

    if (!ipc_server.start()) {
        std::cerr << "[GestureFlow Engine] Failed to start IPC server on port "
                  << port << ".\n";
        router.set_enabled(false);
        if (pause_hotkey_registered) UnregisterHotKey(nullptr, HOTKEY_PAUSE);
        if (stop_hotkey_registered) UnregisterHotKey(nullptr, HOTKEY_STOP);
        return 1;
    }

    std::cout << "[GestureFlow Engine] Listening for AI events on port "
              << port << ".\n";
    std::cout << "[GestureFlow Engine] Hotkeys: Ctrl+Shift+G pause/resume, "
              << "Ctrl+Shift+Q emergency stop.\n";

    MSG message{};
    while (g_running.load()) {
        while (PeekMessage(&message, nullptr, 0, 0, PM_REMOVE)) {
            if (message.message == WM_QUIT) {
                g_running.store(false);
                break;
            }
            if (message.message != WM_HOTKEY) {
                TranslateMessage(&message);
                DispatchMessage(&message);
                continue;
            }

            if (message.wParam == HOTKEY_PAUSE) {
                const bool was_enabled = router.is_enabled();
                router.set_enabled(!was_enabled);
                std::cout << "[GestureFlow Engine] "
                          << (router.is_enabled() ? "RESUMED" : "PAUSED") << "\n";
            } else if (message.wParam == HOTKEY_STOP) {
                std::cout << "[GestureFlow Engine] Emergency stop triggered.\n";
                g_running.store(false);
                break;
            }
        }
        Sleep(10);
    }

    // Stop accepting/processing new events before tearing down IPC. The router
    // serializes this with any in-flight callback and releases owned buttons.
    std::cout << "[GestureFlow Engine] Shutting down...\n";
    router.set_enabled(false);
    ipc_server.stop();

    if (pause_hotkey_registered) UnregisterHotKey(nullptr, HOTKEY_PAUSE);
    if (stop_hotkey_registered) UnregisterHotKey(nullptr, HOTKEY_STOP);

    std::cout << "[GestureFlow Engine] Shutdown complete.\n";
    return 0;
}
