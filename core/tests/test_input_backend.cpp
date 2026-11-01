/**
 * @file tests/test_input_backend.cpp
 * @brief Contract tests for the IInputBackend abstraction using FakeBackend.
 *
 * These tests run on ALL platforms (Windows, macOS, Linux) using the
 * FakeBackend — they never move the physical mouse or require a desktop session.
 *
 * Covers:
 *   - Pointer movement and bounds validation
 *   - Button press/release accounting
 *   - Drag cancellation
 *   - Scroll validation
 *   - Key press/release accounting
 *   - Low-confidence and invalid events through InputRouter
 *   - IPC disconnect simulation (release_all)
 *   - Application shutdown
 *   - Backend initialization failure (permission_denied)
 *   - Emergency stop
 *   - Release-all clears all tracked state
 *   - Multi-display coordinate mapping
 *   - Unsupported backend and capability reporting
 */

#include "platform/FakeBackend.hpp"
#include "pipeline/InputRouter.hpp"
#include "gesture/GestureEvent.hpp"

#include <cassert>
#include <iostream>
#include <memory>
#include <string>
#include <vector>

using namespace gestureflow;
using namespace gestureflow::platform;
using namespace gestureflow::pipeline;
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

// ─────────────────────────────────────────────────────────────────────────────
// Helpers
// ─────────────────────────────────────────────────────────────────────────────

static GestureEvent make_event(GestureType type, float x = 0.5f, float y = 0.5f,
                               float conf = 0.9f, int64_t ts = 1000) {
    GestureEvent ev{};
    ev.type         = type;
    ev.cursor_x     = x;
    ev.cursor_y     = y;
    ev.confidence   = conf;
    ev.timestamp_ms = ts;
    ev.is_right_hand = true;
    return ev;
}

// Activate the router from INACTIVE → ACTIVE using a PEACE_SIGN hold
static void activate_router(InputRouter& router, FakeBackend& /*backend*/) {
    // Peace sign must be held for ACTIVATE_HOLD_MS = 1000ms (3 dwell frames minimum)
    // We feed 10 frames with increasing timestamps over 1100ms
    for (int i = 0; i < 10; ++i) {
        router.route(make_event(GestureType::PEACE_SIGN, 0.5f, 0.5f, 0.9f, 100 + i * 120));
    }
    // After 1080ms, activation should have fired
}

// ─────────────────────────────────────────────────────────────────────────────
// Test Groups
// ─────────────────────────────────────────────────────────────────────────────

// ── 1. FakeBackend direct API tests ───────────────────────────────────────────

void test_fake_backend_capabilities() {
    FakeBackend b;
    auto caps = b.capabilities();
    ASSERT_TRUE(!caps.empty(), "FakeBackend has capabilities");
    ASSERT_TRUE(b.has(BackendCapability::PointerMove), "FakeBackend: PointerMove capability");
    ASSERT_TRUE(b.has(BackendCapability::LeftButton),  "FakeBackend: LeftButton capability");
    ASSERT_TRUE(b.has(BackendCapability::KeyboardInput), "FakeBackend: KeyboardInput capability");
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
    KeyAction act{SemanticKey::Left, {}, true};
    ASSERT_TRUE(b.key_action(act).is_ok(), "FakeBackend: key_action press ok");
    ASSERT_TRUE(b.is_key_down(SemanticKey::Left), "FakeBackend: Left key is down");
    ASSERT_EQ(b.key_down_count(), 1, "FakeBackend: key_down_count=1");

    KeyAction rel{SemanticKey::Left, {}, false};
    b.key_action(rel);
    ASSERT_FALSE(b.is_key_down(SemanticKey::Left), "FakeBackend: Left key released");
}

void test_fake_backend_release_all_clears_keys_and_buttons() {
    FakeBackend b;
    b.set_button(MouseButton::Left, true);
    b.set_button(MouseButton::Right, true);
    b.key_action({SemanticKey::LeftControl, {}, true});
    b.key_action({SemanticKey::Left,        {}, true});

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
    ASSERT_TRUE(b.capabilities().empty(), "FakeBackend: permission_denied → empty capabilities");
}

