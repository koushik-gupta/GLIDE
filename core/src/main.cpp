/**
 * @file main.cpp
 * @brief GLIDE / GestureFlow C++ Native Input Engine entry point.
 *
 * Production responsibilities (§2, §3, §5, §9, Phase 2.2 §7):
 *   1. Establishes Per-Monitor DPI Awareness V2 on Windows before any display
 *      or coordinate-sensitive API calls.
 *   2. Creates the appropriate IInputBackend via BackendFactory.
 *   3. Creates the InputRouter (starts in WAITING_FOR_SESSION, non-injecting).
 *   4. Starts the secure local IpcServer (Named Pipe on Windows, private Unix socket on macOS/Linux).
 *   5. Never falls back to TCP.
 *   6. Propagates truthful backend and router outcomes for every IPC request.
 *   7. Releases all held input on pause, disconnect, watchdog timeout, emergency stop, or shutdown.
 */

#include "pipeline/IpcServer.hpp"
#include "pipeline/InputRouter.hpp"
#include "platform/BackendFactory.hpp"
#include "protocol/MessageEnvelope.hpp"

#include <atomic>
#include <csignal>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <memory>
#include <string>

#if defined(_WIN32)
    #define WIN32_LEAN_AND_MEAN
    #define NOMINMAX
    #include <windows.h>
    #include "platform/windows/Win32Backend.hpp"
#else
    #include <time.h>
#endif

static std::atomic<bool> g_running{true};

void signal_handler(int /*signal*/) {
    g_running.store(false);
}

#if defined(_WIN32)
namespace {
    constexpr int HOTKEY_PAUSE = 1;  // Ctrl+Shift+G
    constexpr int HOTKEY_STOP  = 2;  // Ctrl+Shift+Q
}
#endif

int main(int argc, char* argv[]) {
#if defined(_WIN32)
    // Establish Per-Monitor DPI Awareness V2 at the very start of process execution (§7)
    gestureflow::platform::windows::establish_dpi_awareness();
#endif

    std::string custom_endpoint;
    bool allow_xwayland = false;
    int64_t watchdog_ms = gestureflow::pipeline::IpcServer::DEFAULT_WATCHDOG_MS;

    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--endpoint") == 0 && i + 1 < argc) {
            custom_endpoint = argv[++i];
        } else if (std::strcmp(argv[i], "--allow-xwayland") == 0) {
            allow_xwayland = true;
        } else if (std::strcmp(argv[i], "--watchdog-ms") == 0 && i + 1 < argc) {
            watchdog_ms = std::atoll(argv[++i]);
        }
    }

    std::cout << "[GestureFlow Engine] Starting up...\n";
    std::signal(SIGINT,  signal_handler);
    std::signal(SIGTERM, signal_handler);

    // ── 1. Create backend and router (starts in WAITING_FOR_SESSION, paused) ──
    gestureflow::platform::BackendOptions bopts;
    bopts.allow_xwayland = allow_xwayland;
    auto sel = gestureflow::platform::create_backend(bopts);
    if (sel.kind == gestureflow::platform::BackendKind::Unknown) {
        std::cerr << "[GestureFlow Engine] No usable input backend.\n"
                  << "Reason: " << sel.reason << "\n"
                  << "Engine will accept status/handshake connections and report backend_ready=false.\n";
    }

    gestureflow::pipeline::InputRouter router(
        std::move(sel.backend),
        gestureflow::platform::backend_kind_name(sel.kind),
        sel.reason
    );

    // ── 2. Register Win32 hotkeys (if available) ──────────────────────────────
#if defined(_WIN32)
    bool pause_hotkey_registered = false;
    bool stop_hotkey_registered  = false;
    if (router.backend_ready()) {
        pause_hotkey_registered =
            RegisterHotKey(nullptr, HOTKEY_PAUSE, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 'G') != 0;
        router.set_pause_hotkey_registered(pause_hotkey_registered);
        stop_hotkey_registered =
            RegisterHotKey(nullptr, HOTKEY_STOP,  MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 'Q') != 0;
    }
#endif

    // ── 3. Start secure local IPC server (no TCP fallback) ────────────────────
    gestureflow::pipeline::IpcServer ipc_server(
        router,
        custom_endpoint,
        []() { g_running.store(false); }
    );
    ipc_server.set_watchdog_timeout_ms(watchdog_ms);

    if (!ipc_server.start()) {
        std::cerr << "[GestureFlow Engine] Failed to start secure local IPC server.\n";
        router.shutdown();
        return 1;
    }

    std::cout << "[GestureFlow Engine] IPC endpoint: " << ipc_server.endpoint() << "\n";
    std::cout << "[GestureFlow Engine] Ready (state="
              << gestureflow::pipeline::session_state_str(router.session_state()) << ").\n";
    std::cout.flush();

    // ── 4. Main event loop ────────────────────────────────────────────────────
    while (g_running.load()) {
        if (router.poll_emergency_hotkey() == gestureflow::platform::EmergencyHotkeyAction::EmergencyStop) {
            std::cout << "[GestureFlow Engine] Native emergency stop triggered.\n";
            g_running.store(false);
            break;
        }
#if defined(_WIN32)
        MSG message{};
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
                if (router.is_enabled()) {
                    router.pause_session();
                } else {
                    router.resume_session();
                }
                std::cout << "[GestureFlow Engine] "
                          << (router.is_enabled() ? "RESUMED" : "PAUSED") << "\n";
            } else if (message.wParam == HOTKEY_STOP) {
                std::cout << "[GestureFlow Engine] Emergency stop triggered.\n";
                router.emergency_stop();
                g_running.store(false);
                break;
            }
        }
        Sleep(10);
#else
        struct timespec ts{0, 10'000'000};
        nanosleep(&ts, nullptr);
#endif
    }

    // ── 5. Orderly Shutdown ───────────────────────────────────────────────────
    std::cout << "[GestureFlow Engine] Shutting down...\n";
    router.shutdown();
    ipc_server.stop();

#if defined(_WIN32)
    if (pause_hotkey_registered) UnregisterHotKey(nullptr, HOTKEY_PAUSE);
    if (stop_hotkey_registered)  UnregisterHotKey(nullptr, HOTKEY_STOP);
#endif

    std::cout << "[GestureFlow Engine] Shutdown complete.\n";
    return 0;
}
