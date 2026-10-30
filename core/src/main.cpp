/**
 * @file main.cpp
 * @brief GestureFlow C++ Engine - Entry Point
 *
 * Initializes the IPC server, wires up the gesture pipeline, and
 * runs the main event loop. This process starts AFTER the Python AI layer
 * is already running and sending events on port 7878.
 *
 * Startup sequence:
 *   1. Parse command line args / load config
 *   2. Initialize MouseController + KeyboardController
 *   3. Initialize SmoothingFilter with settings
 *   4. Create InputRouter
 *   5. Start IpcServer → binds router as callback
 *   6. Register global hotkeys (Pause/Resume, Emergency Stop)
 *   7. Enter main loop (handles hotkeys + keeps process alive)
 */

#define WIN32_LEAN_AND_MEAN
#define NOMINMAX
#include <windows.h>

#include "pipeline/IpcServer.hpp"
#include "pipeline/InputRouter.hpp"
#include "gesture/GestureEvent.hpp"

#include <iostream>
#include <csignal>
#include <atomic>

// ─────────────────────────────────────────────────────────────────────────────
// Global shutdown flag (set by signal handler or hotkey)
// ─────────────────────────────────────────────────────────────────────────────
static std::atomic<bool> g_running{true};

void signal_handler(int /*sig*/) {
    g_running.store(false);
}

// ─────────────────────────────────────────────────────────────────────────────
// Global hotkey IDs
// ─────────────────────────────────────────────────────────────────────────────
constexpr int HOTKEY_PAUSE    = 1;  // Ctrl+Shift+G — toggle pause
constexpr int HOTKEY_STOP     = 2;  // Ctrl+Shift+Q — emergency stop

int main(int argc, char* argv[]) {
    // TODO: Parse config file (port, sensitivity, hotkeys)
    int  port        = 7878;
    bool start_paused = false;

    std::cout << "[GestureFlow Engine] Starting up...\n";

    // ── Signal handling ──────────────────────────────────────────────────────
    std::signal(SIGINT,  signal_handler);
    std::signal(SIGTERM, signal_handler);

    // ── Create pipeline components ───────────────────────────────────────────
    gestureflow::pipeline::InputRouter router;

    // ── Register global hotkeys ──────────────────────────────────────────────
    RegisterHotKey(nullptr, HOTKEY_PAUSE, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 'G');
    RegisterHotKey(nullptr, HOTKEY_STOP,  MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 'Q');

    // ── Start IPC server ─────────────────────────────────────────────────────
    gestureflow::pipeline::IpcServer ipc_server(
        [&router](gestureflow::gesture::GestureEvent event) {
            router.route(event);
        },
        port
    );

    if (!ipc_server.start()) {
        std::cerr << "[GestureFlow Engine] Failed to start IPC server on port "
                  << port << ". Exiting.\n";
        return 1;
    }

    std::cout << "[GestureFlow Engine] Listening for AI events on port "
              << port << ".\n";
    std::cout << "[GestureFlow Engine] Hotkeys:\n"
              << "  Ctrl+Shift+G — Toggle pause\n"
              << "  Ctrl+Shift+Q — Emergency stop\n";

    // ── Main message loop ────────────────────────────────────────────────────
    MSG msg;
    while (g_running.load()) {
        // Process Windows messages (needed for global hotkeys)
        while (PeekMessage(&msg, nullptr, 0, 0, PM_REMOVE)) {
            if (msg.message == WM_HOTKEY) {
                if (msg.wParam == HOTKEY_PAUSE) {
                    bool current = router.is_enabled();
                    router.set_enabled(!current);
                    std::cout << "[GestureFlow Engine] "
                              << (current ? "PAUSED" : "RESUMED") << "\n";
                } else if (msg.wParam == HOTKEY_STOP) {
                    std::cout << "[GestureFlow Engine] Emergency stop triggered!\n";
                    g_running.store(false);
                }
            }
        }
        Sleep(10); // 10ms poll interval is fine — hotkeys are rare
    }

    // ── Cleanup ──────────────────────────────────────────────────────────────
    std::cout << "[GestureFlow Engine] Shutting down...\n";
    UnregisterHotKey(nullptr, HOTKEY_PAUSE);
    UnregisterHotKey(nullptr, HOTKEY_STOP);
    ipc_server.stop();

    return 0;
}