void test_fake_backend_fail_move_to() {
    FakeBackend::Config cfg;
    cfg.fail_move_to = true;
    FakeBackend b(cfg);
    auto r = b.move_to({"primary", 0.5, 0.5});
    ASSERT_TRUE(r.is_error(), "FakeBackend: fail_move_to → error");
}

void test_fake_backend_fail_set_button() {
    FakeBackend::Config cfg;
    cfg.fail_set_button = true;
    FakeBackend b(cfg);
    auto r = b.set_button(MouseButton::Left, true);
    ASSERT_TRUE(r.is_error(), "FakeBackend: fail_set_button → error");
    ASSERT_EQ(b.buttons_down_count(), 0u, "FakeBackend: no button recorded on failed press");
}

void test_fake_backend_displays() {
    FakeBackend b;
    auto r = b.displays();
    ASSERT_TRUE(r.is_ok(), "FakeBackend: displays() ok");
    ASSERT_FALSE(r.value().empty(), "FakeBackend: at least one display");
    ASSERT_EQ(r.value().front().id, std::string("primary"), "FakeBackend: display id=primary");
}

// ── 2. InputRouter with FakeBackend ──────────────────────────────────────────

void test_router_initially_disabled_backend_controls_input() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    // Router is INACTIVE at start — routing events should not inject input
    router.route(make_event(GestureType::POINT, 0.5f, 0.5f, 0.9f, 1000));
    ASSERT_EQ(backend->move_count(), 0, "Router: POINT in INACTIVE state causes no movement");
}

void test_router_confidence_guard_rejects_low_confidence() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    activate_router(router, *backend);
    // Feed POINT with low confidence — should be rejected
    router.route(make_event(GestureType::POINT, 0.5f, 0.5f, 0.5f, 2000));
    ASSERT_EQ(backend->move_count(), 0, "Router: low-confidence POINT rejected");
}

void test_router_invalid_coordinates_rejected() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    activate_router(router, *backend);
    router.route(make_event(GestureType::POINT, 1.5f, 0.5f, 0.9f, 2000));  // x > 1.0
    ASSERT_EQ(backend->move_count(), 0, "Router: invalid cursor_x rejected");

    router.route(make_event(GestureType::POINT, 0.5f, -0.1f, 0.9f, 2001));  // y < 0.0
    ASSERT_EQ(backend->move_count(), 0, "Router: invalid cursor_y rejected");
}

void test_router_release_all_on_set_enabled_false() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    // Directly press a button via the backend (simulating a drag)
    backend->set_button(MouseButton::Left, true);
    ASSERT_TRUE(backend->is_button_down(MouseButton::Left), "Setup: left button is down");

    // Disabling the router must release all held inputs
    router.set_enabled(false);
    // release_all should have been called
    ASSERT_EQ(backend->release_all_count(), 1, "Router: set_enabled(false) calls release_all");
}

void test_router_release_all_on_shutdown() {
    auto observer = std::make_shared<FakeBackendObserver>();
    FakeBackend::Config config;
    config.observer = observer;

    auto backend_ptr = std::make_unique<FakeBackend>(std::move(config));
    backend_ptr->set_button(MouseButton::Left, true);
    backend_ptr->key_action({SemanticKey::LeftControl, {}, true});

    {
        InputRouter router(std::move(backend_ptr));
    }  // router releases input before destroying its owned backend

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

    // route_move bypasses the gesture safety engine and sends directly
    router.route_move({"primary", 0.6, 0.4});
    ASSERT_EQ(backend->move_count(), 1, "Router: route_move calls backend move_to");
}

void test_router_route_button_direct_dispatch() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    router.route_button(MouseButton::Left, true);
    ASSERT_TRUE(backend->is_button_down(MouseButton::Left),
                "Router: route_button(left, true) presses button");
    router.route_button(MouseButton::Left, false);
    ASSERT_FALSE(backend->is_button_down(MouseButton::Left),
                 "Router: route_button(left, false) releases button");
}

