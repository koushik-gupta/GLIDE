/**
 * @file tests/test_input_backend.cpp
 * @brief Comprehensive C++ unit & contract tests for FakeBackend, InputRouter,
 *        SessionState safety machine, MessageParser, keyboard chords,
 *        multi-display validation, DisplayMath per-monitor DPI coordinate mapping,
 *        and Linux Wayland/XWayland selection.
 */

#include "platform/FakeBackend.hpp"
#include "platform/BackendFactory.hpp"
#include "platform/DisplayMath.hpp"
#include "platform/detail/ReleaseTracking.hpp"
#include "pipeline/InputRouter.hpp"
#include "pipeline/IpcServer.hpp"
#include "protocol/MessageParser.hpp"
#include "gesture/GestureEvent.hpp"
#if defined(_WIN32)
#include "platform/windows/Win32Backend.hpp"
#endif

#include <cassert>
#include <cmath>
#include <cstdlib>
#include <iostream>
#include <memory>
#include <string>
#include <unordered_set>
#include <vector>

using namespace gestureflow;
using namespace gestureflow::platform;
using namespace gestureflow::pipeline;
using namespace gestureflow::protocol;
using namespace gestureflow::gesture;

static int g_pass = 0;
static int g_fail = 0;

#define ASSERT_TRUE(cond, msg)                                              \
    do {                                                                    \
        if (!(cond)) {                                                      \
            std::cerr << "[FAIL] " << (msg) << " (line " << __LINE__ << ")\n"; \
            ++g_fail;                                                       \
        } else {                                                            \
            std::cout << "[PASS] " << (msg) << "\n";                       \
            ++g_pass;                                                       \
        }                                                                   \
    } while (0)

#define ASSERT_EQ(a, b, msg) ASSERT_TRUE((a) == (b), msg)
#define ASSERT_FALSE(cond, msg) ASSERT_TRUE(!(cond), msg)
#define ASSERT_NEAR(a, b, eps, msg) ASSERT_TRUE(std::abs((a) - (b)) <= (eps), msg)

// ─────────────────────────────────────────────────────────────────────────────
// Helpers
// ─────────────────────────────────────────────────────────────────────────────

static GestureEvent make_event(GestureType type, float x = 0.5f, float y = 0.5f,
                               float conf = 0.9f, int64_t ts = 1000) {
    GestureEvent ev{};
    ev.type          = type;
    ev.cursor_x      = x;
    ev.cursor_y      = y;
    ev.confidence    = conf;
    ev.timestamp_ms  = ts;
    ev.is_right_hand = true;
    return ev;
}

static void activate_router(InputRouter& router, FakeBackend& /*backend*/) {
    router.begin_session("legacy-test-session");
    router.resume_session("legacy-test-session");
    for (int i = 0; i < 10; ++i) {
        router.route(make_event(GestureType::PEACE_SIGN, 0.5f, 0.5f, 0.9f, 100 + i * 120));
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// 1. FakeBackend direct API tests
// ─────────────────────────────────────────────────────────────────────────────

void test_fake_backend_capabilities() {
    FakeBackend b;
    auto caps = b.capabilities();
    ASSERT_TRUE(!caps.empty(), "FakeBackend has capabilities");
    ASSERT_TRUE(b.has(BackendCapability::PointerMove), "FakeBackend: PointerMove capability");
    ASSERT_TRUE(b.has(BackendCapability::LeftButton),  "FakeBackend: LeftButton capability");
    ASSERT_TRUE(b.has(BackendCapability::KeyboardInput), "FakeBackend: KeyboardInput capability");
    ASSERT_TRUE(b.has(BackendCapability::CursorPositionReadback), "FakeBackend: CursorPositionReadback capability");
}

void test_fake_backend_move_to_valid() {
    FakeBackend b;
    auto r = b.move_to({"primary", 0.5, 0.3});
    ASSERT_TRUE(r.is_ok(), "FakeBackend: move_to valid coords succeeds");
    ASSERT_EQ(b.cursor_x(), 0.5, "FakeBackend: cursor_x set correctly");
    ASSERT_EQ(b.cursor_y(), 0.3, "FakeBackend: cursor_y set correctly");
    ASSERT_EQ(b.move_count(), 1, "FakeBackend: move_count incremented");
}

void test_fake_backend_move_to_out_of_bounds() {
    FakeBackend b;
    auto r = b.move_to({"primary", 1.5, 0.3});
    ASSERT_TRUE(r.is_error(), "FakeBackend: move_to out-of-bounds x fails");
    auto r2 = b.move_to({"primary", 0.5, -0.1});
    ASSERT_TRUE(r2.is_error(), "FakeBackend: move_to out-of-bounds y fails");
}

void test_fake_backend_move_by() {
    FakeBackend b;
    auto r = b.move_by(10.0, -5.0);
    ASSERT_TRUE(r.is_ok(), "FakeBackend: move_by succeeds");
    ASSERT_EQ(b.move_count(), 1, "FakeBackend: move_by increments move_count");
}

void test_fake_backend_button_press_release() {
    FakeBackend b;
    ASSERT_TRUE(b.set_button(MouseButton::Left, true).is_ok(), "FakeBackend: left button down ok");
    ASSERT_TRUE(b.is_button_down(MouseButton::Left), "FakeBackend: left button is down");
    ASSERT_EQ(b.button_down_count(), 1, "FakeBackend: button_down_count=1");
    ASSERT_EQ(b.buttons_down_count(), 1u, "FakeBackend: buttons_down_count=1");

    ASSERT_TRUE(b.set_button(MouseButton::Left, false).is_ok(), "FakeBackend: left button up ok");
    ASSERT_FALSE(b.is_button_down(MouseButton::Left), "FakeBackend: left button is up");
    ASSERT_EQ(b.buttons_down_count(), 0u, "FakeBackend: buttons_down_count=0 after release");
}

void test_fake_backend_multiple_buttons() {
    FakeBackend b;
    b.set_button(MouseButton::Left,   true);
    b.set_button(MouseButton::Right,  true);
    b.set_button(MouseButton::Middle, true);
    ASSERT_EQ(b.buttons_down_count(), 3u, "FakeBackend: 3 buttons down");

    b.release_all();
    ASSERT_EQ(b.buttons_down_count(), 0u, "FakeBackend: release_all clears all buttons");
    ASSERT_EQ(b.release_all_count(), 1, "FakeBackend: release_all_count=1");
}

void test_fake_backend_scroll() {
    FakeBackend b;
    auto r = b.scroll(0.0, 1.5);
    ASSERT_TRUE(r.is_ok(), "FakeBackend: scroll ok");
    ASSERT_EQ(b.scroll_count(), 1, "FakeBackend: scroll_count=1");
    ASSERT_EQ(b.last_scroll_v(), 1.5, "FakeBackend: scroll vertical amount");
}

void test_fake_backend_key_press_release() {
    FakeBackend b;
    KeyAction act{SemanticKey::Left, {}, true, false};
    ASSERT_TRUE(b.key_action(act).is_ok(), "FakeBackend: key_action press ok");
    ASSERT_TRUE(b.is_key_down(SemanticKey::Left), "FakeBackend: Left key is down");
    ASSERT_EQ(b.key_down_count(), 1, "FakeBackend: key_down_count=1");

    KeyAction rel{SemanticKey::Left, {}, false, false};
    b.key_action(rel);
    ASSERT_FALSE(b.is_key_down(SemanticKey::Left), "FakeBackend: Left key released");
}

void test_fake_backend_release_all_clears_keys_and_buttons() {
    FakeBackend b;
    b.set_button(MouseButton::Left, true);
    b.set_button(MouseButton::Right, true);
    b.key_action({SemanticKey::LeftControl, {}, true, false});
    b.key_action({SemanticKey::Left,        {}, true, false});

    ASSERT_EQ(b.buttons_down_count(), 2u, "FakeBackend: 2 buttons before release_all");
    ASSERT_EQ(b.keys_down_count(),    2u, "FakeBackend: 2 keys before release_all");

    b.release_all();
    ASSERT_EQ(b.buttons_down_count(), 0u, "FakeBackend: buttons cleared by release_all");
    ASSERT_EQ(b.keys_down_count(),    0u, "FakeBackend: keys cleared by release_all");
}

void test_fake_backend_permission_denied() {
    FakeBackend::Config cfg;
    cfg.permission_denied = true;
    FakeBackend b(cfg);
    ASSERT_TRUE(b.capabilities().empty(), "FakeBackend: permission_denied -> empty capabilities");
}

void test_fake_backend_fail_move_to() {
    FakeBackend::Config cfg;
    cfg.fail_move_to = true;
    FakeBackend b(cfg);
    auto r = b.move_to({"primary", 0.5, 0.5});
    ASSERT_TRUE(r.is_error(), "FakeBackend: fail_move_to -> error");
}

void test_fake_backend_fail_set_button() {
    FakeBackend::Config cfg;
    cfg.fail_set_button = true;
    FakeBackend b(cfg);
    auto r = b.set_button(MouseButton::Left, true);
    ASSERT_TRUE(r.is_error(), "FakeBackend: fail_set_button -> error");
    ASSERT_EQ(b.buttons_down_count(), 0u, "FakeBackend: no button recorded on failed press");
}

void test_fake_backend_displays() {
    FakeBackend b;
    auto r = b.displays();
    ASSERT_TRUE(r.is_ok(), "FakeBackend: displays() ok");
    ASSERT_FALSE(r.value().empty(), "FakeBackend: at least one display");
    ASSERT_EQ(r.value().front().id, std::string("primary"), "FakeBackend: display id=primary");
}

// ─────────────────────────────────────────────────────────────────────────────
// 2. Stage 1 & Stage 3: Safety State Machine & InputRouter Validation Tests
// ─────────────────────────────────────────────────────────────────────────────

void test_router_initially_disabled_backend_controls_input() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    // Engine startup begins in WAITING_FOR_SESSION and non-injecting state
    ASSERT_EQ(router.session_state(), SessionState::WAITING_FOR_SESSION,
              "Router: starts in WAITING_FOR_SESSION");
    ASSERT_FALSE(router.is_enabled(), "Router: starts disabled (non-injecting)");

    router.route(make_event(GestureType::POINT, 0.5f, 0.5f, 0.9f, 1000));
    ASSERT_EQ(backend->move_count(), 0, "Router: POINT in WAITING_FOR_SESSION causes no movement");

    auto mv = router.route_move({"primary", 0.5, 0.5});
    ASSERT_TRUE(mv.is_error(), "Router: route_move rejected before session resume");
    ASSERT_EQ(mv.status(), ResultStatus::PAUSED, "Router: route_move returns PAUSED status");
    ASSERT_EQ(backend->move_count(), 0, "Router: no backend move before resume");
}

void test_router_begin_session_fails_closed_when_release_fails() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    ASSERT_TRUE(router.begin_session("old-session").is_ok(),
                "BeginSession safety: initial handshake succeeds");
    ASSERT_TRUE(router.resume_session("old-session").is_ok(),
                "BeginSession safety: initial session resumes");
    ASSERT_TRUE(router.route_button(MouseButton::Left, true, "old-session").is_ok(),
                "BeginSession safety: old session holds a button");
    backend->config().fail_release_all_times = 1;

    auto replacement = router.begin_session("new-session");
    ASSERT_TRUE(replacement.is_error(),
                "BeginSession safety: replacement rejected when old input release fails");
    ASSERT_EQ(replacement.status(), ResultStatus::BACKEND_FAILURE,
              "BeginSession safety: failed cleanup reports BACKEND_FAILURE");
    ASSERT_EQ(router.session_state(), SessionState::ERROR,
              "BeginSession safety: router enters ERROR after failed cleanup");
    ASSERT_FALSE(router.is_enabled(),
                 "BeginSession safety: router remains disabled after failed cleanup");
    ASSERT_TRUE(backend->is_button_down(MouseButton::Left),
                "BeginSession safety: backend retains failed release tracking");
    ASSERT_TRUE(router.active_session_id().empty(),
                "BeginSession safety: old session invalidated and no new session activated");

    ASSERT_TRUE(router.release_all().is_ok(),
                "BeginSession safety: explicit cleanup retry succeeds");
    ASSERT_FALSE(backend->is_button_down(MouseButton::Left),
                 "BeginSession safety: cleanup retry releases the held button");
    ASSERT_TRUE(router.begin_session("new-session").is_ok(),
                "BeginSession safety: new handshake succeeds after cleanup retry");
    ASSERT_EQ(router.session_state(), SessionState::SESSION_READY_PAUSED,
              "BeginSession safety: recovered handshake starts paused");
}

