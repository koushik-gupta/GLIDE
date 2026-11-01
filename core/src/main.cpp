/**
 * @file main.cpp
 * @brief GestureFlow C++ Engine entry point — platform-neutral.
 *
 * The main function:
 *  1. Creates the appropriate IInputBackend via BackendFactory.
 *  2. Creates the InputRouter (owns the backend).
 *  3. Starts the IpcServer (named pipe on Windows, Unix socket elsewhere).
 *  4. Dispatches incoming messages to the router.
 *  5. Registers platform-specific emergency controls where available.
 *  6. Shuts down in a defined order on SIGINT, SIGTERM, or emergency stop.
 *
 * Platform-specific code is kept minimal here; hotkey registration is
 * Win32-specific and guarded accordingly.
 */

#include "pipeline/IpcServer.hpp"
#include "pipeline/InputRouter.hpp"
#include "platform/BackendFactory.hpp"
#include "protocol/MessageEnvelope.hpp"

#include <atomic>
#include <csignal>
#include <cstdlib>
#include <iostream>
#include <string>
#include <memory>

// Win32 hotkey registration
#if defined(_WIN32)
    #define WIN32_LEAN_AND_MEAN
    #define NOMINMAX
    #include <windows.h>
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

int main() {
    std::cout << "[GestureFlow Engine] Starting up...\n";
    std::signal(SIGINT,  signal_handler);
    std::signal(SIGTERM, signal_handler);

    // ── 1. Create backend and router ─────────────────────────────────────────
    auto sel = gestureflow::platform::create_backend();
    if (sel.kind == gestureflow::platform::BackendKind::Unknown) {
        std::cerr << "[GestureFlow Engine] No usable input backend. "
                  << "Engine cannot start in full mode.\n"
                  << "Reason: " << sel.reason << "\n"
                  << "Engine will accept connections but reject all input commands.\n";
    }

    // InputRouter takes ownership of the backend.
    gestureflow::pipeline::InputRouter router(std::move(sel.backend));

    // ── 2. Register Win32 hotkeys (if available) ──────────────────────────────
    bool pause_hotkey_registered = false;
    bool stop_hotkey_registered  = false;

#if defined(_WIN32)
    if (router.backend_ready()) {
        pause_hotkey_registered =
            RegisterHotKey(nullptr, HOTKEY_PAUSE, MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 'G') != 0;
        stop_hotkey_registered =
            RegisterHotKey(nullptr, HOTKEY_STOP,  MOD_CONTROL | MOD_SHIFT | MOD_NOREPEAT, 'Q') != 0;
    }
    if (!pause_hotkey_registered) {
        std::cerr << "[GestureFlow Engine] Warning: Ctrl+Shift+G could not be registered.\n";
    }
    if (!stop_hotkey_registered) {
        std::cerr << "[GestureFlow Engine] Warning: Ctrl+Shift+Q could not be registered. "
                     "Use Ctrl+C to stop.\n";
    }
#else
    std::cout << "[GestureFlow Engine] Note: global hotkeys are Win32-only. "
                 "Use Ctrl+C or the UI stop control.\n";
#endif

    // ── 3. Start IPC server ───────────────────────────────────────────────────
    // Primary: named pipe (Windows) or Unix socket.
    // Fallback: legacy TCP on port 7878 for the old Python client.
    gestureflow::pipeline::IpcServerCallbacks cbs;

    // Legacy path: flat GestureEvent JSON from old Python client
    cbs.on_gesture_event = [&router](gestureflow::gesture::GestureEvent event) {
        router.route(event);
    };

    // Release-all path: triggered on client disconnect or heartbeat timeout
    cbs.on_release_all = [&router]() {
        router.set_enabled(false);
        router.set_enabled(true);
    };

    // New versioned message path
    cbs.on_message = [&router](const gestureflow::protocol::MessageEnvelope& env) {
        using Type = gestureflow::protocol::MessageType;
        using namespace gestureflow::platform;

        if (!router.backend_ready()) return;

        switch (env.type) {
            case Type::PointerMove:
                router.route_move({env.pointer_move.display_id,
                                   env.pointer_move.x,
                                   env.pointer_move.y});
                break;
            case Type::ButtonSet: {
                MouseButton btn = MouseButton::Left;
                if (env.button_set.button == "right")  btn = MouseButton::Right;
                if (env.button_set.button == "middle") btn = MouseButton::Middle;
                router.route_button(btn, env.button_set.down);
                break;
            }
            case Type::Scroll:
                router.route_scroll(env.scroll.horizontal, env.scroll.vertical);
                break;
            case Type::KeyChord: {
                using namespace gestureflow::platform;
                // Map string key names to SemanticKey
                auto parse_key = [](const std::string& s) -> SemanticKey {
                    if (s == "VirtualDesktopNext") return SemanticKey::VirtualDesktopNext;
                    if (s == "VirtualDesktopPrev") return SemanticKey::VirtualDesktopPrev;
                    if (s == "WindowSwitcher")     return SemanticKey::WindowSwitcher;
                    if (s == "ShowDesktop")        return SemanticKey::ShowDesktop;
                    if (s == "TaskView")           return SemanticKey::TaskView;
                    if (s == "WindowClose")        return SemanticKey::WindowClose;
                    if (s == "Screenshot")         return SemanticKey::Screenshot;
                    if (s == "VolumeUp")           return SemanticKey::VolumeUp;
                    if (s == "VolumeDown")         return SemanticKey::VolumeDown;
                    if (s == "VolumeMute")         return SemanticKey::VolumeMute;
                    if (s == "MediaPlayPause")     return SemanticKey::MediaPlayPause;
                    if (s == "MediaNext")          return SemanticKey::MediaNext;
                    if (s == "MediaPrev")          return SemanticKey::MediaPrev;
                    return SemanticKey::Escape; // safe fallback
                };
                KeyAction ka{};
                ka.key  = parse_key(env.key_chord.key);
                ka.down = true;
                // Modifiers
                for (const auto& ms : env.key_chord.modifiers) {
                    ka.modifiers.push_back(parse_key(ms));
                }
                router.route_key(ka);
                break;
            }
            case Type::InputReleaseAll:
                router.set_enabled(false);
                router.set_enabled(true);
                break;
            case Type::ControlPause:
                router.set_enabled(false);
                break;
            case Type::ControlResume:
                router.set_enabled(true);
                break;
            case Type::Heartbeat:
                break;  // watchdog resets in the listener
            default:
                break;
        }
    };

    gestureflow::pipeline::IpcServer ipc_server(cbs);
    if (!ipc_server.start()) {
        std::cerr << "[GestureFlow Engine] Failed to start IPC server.\n";
        router.set_enabled(false);
        return 1;
    }

    std::cout << "[GestureFlow Engine] IPC endpoint: " << ipc_server.endpoint() << "\n";
    std::cout << "[GestureFlow Engine] Ready.\n";

    // ── 4. Main event loop ────────────────────────────────────────────────────
    while (g_running.load()) {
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
#else
        struct timespec ts{0, 10'000'000};
        nanosleep(&ts, nullptr);
#endif
    }

    // ── 5. Shutdown ───────────────────────────────────────────────────────────
    std::cout << "[GestureFlow Engine] Shutting down...\n";
    router.set_enabled(false);
    ipc_server.stop();

#if defined(_WIN32)
    if (pause_hotkey_registered) UnregisterHotKey(nullptr, HOTKEY_PAUSE);
    if (stop_hotkey_registered)  UnregisterHotKey(nullptr, HOTKEY_STOP);
#endif

    std::cout << "[GestureFlow Engine] Shutdown complete.\n";
    return 0;
}