void test_router_route_scroll_direct_dispatch() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    router.route_scroll(0.0, 2.0);
    ASSERT_EQ(backend->scroll_count(), 1, "Router: route_scroll calls backend scroll");
    ASSERT_EQ(backend->last_scroll_v(), 2.0, "Router: scroll vertical amount correct");
}

void test_router_disabled_blocks_direct_dispatch() {
    auto backend_ptr = std::make_unique<FakeBackend>();
    FakeBackend* backend = backend_ptr.get();
    InputRouter router(std::move(backend_ptr));

    router.set_enabled(false);
    router.route_move({"primary", 0.5, 0.5});
    ASSERT_EQ(backend->move_count(), 0, "Router: disabled router blocks route_move");

    router.route_button(MouseButton::Left, true);
    ASSERT_EQ(backend->button_down_count(), 0, "Router: disabled router blocks route_button");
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
}

// ── 3. Multi-display coordinate mapping ──────────────────────────────────────

void test_fake_backend_multi_display() {
    FakeBackend b;
    std::vector<DisplayInfo> displays = {
        {"primary",   0.0,  0.0, 1920.0, 1080.0, 1.0, true},
        {"secondary", 1920.0, 0.0, 2560.0, 1440.0, 2.0, false},
    };
    b.set_fake_displays(displays);

    auto r = b.displays();
    ASSERT_TRUE(r.is_ok(), "FakeBackend: multi-display displays() ok");
    ASSERT_EQ(r.value().size(), 2u, "FakeBackend: multi-display has 2 entries");
    ASSERT_EQ(r.value()[1].id, std::string("secondary"), "FakeBackend: second display id");
    ASSERT_EQ(r.value()[1].scale_factor, 2.0, "FakeBackend: HiDPI scale factor");
}

void test_fake_backend_move_to_secondary_display() {
    FakeBackend b;
    auto r = b.move_to({"secondary", 0.5, 0.5});
    // FakeBackend accepts any display_id with valid coords
    ASSERT_TRUE(r.is_ok(), "FakeBackend: move_to secondary display ok");
}

// ── 4. Unsupported backend ────────────────────────────────────────────────────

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

// ── 5. Emergency stop ─────────────────────────────────────────────────────────

void test_release_all_after_exception_path() {
    // Simulate: buttons held, then release_all called (e.g. on exception path)
    FakeBackend b;
    b.set_button(MouseButton::Left,  true);
    b.set_button(MouseButton::Right, true);
    b.key_action({SemanticKey::LeftControl, {}, true});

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
    // shutdown() must call release_all()
    ASSERT_EQ(b.release_all_count(), 1, "Shutdown: shutdown() calls release_all");
    ASSERT_EQ(b.buttons_down_count(), 0u, "Shutdown: buttons cleared after shutdown");
}

// ─────────────────────────────────────────────────────────────────────────────
// Main
// ─────────────────────────────────────────────────────────────────────────────

int main() {
    std::cout << "=== GestureFlow Input Backend Contract Tests ===\n\n";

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

    // InputRouter + FakeBackend integration
    test_router_initially_disabled_backend_controls_input();
    test_router_confidence_guard_rejects_low_confidence();
    test_router_invalid_coordinates_rejected();
    test_router_release_all_on_set_enabled_false();
    test_router_release_all_on_shutdown();
    test_router_route_move_direct_dispatch();
    test_router_route_button_direct_dispatch();
    test_router_route_scroll_direct_dispatch();
    test_router_disabled_blocks_direct_dispatch();
    test_router_backend_ready();
    test_router_backend_not_ready_permission_denied();

    // Multi-display
    test_fake_backend_multi_display();
    test_fake_backend_move_to_secondary_display();

    // Unsupported backend
    test_unsupported_backend_reports_empty_caps();
    test_unsupported_backend_move_fails();

    // Emergency stop / shutdown
    test_release_all_after_exception_path();
    test_shutdown_calls_release_all();

    std::cout << "\n=== Results: " << g_pass << " passed, " << g_fail << " failed ===\n";
    return (g_fail == 0) ? 0 : 1;
}