void test_router_session_state_machine_full_lifecycle() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    // 1. Startup without client: WAITING_FOR_SESSION
    ASSERT_EQ(router.session_state(), SessionState::WAITING_FOR_SESSION,
              "StateMachine: starts in WAITING_FOR_SESSION");
    ASSERT_TRUE(router.resume_session().is_error(),
                "StateMachine: cannot resume before session handshake");

    // 2. Initial session handshake -> SESSION_READY_PAUSED
    auto hs = router.begin_session("sess-1");
    ASSERT_TRUE(hs.is_ok(), "StateMachine: begin_session('sess-1') succeeds");
    ASSERT_EQ(router.session_state(), SessionState::SESSION_READY_PAUSED,
              "StateMachine: handshake enters SESSION_READY_PAUSED");
    ASSERT_FALSE(router.is_enabled(), "StateMachine: remains paused after handshake");

    // 3. Input commands rejected while in SESSION_READY_PAUSED
    auto paused_move = router.route_move({"primary", 0.4, 0.4}, "sess-1");
    ASSERT_TRUE(paused_move.is_error(), "StateMachine: move rejected while paused");
    ASSERT_EQ(paused_move.status(), ResultStatus::PAUSED, "StateMachine: status is PAUSED");
    ASSERT_EQ(backend->move_count(), 0, "StateMachine: 0 moves reached backend while paused");

    // 4. Explicit resume -> SESSION_ACTIVE
    auto res = router.resume_session("sess-1");
    ASSERT_TRUE(res.is_ok(), "StateMachine: explicit resume_session('sess-1') succeeds");
    ASSERT_EQ(router.session_state(), SessionState::SESSION_ACTIVE,
              "StateMachine: state is SESSION_ACTIVE after resume");
    ASSERT_TRUE(router.is_enabled(), "StateMachine: router is enabled after resume");

    // 5. Commands with wrong session_id rejected even when active
    auto bad_sess = router.route_move({"primary", 0.4, 0.4}, "wrong-session");
    ASSERT_TRUE(bad_sess.is_error(), "StateMachine: wrong session_id rejected");
    ASSERT_EQ(bad_sess.status(), ResultStatus::INVALID_SESSION,
              "StateMachine: wrong session_id returns INVALID_SESSION");
    ASSERT_EQ(backend->move_count(), 0, "StateMachine: wrong session_id did not move cursor");

    // 6. Valid command in SESSION_ACTIVE succeeds
    auto ok_move = router.route_move({"primary", 0.4, 0.4}, "sess-1");
    ASSERT_TRUE(ok_move.is_ok(), "StateMachine: valid move in SESSION_ACTIVE succeeds");
    ASSERT_EQ(backend->move_count(), 1, "StateMachine: move reached backend");

    // 7. release_all() is idempotent and does NOT change pause/active state
    router.route_button(MouseButton::Left, true, "sess-1");
    ASSERT_TRUE(backend->is_button_down(MouseButton::Left), "StateMachine: button pressed");
    ASSERT_TRUE(router.route_release_all("sess-1").is_ok(), "StateMachine: first release_all ok");
    ASSERT_TRUE(router.route_release_all("sess-1").is_ok(), "StateMachine: second release_all idempotent");
    ASSERT_FALSE(backend->is_button_down(MouseButton::Left), "StateMachine: button released");

    // 8. Explicit pause -> SESSION_READY_PAUSED and releases held state
    router.route_button(MouseButton::Right, true, "sess-1");
    ASSERT_TRUE(router.pause_session("sess-1").is_ok(), "StateMachine: pause_session ok");
    ASSERT_EQ(router.session_state(), SessionState::SESSION_READY_PAUSED,
              "StateMachine: pause transitions to SESSION_READY_PAUSED");
    ASSERT_FALSE(backend->is_button_down(MouseButton::Right),
                 "StateMachine: pause releases held right button");

    // Calling release_all while paused must NEVER re-enable input!
    router.route_release_all("sess-1");
    ASSERT_EQ(router.session_state(), SessionState::SESSION_READY_PAUSED,
              "StateMachine: release_all while paused keeps state SESSION_READY_PAUSED");
    ASSERT_FALSE(router.is_enabled(), "StateMachine: release_all does NOT re-enable router");
    ASSERT_TRUE(router.route_move({"primary", 0.2, 0.2}, "sess-1").is_error(),
                "StateMachine: move after release_all while paused is still blocked");

    // 9. Disconnect while dragging and holding a key
    router.resume_session("sess-1");
    router.route_button(MouseButton::Left, true, "sess-1");
    router.route_key({SemanticKey::LeftShift, {}, true, false}, "sess-1");
    ASSERT_TRUE(backend->is_button_down(MouseButton::Left), "Disconnect setup: left button held");
    ASSERT_TRUE(backend->is_key_down(SemanticKey::LeftShift), "Disconnect setup: shift key held");

    router.on_disconnect("sess-1");
    ASSERT_EQ(router.session_state(), SessionState::DISCONNECTED,
              "StateMachine: on_disconnect enters DISCONNECTED");
    ASSERT_FALSE(router.is_enabled(), "StateMachine: on_disconnect disables input");
    ASSERT_EQ(backend->buttons_down_count(), 0u, "StateMachine: on_disconnect releases all buttons");
    ASSERT_EQ(backend->keys_down_count(), 0u, "StateMachine: on_disconnect releases all keys");

    // Cannot resume without a new session handshake, and cannot reuse old session_id
    ASSERT_TRUE(router.resume_session("sess-1").is_error(),
                "StateMachine: cannot resume after disconnect without new handshake");
    ASSERT_TRUE(router.begin_session("sess-1").is_error(),
                "StateMachine: reusing old invalidated session_id is rejected");
    ASSERT_TRUE(router.route_move({"primary", 0.5, 0.5}, "sess-1").is_error(),
                "StateMachine: old session commands rejected after disconnect");

    // 10. Reconnection with new session_id starts paused
    ASSERT_TRUE(router.begin_session("sess-2").is_ok(),
                "StateMachine: new session 'sess-2' handshake succeeds");
    ASSERT_EQ(router.session_state(), SessionState::SESSION_READY_PAUSED,
              "StateMachine: reconnect starts in SESSION_READY_PAUSED (not auto-resumed)");
    ASSERT_TRUE(router.route_move({"primary", 0.5, 0.5}, "sess-2").is_error(),
                "StateMachine: reconnect without explicit resume blocks input");
    ASSERT_TRUE(router.route_move({"primary", 0.5, 0.5}, "sess-1").is_error(),
                "StateMachine: old session 'sess-1' still rejected after 'sess-2' begins");

    // 11. Watchdog timeout while active
    ASSERT_TRUE(router.resume_session("sess-2").is_ok(), "StateMachine: resume 'sess-2' ok");
    router.route_button(MouseButton::Left, true, "sess-2");
    router.route_key({SemanticKey::LeftControl, {}, true, false}, "sess-2");
    router.on_watchdog_timeout("sess-2");
    ASSERT_EQ(router.session_state(), SessionState::WATCHDOG_TRIGGERED,
              "StateMachine: watchdog timeout enters WATCHDOG_TRIGGERED");
    ASSERT_EQ(backend->buttons_down_count(), 0u, "StateMachine: watchdog releases held buttons");
    ASSERT_EQ(backend->keys_down_count(), 0u, "StateMachine: watchdog releases held keys");
    ASSERT_TRUE(router.resume_session("sess-2").is_error(),
                "StateMachine: cannot auto-resume after watchdog timeout");

    // 12. Emergency stop -> STOPPED
    router.begin_session("sess-3");
    router.resume_session("sess-3");
    router.route_button(MouseButton::Left, true, "sess-3");
    router.emergency_stop();
    ASSERT_EQ(router.session_state(), SessionState::STOPPED,
              "StateMachine: emergency_stop enters STOPPED");
    ASSERT_EQ(backend->buttons_down_count(), 0u,
              "StateMachine: emergency_stop releases all buttons");
    ASSERT_TRUE(router.begin_session("sess-4").is_error(),
                "StateMachine: cannot start new session after emergency_stop");
}

