/**
 * @file platform/FakeBackend.hpp
 * @brief In-process fake backend for unit testing.
 *
 * Records all calls, tracks logical button/key state, validates bounds.
 * Does NOT inject any OS input. Used to test InputRouter safety logic
 * without a physical mouse or desktop session.
 */

#pragma once

#include "platform/IInputBackend.hpp"
#include <atomic>
#include <cstddef>
#include <memory>
#include <mutex>
#include <unordered_map>
#include <unordered_set>
#include <vector>
#include <string>

namespace gestureflow {
namespace platform {

struct FakeCall {
    std::string method;
    std::string args;
};

// Shared observations let tests verify cleanup after InputRouter has destroyed
// the owned FakeBackend, without retaining a dangling raw pointer.
struct FakeBackendObserver {
    std::atomic<std::size_t> release_all_calls{0};
    std::atomic<std::size_t> buttons_down_after_release{0};
    std::atomic<std::size_t> keys_down_after_release{0};
};

class FakeBackend final : public IInputBackend {
public:
    struct Config {
        bool fail_move_to       = false;
        bool fail_set_button    = false;
        bool fail_scroll        = false;
        bool fail_key_action    = false;
        bool fail_release_all   = false;
        bool fail_shutdown      = false;
        bool fail_displays      = false;
        bool permission_denied  = false;  // reports empty capabilities
        std::shared_ptr<FakeBackendObserver> observer;
    };

    FakeBackend() = default;
    explicit FakeBackend(Config cfg) : m_cfg(std::move(cfg)) {}
    ~FakeBackend() override = default;

    // ─── Capability ───────────────────────────────────────────────────────

    BackendCapabilities capabilities() const override {
        if (m_cfg.permission_denied) return {};
        return {
            BackendCapability::PointerMove,
            BackendCapability::LeftButton,
            BackendCapability::RightButton,
            BackendCapability::MiddleButton,
            BackendCapability::VerticalScroll,
            BackendCapability::HorizontalScroll,
            BackendCapability::KeyboardInput,
        };
    }

    // ─── Displays ─────────────────────────────────────────────────────────

    Result<std::vector<DisplayInfo>> displays() override {
        std::lock_guard<std::mutex> lock(m_mutex);
        if (m_cfg.fail_displays) return Result<std::vector<DisplayInfo>>::fail("fake: displays failed");
        return Result<std::vector<DisplayInfo>>::ok(m_displays);
    }

    void set_fake_displays(std::vector<DisplayInfo> d) {
        std::lock_guard<std::mutex> lock(m_mutex);
        m_displays = std::move(d);
    }

    // ─── Pointer movement ─────────────────────────────────────────────────

    Result<void> move_to(const PointerTarget& target) override {
        std::lock_guard<std::mutex> lock(m_mutex);
        record("move_to", target.display_id + " x=" + std::to_string(target.normalized_x)
                           + " y=" + std::to_string(target.normalized_y));
        if (m_cfg.fail_move_to)
            return Result<void>::fail("fake: move_to failed");
        if (target.normalized_x < 0.0 || target.normalized_x > 1.0 ||
            target.normalized_y < 0.0 || target.normalized_y > 1.0) {
            return Result<void>::fail("fake: move_to out of bounds");
        }
        m_cursor_x = target.normalized_x;
        m_cursor_y = target.normalized_y;
        m_cursor_display = target.display_id;
        ++m_move_count;
        return Result<void>::ok();
    }

    Result<void> move_by(double dx, double dy) override {
        std::lock_guard<std::mutex> lock(m_mutex);
        record("move_by", "dx=" + std::to_string(dx) + " dy=" + std::to_string(dy));
        if (m_cfg.fail_move_to)
            return Result<void>::fail("fake: move_by failed");
        ++m_move_count;
        return Result<void>::ok();
    }

    // ─── Buttons ──────────────────────────────────────────────────────────

    Result<void> set_button(MouseButton button, bool down) override {
        std::lock_guard<std::mutex> lock(m_mutex);
        auto key = static_cast<uint8_t>(button);
        record("set_button", "btn=" + std::to_string(key) + " down=" + std::to_string(down));
        if (m_cfg.fail_set_button)
            return Result<void>::fail("fake: set_button failed");
        if (down) {
            m_buttons_down.insert(key);
            ++m_button_down_count;
        } else {
            m_buttons_down.erase(key);
            ++m_button_up_count;
        }
        return Result<void>::ok();
    }

    bool is_button_down(MouseButton button) const {
        std::lock_guard<std::mutex> lock(m_mutex);
        return m_buttons_down.count(static_cast<uint8_t>(button)) > 0;
    }

    // ─── Scroll ───────────────────────────────────────────────────────────

    Result<void> scroll(double horizontal, double vertical) override {
        std::lock_guard<std::mutex> lock(m_mutex);
        record("scroll", "h=" + std::to_string(horizontal) + " v=" + std::to_string(vertical));
        if (m_cfg.fail_scroll)
            return Result<void>::fail("fake: scroll failed");
        m_last_scroll_h = horizontal;
        m_last_scroll_v = vertical;
        ++m_scroll_count;
        return Result<void>::ok();
    }