void test_router_confidence_guard_rejects_low_confidence() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    activate_router(router, *backend);
    router.route(make_event(GestureType::POINT, 0.5f, 0.5f, 0.5f, 2000));
    ASSERT_EQ(backend->move_count(), 0, "Router: low-confidence POINT rejected");
}

void test_router_invalid_coordinates_rejected() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    activate_router(router, *backend);
    router.route(make_event(GestureType::POINT, 1.5f, 0.5f, 0.9f, 2000));
    ASSERT_EQ(backend->move_count(), 0, "Router: invalid cursor_x rejected");

    router.route(make_event(GestureType::POINT, 0.5f, -0.1f, 0.9f, 2001));
    ASSERT_EQ(backend->move_count(), 0, "Router: invalid cursor_y rejected");
}

void test_router_release_all_on_set_enabled_false() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    router.set_enabled(true);
    int rel_before = backend->release_all_count();
    backend->set_button(MouseButton::Left, true);
    ASSERT_TRUE(backend->is_button_down(MouseButton::Left), "Setup: left button is down");

    router.set_enabled(false);
    ASSERT_EQ(backend->release_all_count(), rel_before + 1, "Router: set_enabled(false) calls release_all");
    ASSERT_FALSE(backend->is_button_down(MouseButton::Left), "Router: left button released");
}

void test_router_release_all_on_shutdown() {
    auto observer = std::make_shared<FakeBackendObserver>();
    FakeBackend::Config config;
    config.observer = observer;

    auto backend_ptr = std::make_unique<FakeBackend>(std::move(config));
    backend_ptr->set_button(MouseButton::Left, true);
    backend_ptr->key_action({SemanticKey::LeftControl, {}, true, false});

    {
        InputRouter router(std::move(backend_ptr));
    }

    ASSERT_EQ(observer->release_all_calls.load(std::memory_order_relaxed), 1u,
              "Router: destructor calls release_all exactly once");
    ASSERT_EQ(observer->buttons_down_after_release.load(std::memory_order_relaxed), 0u,
              "Router: destructor releases held buttons");
    ASSERT_EQ(observer->keys_down_after_release.load(std::memory_order_relaxed), 0u,
              "Router: destructor releases held keys");
}

void test_router_route_move_direct_dispatch() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    router.begin_session("s1");
    router.resume_session("s1");
    auto r = router.route_move({"primary", 0.6, 0.4}, "s1");
    ASSERT_TRUE(r.is_ok(), "Router: route_move returns ok when session is active");
    ASSERT_EQ(backend->move_count(), 1, "Router: route_move calls backend move_to");

    // Unknown display must be rejected by InputRouter validation boundary
    auto bad_disp = router.route_move({"nonexistent_display", 0.5, 0.5}, "s1");
    ASSERT_TRUE(bad_disp.is_error(), "Router: route_move rejects unknown display_id");
    ASSERT_EQ(bad_disp.status(), ResultStatus::INVALID_REQUEST, "Router: unknown display status=INVALID_REQUEST");
}

void test_router_route_button_direct_dispatch() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    router.begin_session("s1");
    router.resume_session("s1");
    ASSERT_TRUE(router.route_button(MouseButton::Left, true, "s1").is_ok(),
                "Router: route_button(left, true) ok");
    ASSERT_TRUE(backend->is_button_down(MouseButton::Left),
                "Router: route_button(left, true) presses button");
    ASSERT_TRUE(router.route_button(MouseButton::Left, false, "s1").is_ok(),
                "Router: route_button(left, false) ok");
    ASSERT_FALSE(backend->is_button_down(MouseButton::Left),
                 "Router: route_button(left, false) releases button");
}

void test_router_route_scroll_direct_dispatch() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    router.begin_session("s1");
    router.resume_session("s1");
    ASSERT_TRUE(router.route_scroll(0.0, 2.0, "s1").is_ok(), "Router: route_scroll valid ok");
    ASSERT_EQ(backend->scroll_count(), 1, "Router: route_scroll calls backend scroll");
    ASSERT_EQ(backend->last_scroll_v(), 2.0, "Router: scroll vertical amount correct");

    // Out-of-bounds scroll rejected
    auto bad_scroll = router.route_scroll(0.0, 25.0, "s1");
    ASSERT_TRUE(bad_scroll.is_error(), "Router: out-of-bounds scroll rejected");
    ASSERT_EQ(bad_scroll.status(), ResultStatus::INVALID_REQUEST, "Router: scroll status=INVALID_REQUEST");
}

void test_router_backend_error_propagation() {
    FakeBackend::Config cfg;
    cfg.fail_move_to    = true;
    cfg.fail_set_button = true;
    cfg.fail_scroll     = true;
    cfg.fail_key_action = true;
    auto backend_ptr = std::make_unique<FakeBackend>(cfg);
    InputRouter router(std::move(backend_ptr));

    router.begin_session("s1");
    router.resume_session("s1");

    auto rm = router.route_move({"primary", 0.5, 0.5}, "s1");
    ASSERT_TRUE(rm.is_error(), "ErrorProp: backend move failure propagated");
    ASSERT_EQ(rm.status(), ResultStatus::BACKEND_FAILURE, "ErrorProp: move status=BACKEND_FAILURE");

    auto rb = router.route_button(MouseButton::Left, true, "s1");
    ASSERT_TRUE(rb.is_error(), "ErrorProp: backend button failure propagated");
    ASSERT_EQ(rb.status(), ResultStatus::BACKEND_FAILURE, "ErrorProp: button status=BACKEND_FAILURE");

    auto rs = router.route_scroll(0.0, 1.0, "s1");
    ASSERT_TRUE(rs.is_error(), "ErrorProp: backend scroll failure propagated");
    ASSERT_EQ(rs.status(), ResultStatus::BACKEND_FAILURE, "ErrorProp: scroll status=BACKEND_FAILURE");

    auto rk = router.route_key({SemanticKey::Enter, {}, true, true}, "s1");
    ASSERT_TRUE(rk.is_error(), "ErrorProp: backend key failure propagated");
    ASSERT_EQ(rk.status(), ResultStatus::BACKEND_FAILURE, "ErrorProp: key status=BACKEND_FAILURE");
}

void test_router_disabled_blocks_direct_dispatch() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    router.begin_session("s1");
    router.set_enabled(false);
    ASSERT_TRUE(router.route_move({"primary", 0.5, 0.5}, "s1").is_error(),
                "Router: disabled router blocks route_move");
    ASSERT_EQ(backend->move_count(), 0, "Router: disabled router move_count=0");

    ASSERT_TRUE(router.route_button(MouseButton::Left, true, "s1").is_error(),
                "Router: disabled router blocks route_button");
    ASSERT_EQ(backend->button_down_count(), 0, "Router: disabled router button_down_count=0");
}

void test_router_backend_ready() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    InputRouter router(std::move(backend_ptr));
    ASSERT_TRUE(router.backend_ready(), "Router: backend_ready() returns true with FakeBackend");
}

void test_router_backend_not_ready_permission_denied() {
    FakeBackend::Config cfg;
    cfg.permission_denied = true;
    auto backend_ptr = std::make_unique<FakeBackend>(cfg);
    InputRouter router(std::move(backend_ptr));
    ASSERT_FALSE(router.backend_ready(),
                 "Router: backend_ready() false when permission denied");
    router.begin_session("s1");
    auto res = router.resume_session("s1");
    ASSERT_TRUE(res.is_error(), "Router: resume_session fails when permission denied");
    ASSERT_EQ(res.status(), ResultStatus::PERMISSION_DENIED, "Router: resume status=PERMISSION_DENIED");
}

// ─────────────────────────────────────────────────────────────────────────────
// 3. Stage 5 & Stage 7: Strict MessageParser & Keyboard Chord Tests
// ─────────────────────────────────────────────────────────────────────────────

void test_message_parser_strict_validation() {
    // 1. Valid pointer.move
    auto pm = parse_message(R"({"protocol_version":1,"session_id":"s1","sequence":1,"type":"pointer.move","payload":{"display_id":"primary","x":0.25,"y":0.75,"source":"hand"}})");
    ASSERT_TRUE(pm.ok, "Parser: valid pointer.move accepted");
    ASSERT_EQ(pm.envelope.pointer_move.x, 0.25, "Parser: pointer.move x=0.25");
    ASSERT_EQ(pm.envelope.pointer_move.y, 0.75, "Parser: pointer.move y=0.75");

    // 2. Missing boolean in button.set must be rejected (never treated as release)
    auto bs_missing = parse_message(R"({"protocol_version":1,"session_id":"s1","sequence":2,"type":"button.set","payload":{"button":"left"}})");
    ASSERT_FALSE(bs_missing.ok, "Parser: button.set missing 'down' boolean is rejected");

    auto bs_nonbool = parse_message(R"({"protocol_version":1,"session_id":"s1","sequence":2,"type":"button.set","payload":{"button":"left","down":0}})");
    ASSERT_FALSE(bs_nonbool.ok, "Parser: button.set integer 'down':0 is rejected");

    // 3. Malformed or out-of-range scroll must be rejected (never silently converted to 0)
    auto sc_bad = parse_message(R"({"protocol_version":1,"session_id":"s1","sequence":3,"type":"scroll","payload":{"vertical":"not_a_number"}})");
    ASSERT_FALSE(sc_bad.ok, "Parser: non-numeric scroll is rejected");

    auto sc_empty = parse_message(R"({"protocol_version":1,"session_id":"s1","sequence":3,"type":"scroll","payload":{}})");
    ASSERT_FALSE(sc_empty.ok, "Parser: empty scroll payload is rejected");

    auto sc_oob = parse_message(R"({"protocol_version":1,"session_id":"s1","sequence":3,"type":"scroll","payload":{"vertical":15.0}})");
    ASSERT_FALSE(sc_oob.ok, "Parser: out-of-bounds scroll (>10.0) is rejected");

    // 4. Unknown key in key.chord must be rejected (never mapped to Escape)
    auto kc_unknown = parse_message(R"({"protocol_version":1,"session_id":"s1","sequence":4,"type":"key.chord","payload":{"key":"NonExistentKeyXYZ","modifiers":[]}})");
    ASSERT_FALSE(kc_unknown.ok, "Parser: unknown key in key.chord is rejected");

    // 5. Valid key.chord with modifiers array parsed properly
    auto kc_valid = parse_message(R"({"protocol_version":1,"session_id":"s1","sequence":5,"type":"key.chord","payload":{"key":"Left","modifiers":["Alt","Shift"]}})");
    ASSERT_TRUE(kc_valid.ok, "Parser: valid key.chord Alt+Shift+Left accepted");
    ASSERT_EQ(kc_valid.envelope.key_chord.parsed_key, SemanticKey::Left, "Parser: parsed_key=Left");
    ASSERT_EQ(kc_valid.envelope.key_chord.parsed_modifiers.size(), 2u, "Parser: 2 modifiers parsed");
    ASSERT_EQ(kc_valid.envelope.key_chord.parsed_modifiers[0], SemanticKey::LeftAlt, "Parser: mod[0]=LeftAlt");
    ASSERT_EQ(kc_valid.envelope.key_chord.parsed_modifiers[1], SemanticKey::LeftShift, "Parser: mod[1]=LeftShift");

    // 6. Duplicate modifiers or non-modifier key in modifiers array rejected
    auto kc_dup = parse_message(R"({"protocol_version":1,"session_id":"s1","sequence":6,"type":"key.chord","payload":{"key":"Tab","modifiers":["Alt","LeftAlt"]}})");
    ASSERT_FALSE(kc_dup.ok, "Parser: duplicate modifiers in key.chord rejected");

    auto kc_nonmod = parse_message(R"({"protocol_version":1,"session_id":"s1","sequence":7,"type":"key.chord","payload":{"key":"Tab","modifiers":["Enter"]}})");
    ASSERT_FALSE(kc_nonmod.ok, "Parser: non-modifier key in modifiers array rejected");

    // 7. Invalid UTF-8 rejected
    std::string bad_utf8 = "{\"protocol_version\":1,\"session_id\":\"s1\",\"sequence\":1,\"type\":\"control.pause\",\"payload\":{\"x\":\"\xFF\xFE\"}}";
    auto utf8_res = parse_message(bad_utf8);
    ASSERT_FALSE(utf8_res.ok, "Parser: invalid UTF-8 byte sequence rejected");

    // 8. Safe JSON escaping of error responses
    std::string resp = build_status_response_json(
        "sess-\"quote\"", 42, "key.chord", ResultStatus::INVALID_REQUEST,
        "Bad key: \"foo\\bar\"\nnewline"
    );
    auto resp_parsed = parse_message(resp.substr(0, resp.size() - 1));
    ASSERT_TRUE(resp_parsed.ok, "Parser: escaped error response is valid parseable JSON");
}

void test_sequence_validation_monotonicity() {
    int64_t last_seq = 0;

    ASSERT_TRUE(check_sequence(1, last_seq),
                "Sequence: first positive sequence is accepted");
    ASSERT_EQ(last_seq, 1, "Sequence: accepted value updates last_seq");

    ASSERT_TRUE(check_sequence(4, last_seq),
                "Sequence: larger sequence is accepted");
    ASSERT_EQ(last_seq, 4, "Sequence: larger accepted value updates last_seq");

    ASSERT_FALSE(check_sequence(4, last_seq),
                 "Sequence: duplicate sequence is rejected");
    ASSERT_EQ(last_seq, 4, "Sequence: duplicate rejection preserves last_seq");

    ASSERT_FALSE(check_sequence(3, last_seq),
                 "Sequence: stale sequence is rejected");
    ASSERT_EQ(last_seq, 4, "Sequence: stale rejection preserves last_seq");

    ASSERT_FALSE(check_sequence(0, last_seq),
                 "Sequence: zero sequence is rejected after session start");
    ASSERT_EQ(last_seq, 4, "Sequence: zero rejection preserves last_seq");

    ASSERT_FALSE(check_sequence(-1, last_seq),
                 "Sequence: negative sequence is rejected");
    ASSERT_EQ(last_seq, 4, "Sequence: negative rejection preserves last_seq");

    ASSERT_TRUE(check_sequence(5, last_seq),
                "Sequence: next increasing sequence is accepted after rejections");
    ASSERT_EQ(last_seq, 5, "Sequence: accepted sequence advances after rejections");
}

void test_keyboard_chords_and_error_rollback() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    router.begin_session("kbd-sess");
    router.resume_session("kbd-sess");

    // Test Alt+Left, Alt+Right, Ctrl+Shift+Tab, Enter, Escape, Backspace vs Delete, F1-F12
    const std::vector<KeyAction> chords = {
        {SemanticKey::Left,      {SemanticKey::LeftAlt}, true, true},
        {SemanticKey::Right,     {SemanticKey::LeftAlt}, true, true},
        {SemanticKey::Tab,       {SemanticKey::LeftControl, SemanticKey::LeftShift}, true, true},
        {SemanticKey::Enter,     {}, true, true},
        {SemanticKey::Escape,    {}, true, true},
        {SemanticKey::Backspace, {}, true, true},
        {SemanticKey::Delete,    {}, true, true},
        {SemanticKey::F1,        {}, true, true},
        {SemanticKey::F12,       {}, true, true},
    };

    for (const auto& c : chords) {
        auto r = router.route_key(c, "kbd-sess");
        ASSERT_TRUE(r.is_ok(), "Chord: valid keyboard chord succeeds");
        ASSERT_EQ(backend->keys_down_count(), 0u, "Chord: no keys left held after atomic chord");
    }
    ASSERT_EQ(backend->chord_count(), static_cast<int>(chords.size()), "Chord: all chords executed");

    // Verify deterministic press/release order for Ctrl+Shift+Tab
    backend->clear_calls();
    router.route_key({SemanticKey::Tab, {SemanticKey::LeftControl, SemanticKey::LeftShift}, true, true}, "kbd-sess");
    auto calls = backend->calls_snapshot();
    // Expect: key_action, mod_down(Ctrl), mod_down(Shift), key_down(Tab), key_up(Tab), mod_up(Shift), mod_up(Ctrl)
    ASSERT_EQ(calls.size(), 7u, "Chord order: 7 recorded steps for 2-modifier chord");
    if (calls.size() == 7u) {
        ASSERT_EQ(calls[1].method, std::string("mod_down"), "Chord order: step 1 mod_down Ctrl");
        ASSERT_EQ(calls[2].method, std::string("mod_down"), "Chord order: step 2 mod_down Shift");
        ASSERT_EQ(calls[3].method, std::string("key_down"), "Chord order: step 3 key_down Tab");
        ASSERT_EQ(calls[4].method, std::string("key_up"),   "Chord order: step 4 key_up Tab");
        ASSERT_EQ(calls[5].method, std::string("mod_up"),   "Chord order: step 5 mod_up Shift (reverse)");
        ASSERT_EQ(calls[6].method, std::string("mod_up"),   "Chord order: step 6 mod_up Ctrl (reverse)");
        ASSERT_EQ(calls[1].args, calls[6].args, "Chord order: first pressed modifier is last released");
        ASSERT_EQ(calls[2].args, calls[5].args, "Chord order: second pressed modifier is first released");
    }

    // Failure while pressing main key must roll back already-pressed modifiers
    backend->config().fail_key_action = true;
    auto fail_main = router.route_key(
        {SemanticKey::Left, {SemanticKey::LeftControl, SemanticKey::LeftAlt}, true, true},
        "kbd-sess"
    );
    ASSERT_TRUE(fail_main.is_error(), "Chord rollback: failure pressing main key returns error");
    ASSERT_EQ(backend->keys_down_count(), 0u, "Chord rollback: modifiers released after main key failure");
    backend->config().fail_key_action = false;

    // Failure while pressing a modifier must roll back earlier modifiers
    backend->config().fail_modifier_press = true;
    auto fail_mod = router.route_key(
        {SemanticKey::Left, {SemanticKey::LeftControl, SemanticKey::LeftAlt}, true, true},
        "kbd-sess"
    );
    ASSERT_TRUE(fail_mod.is_error(), "Chord rollback: failure pressing modifier returns error");
    ASSERT_EQ(backend->keys_down_count(), 0u, "Chord rollback: no modifier stuck after modifier failure");
    backend->config().fail_modifier_press = false;

    // Failure while releasing main key must still release modifiers
    backend->config().fail_key_release = true;
    auto fail_rel = router.route_key(
        {SemanticKey::Left, {SemanticKey::LeftAlt}, true, true},
        "kbd-sess"
    );
    ASSERT_TRUE(fail_rel.is_error(), "Chord rollback: failure releasing main key returns error");

    // The main-key KEYUP failed, so it must remain tracked for a later retry.
    ASSERT_TRUE(
        backend->is_key_down(SemanticKey::Left),
        "Chord rollback: failed main-key release remains tracked"
    );
    // The modifier KEYUP succeeded, so it must no longer be tracked.
    ASSERT_FALSE(
        backend->is_key_down(SemanticKey::LeftAlt),
        "Chord rollback: successfully released modifier is untracked"
    );
    ASSERT_EQ(
        backend->keys_down_count(), 1u,
        "Chord rollback: only failed main-key release remains tracked"
    );

    // Clear the injected failure and verify emergency cleanup retries the key.
    backend->config().fail_key_release = false;
    auto retry = backend->release_all();
    ASSERT_TRUE(
        retry.is_ok(),
        "Chord rollback: release_all retries outstanding main-key release"
    );
    ASSERT_EQ(
        backend->keys_down_count(), 0u,
        "Chord rollback: all keys released after successful retry"
    );
}