    // ─── Keyboard ─────────────────────────────────────────────────────────

    Result<void> key_action(const KeyAction& action) override {
        std::lock_guard<std::mutex> lock(m_mutex);
        record("key_action", "key=" + std::to_string(static_cast<uint16_t>(action.key))
                              + " down=" + std::to_string(action.down));
        if (m_cfg.fail_key_action)
            return Result<void>::fail("fake: key_action failed");
        auto key = static_cast<uint16_t>(action.key);
        if (action.down) {
            m_keys_down.insert(key);
            ++m_key_down_count;
        } else {
            m_keys_down.erase(key);
            ++m_key_up_count;
        }
        return Result<void>::ok();
    }

    bool is_key_down(SemanticKey key) const {
        std::lock_guard<std::mutex> lock(m_mutex);
        return m_keys_down.count(static_cast<uint16_t>(key)) > 0;
    }

    // ─── Safety ───────────────────────────────────────────────────────────

    Result<void> release_all() noexcept override {
        std::lock_guard<std::mutex> lock(m_mutex);
        record("release_all", "");
        if (m_cfg.observer) {
            m_cfg.observer->release_all_calls.fetch_add(1, std::memory_order_relaxed);
        }
        if (m_cfg.fail_release_all)
            return Result<void>::fail("fake: release_all failed");
        m_buttons_down.clear();
        m_keys_down.clear();
        ++m_release_all_count;
        if (m_cfg.observer) {
            m_cfg.observer->buttons_down_after_release.store(
                m_buttons_down.size(), std::memory_order_relaxed);
            m_cfg.observer->keys_down_after_release.store(
                m_keys_down.size(), std::memory_order_relaxed);
        }
        return Result<void>::ok();
    }

    Result<void> shutdown() noexcept override {
        record("shutdown", "");
        if (m_cfg.fail_shutdown)
            return Result<void>::fail("fake: shutdown failed");
        return release_all();
    }

    // ─── Cursor query ─────────────────────────────────────────────────────

    Result<PointerTarget> get_cursor_position() override {
        std::lock_guard<std::mutex> lock(m_mutex);
        return Result<PointerTarget>::ok({m_cursor_display, m_cursor_x, m_cursor_y});
    }

    // ─── Inspection (test helpers) ────────────────────────────────────────

    const std::vector<FakeCall>& calls() const { return m_calls; }
    void clear_calls() { std::lock_guard<std::mutex> lock(m_mutex); m_calls.clear(); }

    std::size_t buttons_down_count() const {
        std::lock_guard<std::mutex> lock(m_mutex);
        return m_buttons_down.size();
    }
    std::size_t keys_down_count() const {
        std::lock_guard<std::mutex> lock(m_mutex);
        return m_keys_down.size();
    }

    int move_count()         const { std::lock_guard<std::mutex> l(m_mutex); return m_move_count; }
    int button_down_count()  const { std::lock_guard<std::mutex> l(m_mutex); return m_button_down_count; }
    int button_up_count()    const { std::lock_guard<std::mutex> l(m_mutex); return m_button_up_count; }
    int scroll_count()       const { std::lock_guard<std::mutex> l(m_mutex); return m_scroll_count; }
    int key_down_count()     const { std::lock_guard<std::mutex> l(m_mutex); return m_key_down_count; }
    int key_up_count()       const { std::lock_guard<std::mutex> l(m_mutex); return m_key_up_count; }
    int release_all_count()  const { std::lock_guard<std::mutex> l(m_mutex); return m_release_all_count; }

    double last_scroll_h() const { std::lock_guard<std::mutex> l(m_mutex); return m_last_scroll_h; }
    double last_scroll_v() const { std::lock_guard<std::mutex> l(m_mutex); return m_last_scroll_v; }

    double cursor_x() const { std::lock_guard<std::mutex> l(m_mutex); return m_cursor_x; }
    double cursor_y() const { std::lock_guard<std::mutex> l(m_mutex); return m_cursor_y; }

    Config& config() { return m_cfg; }

private:
    void record(std::string method, std::string args) {
        m_calls.push_back({std::move(method), std::move(args)});
    }

    mutable std::mutex m_mutex;
    Config             m_cfg;

    std::vector<FakeCall>              m_calls;
    std::vector<DisplayInfo>           m_displays = {
        {"primary", 0.0, 0.0, 1920.0, 1080.0, 1.0, true}
    };

    std::unordered_set<uint8_t>  m_buttons_down;
    std::unordered_set<uint16_t> m_keys_down;

    double      m_cursor_x       = 0.5;
    double      m_cursor_y       = 0.5;
    std::string m_cursor_display = "primary";

    int    m_move_count        = 0;
    int    m_button_down_count = 0;
    int    m_button_up_count   = 0;
    int    m_scroll_count      = 0;
    int    m_key_down_count    = 0;
    int    m_key_up_count      = 0;
    int    m_release_all_count = 0;
    double m_last_scroll_h     = 0.0;
    double m_last_scroll_v     = 0.0;
};

} // namespace platform
} // namespace gestureflow