// ─────────────────────────────────────────────────────────────────────────────
// 4. Multi-display & Cursor Telemetry Tests (§11, §12)
// ─────────────────────────────────────────────────────────────────────────────

void test_fake_backend_multi_display() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* b = backend_ptr.get();
    std::vector<DisplayInfo> displays = {
        {"primary",   0.0,    0.0,   1920.0, 1080.0, 1.0, true},
        {"secondary", 1920.0, -120.0, 2560.0, 1440.0, 2.0, false},
    };
    b->set_fake_displays(displays);

    InputRouter router(std::move(backend_ptr));
    router.begin_session("disp-sess");
    router.resume_session("disp-sess");

    auto r = router.displays();
    ASSERT_TRUE(r.is_ok(), "MultiDisplay: router.displays() ok");
    ASSERT_EQ(r.value().size(), 2u, "MultiDisplay: has 2 entries");
    ASSERT_EQ(r.value()[1].id, std::string("secondary"), "MultiDisplay: second display id");
    ASSERT_EQ(r.value()[1].scale_factor, 2.0, "MultiDisplay: HiDPI scale factor");

    ASSERT_TRUE(router.route_move({"secondary", 0.75, 0.25}, "disp-sess").is_ok(),
                "MultiDisplay: route_move to secondary display succeeds");
    auto tel = router.query_cursor();
    ASSERT_TRUE(tel.is_ok(), "MultiDisplay: query_cursor succeeds");
    ASSERT_EQ(tel.value().display_id, std::string("secondary"),
              "MultiDisplay: cursor telemetry reports secondary display");
    ASSERT_EQ(tel.value().normalized_x, 0.75, "MultiDisplay: cursor telemetry x=0.75");
    ASSERT_EQ(tel.value().normalized_y, 0.25, "MultiDisplay: cursor telemetry y=0.25");
}

void test_fake_backend_move_to_secondary_display() {
    FakeBackend b;
    auto r = b.move_to({"secondary", 0.5, 0.5});
    ASSERT_TRUE(r.is_ok(), "FakeBackend: move_to secondary display ok");
}

// ─────────────────────────────────────────────────────────────────────────────
// 4b. Phase 2.2 §7: Per-Monitor DPI & Multi-Monitor Coordinate Math Tests
// ─────────────────────────────────────────────────────────────────────────────

void test_display_math_per_monitor_dpi_and_virtual_desktop() {
    // 1. Single monitor at 100% DPI (1920x1080 @ scale 1.0)
    {
        std::vector<DisplayInfo> single_100 = {
            {"primary", 0.0, 0.0, 1920.0, 1080.0, 1.0, true},
        };
        auto mapped = map_target_to_sendinput({"primary", 0.5, 0.5}, single_100);
        ASSERT_TRUE(mapped.is_ok(), "DPI 100%: map_target_to_sendinput succeeds");
        ASSERT_EQ(mapped.value().pixel_x, 960, "DPI 100%: center pixel_x=960");
        ASSERT_EQ(mapped.value().pixel_y, 540, "DPI 100%: center pixel_y=540");
        ASSERT_TRUE(mapped.value().sendinput_x >= 32700 && mapped.value().sendinput_x <= 32800,
                    "DPI 100%: normalized SendInput sendinput_x near midpoint");

        auto readback = map_cursor_pixel_to_target(
            static_cast<double>(mapped.value().pixel_x),
            static_cast<double>(mapped.value().pixel_y),
            single_100
        );
        ASSERT_TRUE(readback.is_ok(), "DPI 100%: cursor read-back succeeds");
        ASSERT_EQ(readback.value().display_id, std::string("primary"), "DPI 100%: read-back display=primary");
        ASSERT_NEAR(readback.value().normalized_x, 0.5, 0.002, "DPI 100%: read-back x ~ 0.5");
        ASSERT_NEAR(readback.value().normalized_y, 0.5, 0.002, "DPI 100%: read-back y ~ 0.5");
    }

    // 2. Single monitor at 150% DPI (2560x1440 physical pixels @ scale 1.5)
    {
        std::vector<DisplayInfo> single_150 = {
            {"primary", 0.0, 0.0, 2560.0, 1440.0, 1.5, true},
        };
        auto mapped_tl = map_target_to_sendinput({"primary", 0.0, 0.0}, single_150);
        auto mapped_br = map_target_to_sendinput({"primary", 1.0, 1.0}, single_150);
        ASSERT_TRUE(mapped_tl.is_ok() && mapped_br.is_ok(), "DPI 150%: corners map ok");
        ASSERT_EQ(mapped_tl.value().sendinput_x, 0,     "DPI 150%: top-left sendinput_x=0");
        ASSERT_EQ(mapped_tl.value().sendinput_y, 0,     "DPI 150%: top-left sendinput_y=0");
        ASSERT_EQ(mapped_br.value().sendinput_x, 65535, "DPI 150%: bottom-right sendinput_x=65535");
        ASSERT_EQ(mapped_br.value().sendinput_y, 65535, "DPI 150%: bottom-right sendinput_y=65535");
        ASSERT_EQ(mapped_br.value().pixel_x, 2559,      "DPI 150%: bottom-right physical pixel_x=2559");
        ASSERT_EQ(mapped_br.value().pixel_y, 1439,      "DPI 150%: bottom-right physical pixel_y=1439");
    }

    // 3. Dual monitors with 100% + 150% DPI (primary 1920x1080 @ 1.0, secondary 2560x1440 @ 1.5)
    {
        std::vector<DisplayInfo> dual_mixed = {
            {"primary",   0.0,    0.0, 1920.0, 1080.0, 1.0, true},
            {"secondary", 1920.0, 0.0, 2560.0, 1440.0, 1.5, false},
        };
        auto vd = compute_virtual_desktop_bounds(dual_mixed);
        ASSERT_EQ(vd.origin_x, 0,    "Dual 100%+150%: virtual origin_x=0");
        ASSERT_EQ(vd.origin_y, 0,    "Dual 100%+150%: virtual origin_y=0");
        ASSERT_EQ(vd.width,    4480, "Dual 100%+150%: virtual width=4480");
        ASSERT_EQ(vd.height,   1440, "Dual 100%+150%: virtual height=1440");

        auto sec_center = map_target_to_sendinput({"secondary", 0.5, 0.5}, dual_mixed);
        ASSERT_TRUE(sec_center.is_ok(), "Dual 100%+150%: map secondary center ok");
        ASSERT_EQ(sec_center.value().pixel_x, 1920 + 1280,
                  "Dual 100%+150%: secondary center physical pixel_x=3200");
        ASSERT_EQ(sec_center.value().pixel_y, 720,
                  "Dual 100%+150%: secondary center physical pixel_y=720");

        auto rb = map_cursor_pixel_to_target(
            static_cast<double>(sec_center.value().pixel_x),
            static_cast<double>(sec_center.value().pixel_y),
            dual_mixed
        );
        ASSERT_TRUE(rb.is_ok(), "Dual 100%+150%: readback secondary center ok");
        ASSERT_EQ(rb.value().display_id, std::string("secondary"),
                  "Dual 100%+150%: readback identifies secondary monitor");
        ASSERT_NEAR(rb.value().normalized_x, 0.5, 0.001, "Dual 100%+150%: readback x ~ 0.5");
        ASSERT_NEAR(rb.value().normalized_y, 0.5, 0.001, "Dual 100%+150%: readback y ~ 0.5");
    }

    // 4. Mixed scaling with negative secondary-monitor origin + moving between monitors & read-back
    {
        std::vector<DisplayInfo> neg_origin = {
            {"primary",   0.0,     0.0,   1920.0, 1080.0, 1.0, true},
            {"secondary", -2560.0, -360.0, 2560.0, 1440.0, 1.5, false},
        };
        auto vd = compute_virtual_desktop_bounds(neg_origin);
        ASSERT_EQ(vd.origin_x, -2560, "NegativeOrigin: virtual origin_x=-2560");
        ASSERT_EQ(vd.origin_y, -360,  "NegativeOrigin: virtual origin_y=-360");
        ASSERT_EQ(vd.width,    4480,  "NegativeOrigin: virtual width=4480");
        ASSERT_EQ(vd.height,   1440,  "NegativeOrigin: virtual height=1440");

        // Move to secondary top-left (-2560, -360) -> SendInput (0, 0)
        auto sec_tl = map_target_to_sendinput({"secondary", 0.0, 0.0}, neg_origin);
        ASSERT_TRUE(sec_tl.is_ok(), "NegativeOrigin: secondary top-left maps ok");
        ASSERT_EQ(sec_tl.value().sendinput_x, 0, "NegativeOrigin: secondary top-left sendinput_x=0");
        ASSERT_EQ(sec_tl.value().sendinput_y, 0, "NegativeOrigin: secondary top-left sendinput_y=0");

        // Move pointer from secondary (0.25, 0.75) to primary (0.8, 0.2) and verify cursor read-back
        auto move_sec = map_target_to_sendinput({"secondary", 0.25, 0.75}, neg_origin);
        ASSERT_TRUE(move_sec.is_ok(), "NegativeOrigin: move to secondary (0.25, 0.75) ok");
        auto rb_sec = map_cursor_pixel_to_target(
            static_cast<double>(move_sec.value().pixel_x),
            static_cast<double>(move_sec.value().pixel_y),
            neg_origin
        );
        ASSERT_TRUE(rb_sec.is_ok(), "NegativeOrigin: cursor read-back on secondary ok");
        ASSERT_EQ(rb_sec.value().display_id, std::string("secondary"),
                  "NegativeOrigin: read-back reports secondary monitor");
        ASSERT_NEAR(rb_sec.value().normalized_x, 0.25, 0.001, "NegativeOrigin: secondary read-back x ~ 0.25");
        ASSERT_NEAR(rb_sec.value().normalized_y, 0.75, 0.001, "NegativeOrigin: secondary read-back y ~ 0.75");

        auto move_pri = map_target_to_sendinput({"primary", 0.8, 0.2}, neg_origin);
        ASSERT_TRUE(move_pri.is_ok(), "NegativeOrigin: move back to primary (0.8, 0.2) ok");
        auto rb_pri = map_cursor_pixel_to_target(
            static_cast<double>(move_pri.value().pixel_x),
            static_cast<double>(move_pri.value().pixel_y),
            neg_origin
        );
        ASSERT_TRUE(rb_pri.is_ok(), "NegativeOrigin: cursor read-back on primary ok");
        ASSERT_EQ(rb_pri.value().display_id, std::string("primary"),
                  "NegativeOrigin: read-back reports primary monitor");
        ASSERT_NEAR(rb_pri.value().normalized_x, 0.8, 0.001, "NegativeOrigin: primary read-back x ~ 0.8");
        ASSERT_NEAR(rb_pri.value().normalized_y, 0.2, 0.001, "NegativeOrigin: primary read-back y ~ 0.2");
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// 5. Linux Wayland / XWayland Selection Policy Tests (§14)
// ─────────────────────────────────────────────────────────────────────────────

#if defined(__linux__)
void test_linux_wayland_does_not_silently_fallback_to_xwayland() {
    // Save existing env vars
    const char* old_wl  = std::getenv("WAYLAND_DISPLAY");
    const char* old_x11 = std::getenv("DISPLAY");
    const char* old_xdg = std::getenv("XDG_SESSION_TYPE");
    const char* old_axw = std::getenv("GLIDE_ALLOW_XWAYLAND");
    std::string saved_wl  = old_wl  ? old_wl  : "";
    std::string saved_x11 = old_x11 ? old_x11 : "";
    std::string saved_xdg = old_xdg ? old_xdg : "";
    std::string saved_axw = old_axw ? old_axw : "";

    // Simulate a Wayland session where DISPLAY is also set (XWayland available)
    ::setenv("WAYLAND_DISPLAY", "wayland-0", 1);
    ::setenv("XDG_SESSION_TYPE", "wayland", 1);
    ::setenv("DISPLAY", ":0", 1);
    ::unsetenv("GLIDE_ALLOW_XWAYLAND");

    auto sel = create_backend();
    ASSERT_EQ(sel.session_type, std::string("wayland"),
              "WaylandPolicy: detects wayland session even when DISPLAY is set");
    ASSERT_FALSE(sel.kind == BackendKind::X11 || sel.kind == BackendKind::XWayland,
                 "WaylandPolicy: does NOT silently select X11/XWayland under a Wayland session");
    ASSERT_EQ(sel.kind, BackendKind::Unknown,
              "WaylandPolicy: reports Unknown/unavailable when native Wayland portal/libei is unavailable");

    // Restore env vars
    if (old_wl)  ::setenv("WAYLAND_DISPLAY", saved_wl.c_str(), 1);  else ::unsetenv("WAYLAND_DISPLAY");
    if (old_x11) ::setenv("DISPLAY", saved_x11.c_str(), 1);         else ::unsetenv("DISPLAY");
    if (old_xdg) ::setenv("XDG_SESSION_TYPE", saved_xdg.c_str(), 1); else ::unsetenv("XDG_SESSION_TYPE");
    if (old_axw) ::setenv("GLIDE_ALLOW_XWAYLAND", saved_axw.c_str(), 1); else ::unsetenv("GLIDE_ALLOW_XWAYLAND");
}
#endif

#if defined(_WIN32)
void test_win32_failed_releases_remain_tracked_for_retry() {
    using gestureflow::platform::windows::Win32Backend;
    using gestureflow::platform::windows::configure_test_sendinput;
    using gestureflow::platform::windows::test_key_up_attempts;
    using gestureflow::platform::windows::test_mouse_up_attempts;

    configure_test_sendinput(true, 1, 1);
    {
        Win32Backend backend;
        auto key_down = backend.key_action({SemanticKey::LeftControl, {}, true, false});
        auto button_down = backend.set_button(MouseButton::Left, true);
        ASSERT_TRUE(key_down.is_ok(), "Win32 release retry: simulated key-down succeeds");
        ASSERT_TRUE(button_down.is_ok(), "Win32 release retry: simulated button-down succeeds");

        auto first_release = backend.release_all();
        ASSERT_TRUE(first_release.is_error(),
                    "Win32 release retry: injected KEYUP and mouse-up failures are reported");
        ASSERT_EQ(test_key_up_attempts(), 1,
                  "Win32 release retry: first pass attempted one KEYUP");
        ASSERT_EQ(test_mouse_up_attempts(), 1,
                  "Win32 release retry: first pass attempted one mouse-up");

        auto second_release = backend.release_all();
        ASSERT_TRUE(second_release.is_ok(),
                    "Win32 release retry: second pass retries retained failed inputs");
        ASSERT_EQ(test_key_up_attempts(), 2,
                  "Win32 release retry: retained key is attempted again");
        ASSERT_EQ(test_mouse_up_attempts(), 2,
                  "Win32 release retry: retained mouse button is attempted again");
    }

    // A failed key-up during a semantic chord must remain in backend tracking.
    // release_all() must retry it even though the chord returned an error.
    configure_test_sendinput(true, 1, 0);
    {
        Win32Backend backend;
        auto chord = backend.key_action({
            SemanticKey::F4,
            {SemanticKey::LeftControl},
            true,
            true
        });
        ASSERT_TRUE(chord.is_error(),
                    "Win32 chord retry: injected main-key KEYUP failure is reported");

        auto retry = backend.release_all();
        ASSERT_TRUE(retry.is_ok(),
                    "Win32 chord retry: release_all retries the retained main key");
        ASSERT_EQ(test_key_up_attempts(), 3,
                  "Win32 chord retry: failed main KEYUP is attempted again after modifier release");
    }

    configure_test_sendinput(false, 0, 0);
}
#endif

// ─────────────────────────────────────────────────────────────────────────────
// 6a. Final Hardening §3: DPI resolution fallback chain tests
// ─────────────────────────────────────────────────────────────────────────────

void test_dpi_fallback_chain_resolve_monitor_dpi() {
    using namespace gestureflow::platform;

    // 1. GetDpiForWindow result wins (primary path)
    {
        auto r = resolve_monitor_dpi(144, 0, 0, 0);
        ASSERT_EQ(r.source, DpiQuerySource::WindowDpi, "DPI chain: WindowDpi wins when valid");
        ASSERT_NEAR(r.scale_factor, 1.5, 0.001, "DPI chain: 144 DPI -> scale 1.5");
        ASSERT_EQ(r.dpi, 144u, "DPI chain: dpi=144");
    }
    // 2. Invalid window DPI (0) -> falls through to GetDpiForMonitor
    {
        auto r = resolve_monitor_dpi(0, 192, 0, 0);
        ASSERT_EQ(r.source, DpiQuerySource::MonitorEffectiveDpi, "DPI chain: MonitorEffectiveDpi fallback");
        ASSERT_NEAR(r.scale_factor, 2.0, 0.001, "DPI chain: 192 DPI -> scale 2.0");
    }
    // 3. Both primary sources invalid -> falls through to GetDpiForSystem
    {
        auto r = resolve_monitor_dpi(0, 0, 120, 0);
        ASSERT_EQ(r.source, DpiQuerySource::SystemDpi, "DPI chain: SystemDpi fallback");
        ASSERT_NEAR(r.scale_factor, 1.25, 0.001, "DPI chain: 120 DPI -> scale 1.25");
    }
    // 4. Only GDI DeviceCaps available
    {
        auto r = resolve_monitor_dpi(0, 0, 0, 96);
        ASSERT_EQ(r.source, DpiQuerySource::DeviceCapsDpi, "DPI chain: DeviceCapsDpi last resort");
        ASSERT_NEAR(r.scale_factor, 1.0, 0.001, "DPI chain: 96 DPI -> scale 1.0");
    }
    // 5. All sources invalid -> default 96
    {
        auto r = resolve_monitor_dpi(0, 0, 0, 0);
        ASSERT_EQ(r.source, DpiQuerySource::Default96, "DPI chain: Default96 when all sources fail");
        ASSERT_NEAR(r.scale_factor, 1.0, 0.001, "DPI chain: default scale=1.0");
        ASSERT_EQ(r.dpi, 96u, "DPI chain: default dpi=96");
    }
    // 6. Out-of-range DPI (>960) treated as invalid
    {
        auto r = resolve_monitor_dpi(1000, 2000, 3000, 4000);
        ASSERT_EQ(r.source, DpiQuerySource::Default96, "DPI chain: out-of-range values all rejected");
    }
    // 7. Below-minimum DPI (<48) treated as invalid
    {
        auto r = resolve_monitor_dpi(47, 47, 47, 47);
        ASSERT_EQ(r.source, DpiQuerySource::Default96, "DPI chain: below-minimum DPI values rejected");
    }
}

void test_dpi_context_resolution_fallback_matrix() {
    using namespace gestureflow::platform;

    // 1. V2 set succeeded
    {
        auto r = resolve_dpi_context_after_set_attempt(true, false, DpiContextMode::Unknown, false, false, false);
        ASSERT_EQ(r.effective_mode, DpiContextMode::PerMonitorV2, "DpiCtx: success -> PerMonitorV2");
        ASSERT_FALSE(r.promoted_thread_context,   "DpiCtx: no thread promotion needed");
        ASSERT_FALSE(r.context_mismatch_detected, "DpiCtx: no mismatch on success");
    }
    // 2. ERROR_ACCESS_DENIED + existing context is already PerMonitorV2 (manifest)
    {
        auto r = resolve_dpi_context_after_set_attempt(false, true, DpiContextMode::PerMonitorV2, false, false, false);
        ASSERT_EQ(r.effective_mode, DpiContextMode::PerMonitorV2, "DpiCtx: access denied + PerMonitorV2 manifest");
        ASSERT_FALSE(r.context_mismatch_detected, "DpiCtx: no mismatch when manifest already set");
    }
    // 3. ERROR_ACCESS_DENIED, mismatch, thread promotion succeeded
    {
        auto r = resolve_dpi_context_after_set_attempt(false, true, DpiContextMode::SystemAware, true, false, false);
        ASSERT_EQ(r.effective_mode, DpiContextMode::PerMonitorV2, "DpiCtx: access denied + thread promotion -> PerMonitorV2");
        ASSERT_TRUE(r.promoted_thread_context,   "DpiCtx: thread was promoted");
        ASSERT_TRUE(r.context_mismatch_detected, "DpiCtx: mismatch flagged");
    }
    // 4. ERROR_ACCESS_DENIED, mismatch, thread promotion failed -> keep existing
    {
        auto r = resolve_dpi_context_after_set_attempt(false, true, DpiContextMode::PerMonitorV1, false, false, false);
        ASSERT_EQ(r.effective_mode, DpiContextMode::PerMonitorV1, "DpiCtx: access denied + no promotion -> existing mode");
        ASSERT_TRUE(r.context_mismatch_detected, "DpiCtx: mismatch flagged");
    }
    // 5. V1 fallback
    {
        auto r = resolve_dpi_context_after_set_attempt(false, false, DpiContextMode::Unknown, false, true, false);
        ASSERT_EQ(r.effective_mode, DpiContextMode::PerMonitorV1, "DpiCtx: V1 fallback");
    }
    // 6. Thread promotion fallback without access_denied
    {
        auto r = resolve_dpi_context_after_set_attempt(false, false, DpiContextMode::Unknown, true, false, false);
        ASSERT_EQ(r.effective_mode, DpiContextMode::PerMonitorV2, "DpiCtx: thread promotion without access_denied");
        ASSERT_TRUE(r.promoted_thread_context, "DpiCtx: thread was promoted");
    }
    // 7. SystemAware as last real fallback
    {
        auto r = resolve_dpi_context_after_set_attempt(false, false, DpiContextMode::Unknown, false, false, true);
        ASSERT_EQ(r.effective_mode, DpiContextMode::SystemAware, "DpiCtx: SystemAware fallback");
    }
    // 8. All fallbacks fail -> Unaware + mismatch flagged
    {
        auto r = resolve_dpi_context_after_set_attempt(false, false, DpiContextMode::Unknown, false, false, false);
        ASSERT_EQ(r.effective_mode, DpiContextMode::Unaware, "DpiCtx: all fallbacks failed -> Unaware");
        ASSERT_TRUE(r.context_mismatch_detected, "DpiCtx: mismatch flagged when all fail");
    }
}

// ─────────────────────────────────────────────────────────────────────────────
// 6b. Final Hardening §4: FakeBackend release-tracking safety tests
// ─────────────────────────────────────────────────────────────────────────────

void test_fake_backend_failed_button_release_retains_tracking() {
    // §4: a failed button release MUST NOT remove the button from m_buttons_down
    FakeBackend::Config cfg;
    cfg.fail_button_release_times = 1; // first release fails, second succeeds
    FakeBackend b(cfg);

    ASSERT_TRUE(b.set_button(MouseButton::Left, true).is_ok(), "§4 btn: press succeeds");
    ASSERT_EQ(b.buttons_down_count(), 1u, "§4 btn: 1 button tracked");

    auto r1 = b.set_button(MouseButton::Left, false);
    ASSERT_TRUE(r1.is_error(), "§4 btn: first release fails as configured");
    ASSERT_EQ(b.buttons_down_count(), 1u, "§4 btn: button STILL tracked after failed release");
    ASSERT_TRUE(b.is_button_down(MouseButton::Left), "§4 btn: button still marked down");

    auto r2 = b.set_button(MouseButton::Left, false);
    ASSERT_TRUE(r2.is_ok(), "§4 btn: second release succeeds");
    ASSERT_EQ(b.buttons_down_count(), 0u, "§4 btn: button cleared after successful release");
}

void test_fake_backend_failed_release_all_retains_tracking() {
    // §4: if release_all() fails, m_buttons_down / m_keys_down must be preserved
    FakeBackend::Config cfg;
    cfg.fail_release_all_times = 1;
    FakeBackend b(cfg);

    b.set_button(MouseButton::Right, true);
    b.key_action({SemanticKey::LeftControl, {}, true, false});
    ASSERT_EQ(b.buttons_down_count(), 1u, "§4 release_all: 1 button held");
    ASSERT_EQ(b.keys_down_count(),    1u, "§4 release_all: 1 key held");

    auto r1 = b.release_all();
    ASSERT_TRUE(r1.is_error(), "§4 release_all: first call fails as configured");
    ASSERT_EQ(b.buttons_down_count(), 1u, "§4 release_all: buttons STILL tracked after failed release_all");
    ASSERT_EQ(b.keys_down_count(),    1u, "§4 release_all: keys STILL tracked after failed release_all");

    auto r2 = b.release_all();
    ASSERT_TRUE(r2.is_ok(), "§4 release_all: second call succeeds");
    ASSERT_EQ(b.buttons_down_count(), 0u, "§4 release_all: buttons cleared on second call");
    ASSERT_EQ(b.keys_down_count(),    0u, "§4 release_all: keys cleared on second call");
}

void test_fake_backend_modifier_rollback_failure_retains_modifier_tracking() {
    // §4: if rollback_pressed_mods fails to release a modifier, it must remain tracked.
    FakeBackend::Config cfg;
    cfg.fail_modifier_press_after   = 1; // first modifier (idx=0) succeeds, second (idx=1) fails
    cfg.fail_rollback_release_times = 1; // rollback of the first modifier also fails
    FakeBackend b(cfg);

    auto r = b.key_action({
        SemanticKey::Tab,
        {SemanticKey::LeftControl, SemanticKey::LeftAlt},
        true, true
    });
    ASSERT_TRUE(r.is_error(), "§4 rollback: chord with mid-modifier failure returns error");
    // Ctrl pressed (idx=0 ok), Alt failed (idx=1). Rollback of Ctrl also fails.
    // Ctrl MUST still be in m_keys_down for retry.
    ASSERT_TRUE(b.is_key_down(SemanticKey::LeftControl),
                "§4 rollback: Ctrl still tracked when rollback release also fails");
}

// ─────────────────────────────────────────────────────────────────────────────
// 6. Unsupported backend & Emergency stop tests
// ─────────────────────────────────────────────────────────────────────────────

void test_unsupported_backend_reports_empty_caps() {
    FakeBackend::Config cfg;
    cfg.permission_denied = true;
    FakeBackend b(cfg);
    ASSERT_TRUE(b.capabilities().empty(),
                "Unsupported backend: empty capabilities");
    ASSERT_FALSE(b.has(BackendCapability::PointerMove),
                 "Unsupported backend: PointerMove not available");
}

void test_unsupported_backend_move_fails() {
    FakeBackend::Config cfg;
    cfg.fail_move_to = true;
    FakeBackend b(cfg);
    auto r = b.move_to({"primary", 0.5, 0.5});
    ASSERT_TRUE(r.is_error(), "Unsupported backend: move fails with error");
    ASSERT_FALSE(r.error().message.empty(), "Unsupported backend: error has message");
}

void test_release_all_after_exception_path() {
    FakeBackend b;
    b.set_button(MouseButton::Left,  true);
    b.set_button(MouseButton::Right, true);
    b.key_action({SemanticKey::LeftControl, {}, true, false});

    ASSERT_EQ(b.buttons_down_count(), 2u, "Emergency: buttons held before stop");
    ASSERT_EQ(b.keys_down_count(),    1u, "Emergency: keys held before stop");

    b.release_all();
    ASSERT_EQ(b.buttons_down_count(), 0u, "Emergency: buttons released after stop");
    ASSERT_EQ(b.keys_down_count(),    0u, "Emergency: keys released after stop");
}

void test_shutdown_calls_release_all() {
    FakeBackend b;
    b.set_button(MouseButton::Left, true);
    b.shutdown();
    ASSERT_EQ(b.release_all_count(), 1, "Shutdown: shutdown() calls release_all");
    ASSERT_EQ(b.buttons_down_count(), 0u, "Shutdown: buttons cleared after shutdown");
}


void test_release_tracking_helpers_retain_failed_transient_release() {
    using namespace gestureflow::platform;
    std::unordered_set<unsigned int> held_wheel_buttons;
    bool release_ok = false;

    const bool first_tap = detail::press_release_tracked(
        held_wheel_buttons,
        4u,
        [](unsigned int) { return true; },
        [&](unsigned int) { return release_ok; }
    );
    ASSERT_FALSE(first_tap, "ReleaseTracking: failed wheel release reports failure");
    ASSERT_EQ(held_wheel_buttons.count(4u), 1u,
              "ReleaseTracking: pressed wheel button remains tracked after failed release");

    const bool first_cleanup = detail::release_tracked(
        held_wheel_buttons,
        [](unsigned int) { return false; }
    );
    ASSERT_FALSE(first_cleanup, "ReleaseTracking: failed cleanup reports failure");
    ASSERT_EQ(held_wheel_buttons.count(4u), 1u,
              "ReleaseTracking: failed cleanup preserves wheel button for retry");

    release_ok = true;
    const bool second_cleanup = detail::release_tracked(
        held_wheel_buttons,
        [&](unsigned int button) { return button == 4u; }
    );
    ASSERT_TRUE(second_cleanup, "ReleaseTracking: subsequent cleanup succeeds");
    ASSERT_TRUE(held_wheel_buttons.empty(),
                "ReleaseTracking: successful retry clears held wheel button");
}

void test_d3_physical_input_telemetry_and_self_injection_suppression() {
    auto backend_uptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_uptr.get();
    InputRouter router(std::move(backend_uptr), "FakeBackend", "Ready");
    ASSERT_TRUE(router.begin_session("sess-d3").is_ok(), "D3: begin session");
    ASSERT_TRUE(router.resume_session("sess-d3").is_ok(), "D3: resume session");

    ASSERT_TRUE(router.route_button(MouseButton::Left, true, "sess-d3").is_ok(),
                "D3: self-injected button press succeeds");
    ASSERT_TRUE(router.route_scroll(0.0, 2.0, "sess-d3").is_ok(),
                "D3: self-injected scroll succeeds");
    ASSERT_TRUE(router.route_key({SemanticKey::LeftControl, {}, true, false}, "sess-d3").is_ok(),
                "D3: self-injected key press succeeds");

    auto self_telemetry = router.query_cursor();
    ASSERT_TRUE(self_telemetry.is_ok(), "D3: query telemetry after self-injection");
    if (self_telemetry.is_ok()) {
        ASSERT_FALSE(self_telemetry.value().physical_button_down,
                     "D3: self-injected button is not physical input");
        ASSERT_FALSE(self_telemetry.value().physical_scroll,
                     "D3: self-injected scroll is not physical input");
        ASSERT_FALSE(self_telemetry.value().physical_key_down,
                     "D3: self-injected key is not physical input");
    }

    backend->set_external_physical_input(true, false, false);
    auto button_telemetry = router.query_cursor();
    ASSERT_TRUE(button_telemetry.is_ok() && button_telemetry.value().physical_button_down,
                "D3: external physical button is reported");
    backend->set_external_physical_input(false, true, false);
    auto scroll_telemetry = router.query_cursor();
    ASSERT_TRUE(scroll_telemetry.is_ok() && scroll_telemetry.value().physical_scroll,
                "D3: external physical scroll is reported");
    backend->set_external_physical_input(false, false, true);
    auto key_telemetry = router.query_cursor();
    ASSERT_TRUE(key_telemetry.is_ok() && key_telemetry.value().physical_key_down,
                "D3: external physical key is reported");
    backend->set_external_physical_input(false, false, false);
}

void test_d4_native_emergency_hotkey_and_stop_lifecycle() {
    auto backend_uptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_uptr.get();
    InputRouter router(std::move(backend_uptr), "FakeBackend", "Ready");
    ASSERT_TRUE(router.begin_session("sess-d4").is_ok(), "D4: begin session");
    ASSERT_TRUE(router.resume_session("sess-d4").is_ok(), "D4: resume session");

    ASSERT_TRUE(router.route_button(MouseButton::Left, true, "sess-d4").is_ok(),
                "D4: hold mouse button before pause hotkey");
    ASSERT_TRUE(router.route_key({SemanticKey::LeftShift, {}, true, false}, "sess-d4").is_ok(),
                "D4: hold key before pause hotkey");
    ASSERT_EQ(backend->buttons_down_count(), 1u, "D4: button held before pause hotkey");
    ASSERT_EQ(backend->keys_down_count(), 1u, "D4: key held before pause hotkey");

    backend->trigger_fake_hotkey(EmergencyHotkeyAction::TogglePause);
    ASSERT_EQ(router.poll_emergency_hotkey(), EmergencyHotkeyAction::TogglePause,
              "D4: pause hotkey is polled");
    ASSERT_EQ(router.session_state(), SessionState::SESSION_READY_PAUSED,
              "D4: pause hotkey pauses active session");
    ASSERT_EQ(backend->buttons_down_count(), 0u, "D4: pause hotkey releases held buttons");
    ASSERT_EQ(backend->keys_down_count(), 0u, "D4: pause hotkey releases held keys");

    backend->trigger_fake_hotkey(EmergencyHotkeyAction::TogglePause);
    ASSERT_EQ(router.poll_emergency_hotkey(), EmergencyHotkeyAction::TogglePause,
              "D4: resume hotkey is polled");
    ASSERT_EQ(router.session_state(), SessionState::SESSION_ACTIVE,
              "D4: second toggle hotkey resumes session");

    router.set_pause_hotkey_registered(true);
    router.pause_session();
    backend->trigger_fake_hotkey(EmergencyHotkeyAction::TogglePause);
    ASSERT_EQ(router.poll_emergency_hotkey(), EmergencyHotkeyAction::None,
              "D4: do not process a registered pause twice");
    ASSERT_EQ(router.session_state(), SessionState::SESSION_READY_PAUSED,
              "D4: a duplicate poll cannot undo a pause");
    router.set_pause_hotkey_registered(false);
    backend->trigger_fake_hotkey(EmergencyHotkeyAction::TogglePause);
    router.poll_emergency_hotkey();
    ASSERT_EQ(router.session_state(), SessionState::SESSION_ACTIVE,
              "D4: polling works when registration is unavailable");
    router.set_pause_hotkey_registered(true);
    ASSERT_TRUE(router.route_button(MouseButton::Left, true, "sess-d4").is_ok(),
                "D4: hold button before emergency stop");
    backend->trigger_fake_hotkey(EmergencyHotkeyAction::EmergencyStop);
    ASSERT_EQ(router.poll_emergency_hotkey(), EmergencyHotkeyAction::EmergencyStop,
              "D4: emergency-stop hotkey is polled");
    ASSERT_EQ(router.session_state(), SessionState::STOPPED,
              "D4: emergency stop transitions to STOPPED");
    ASSERT_EQ(backend->buttons_down_count(), 0u,
              "D4: emergency stop releases held buttons");
    ASSERT_FALSE(router.emergency_stop_reason().empty(),
                 "D4: emergency stop records a reason");

    auto move_after_stop = router.route_move({"primary", 0.3, 0.3}, "sess-d4");
    ASSERT_EQ(move_after_stop.status(), ResultStatus::EMERGENCY_STOPPED,
              "D4: movement rejected after emergency stop");
    auto resume_after_stop = router.resume_session("sess-d4");
    ASSERT_EQ(resume_after_stop.status(), ResultStatus::EMERGENCY_STOPPED,
              "D4: resume rejected after emergency stop");
}

// ─────────────────────────────────────────────────────────────────────────────
// Main
// ─────────────────────────────────────────────────────────────────────────────

int main() {
    std::cout << "=== GestureFlow Input Backend & Safety Contract Tests ===\n\n";

    // FakeBackend direct API
    test_fake_backend_capabilities();
    test_fake_backend_move_to_valid();
    test_fake_backend_move_to_out_of_bounds();
    test_fake_backend_move_by();
    test_fake_backend_button_press_release();
    test_fake_backend_multiple_buttons();
    test_fake_backend_scroll();
    test_fake_backend_key_press_release();
    test_fake_backend_release_all_clears_keys_and_buttons();
    test_fake_backend_permission_denied();
    test_fake_backend_fail_move_to();
    test_fake_backend_fail_set_button();
    test_fake_backend_displays();

    // InputRouter + SessionState safety state machine + validation boundary
    test_router_initially_disabled_backend_controls_input();
    test_router_session_state_machine_full_lifecycle();
    test_router_begin_session_fails_closed_when_release_fails();
    test_router_confidence_guard_rejects_low_confidence();
    test_router_invalid_coordinates_rejected();
    test_router_release_all_on_set_enabled_false();
    test_router_release_all_on_shutdown();
    test_router_route_move_direct_dispatch();
    test_router_route_button_direct_dispatch();
    test_router_route_scroll_direct_dispatch();
    test_router_backend_error_propagation();
    test_router_disabled_blocks_direct_dispatch();
    test_router_backend_ready();
    test_router_backend_not_ready_permission_denied();

    // Strict MessageParser & Keyboard Chords
    test_message_parser_strict_validation();
    test_sequence_validation_monotonicity();
    test_keyboard_chords_and_error_rollback();

    // Multi-display & Cursor Telemetry + Per-Monitor DPI DisplayMath
    test_fake_backend_multi_display();
    test_fake_backend_move_to_secondary_display();
    test_display_math_per_monitor_dpi_and_virtual_desktop();

#if defined(__linux__)
    test_linux_wayland_does_not_silently_fallback_to_xwayland();
#endif

#if defined(_WIN32)
    test_win32_failed_releases_remain_tracked_for_retry();
#endif

    // DPI resolution fallback chain & context resolution (Final Hardening §3)
    test_dpi_fallback_chain_resolve_monitor_dpi();
    test_dpi_context_resolution_fallback_matrix();

    test_release_tracking_helpers_retain_failed_transient_release();

    // FakeBackend §4 release-tracking safety
    test_fake_backend_failed_button_release_retains_tracking();
    test_fake_backend_failed_release_all_retains_tracking();
    test_fake_backend_modifier_rollback_failure_retains_modifier_tracking();

    // Unsupported backend & Emergency stop
    test_unsupported_backend_reports_empty_caps();
    test_unsupported_backend_move_fails();
    test_release_all_after_exception_path();
    test_shutdown_calls_release_all();
    test_d3_physical_input_telemetry_and_self_injection_suppression();
    test_d4_native_emergency_hotkey_and_stop_lifecycle();

    std::cout << "\n=== Results: " << g_pass << " passed, " << g_fail << " failed ===\n";
    return (g_fail == 0) ? 0 : 1;
}
