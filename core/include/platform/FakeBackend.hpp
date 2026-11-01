/**
 * @file platform/FakeBackend.hpp
 * @brief In-process fake backend for unit and integration testing.
 *
 * Records all calls, tracks logical button/key state, validates bounds,
 * and supports failure injection for modifiers, main keys, buttons, moves,
 * displays, and cursor queries. Does NOT inject any OS input.
 */

#pragma once

#include "platform/IInputBackend.hpp"
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <memory>
#include <mutex>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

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
        bool fail_move_to        = false;
        bool fail_set_button     = false;
        bool fail_scroll         = false;
        bool fail_key_action     = false;
        bool fail_modifier_press = false;
        bool fail_key_release    = false;
        bool fail_release_all    = false;
        bool fail_shutdown       = false;
        bool fail_displays       = false;
        bool fail_cursor_query   = false;
        bool permission_denied   = false;  // reports empty capabilities
        std::shared_ptr<FakeBackendObserver> observer;
    };

    FakeBackend() = default;
    explicit FakeBackend(Config cfg) : m_cfg(std::move(cfg)) {}
    ~FakeBackend() override = default;

    // ─── Capability ───────────────────────────────────────────────────────

    BackendCapabilities capabilities() const override {
        std::lock_guard<std::mutex> lock(m_mutex);
        if (m_cfg.permission_denied) return {};
        return {
            BackendCapability::PointerMove,
            BackendCapability::LeftButton,
            BackendCapability::RightButton,
            BackendCapability::MiddleButton,
            BackendCapability::VerticalScroll,
            BackendCapability::HorizontalScroll,
            BackendCapability::KeyboardInput,
            BackendCapability::CursorPositionReadback,
            BackendCapability::MultiDisplayGeometry,
        };
    }

    // ─── Displays ─────────────────────────────────────────────────────────

    Result<std::vector<DisplayInfo>> displays() override {
        std::lock_guard<std::mutex> lock(m_mutex);
        if (m_cfg.fail_displays) {
            return Result<std::vector<DisplayInfo>>::fail(
                "fake: displays failed", ResultStatus::BACKEND_FAILURE
            );
        }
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
        if (m_cfg.permission_denied) {
            return Result<void>::fail("fake: permission denied", ResultStatus::PERMISSION_DENIED);
        }
        if (m_cfg.fail_move_to) {
            return Result<void>::fail("fake: move_to failed", ResultStatus::BACKEND_FAILURE);
        }
        if (!std::isfinite(target.normalized_x) || !std::isfinite(target.normalized_y) ||
            target.normalized_x < 0.0 || target.normalized_x > 1.0 ||
            target.normalized_y < 0.0 || target.normalized_y > 1.0) {
            return Result<void>::fail("fake: move_to out of bounds", ResultStatus::INVALID_REQUEST);
        }
        m_cursor_x = target.normalized_x;
        m_cursor_y = target.normalized_y;
        m_cursor_display = target.display_id.empty() ? "primary" : target.display_id;
        ++m_move_count;
        return Result<void>::ok();
    }

    Result<void> move_by(double dx, double dy) override {
        std::lock_guard<std::mutex> lock(m_mutex);
        record("move_by", "dx=" + std::to_string(dx) + " dy=" + std::to_string(dy));
        if (m_cfg.permission_denied) {
            return Result<void>::fail("fake: permission denied", ResultStatus::PERMISSION_DENIED);
        }
        if (m_cfg.fail_move_to) {
            return Result<void>::fail("fake: move_by failed", ResultStatus::BACKEND_FAILURE);
        }
        if (!std::isfinite(dx) || !std::isfinite(dy)) {
            return Result<void>::fail("fake: non-finite move_by", ResultStatus::INVALID_REQUEST);
        }
        ++m_move_count;
        return Result<void>::ok();
    }

    // ─── Buttons ──────────────────────────────────────────────────────────

    Result<void> set_button(MouseButton button, bool down) override {
        std::lock_guard<std::mutex> lock(m_mutex);
        auto key = static_cast<uint8_t>(button);
        record("set_button", "btn=" + std::to_string(key) + " down=" + std::to_string(down));
        if (m_cfg.permission_denied) {
            return Result<void>::fail("fake: permission denied", ResultStatus::PERMISSION_DENIED);
        }
        if (m_cfg.fail_set_button) {
            return Result<void>::fail("fake: set_button failed", ResultStatus::BACKEND_FAILURE);
        }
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
        if (m_cfg.permission_denied) {
            return Result<void>::fail("fake: permission denied", ResultStatus::PERMISSION_DENIED);
        }
        if (m_cfg.fail_scroll) {
            return Result<void>::fail("fake: scroll failed", ResultStatus::BACKEND_FAILURE);
        }
        if (!std::isfinite(horizontal) || !std::isfinite(vertical)) {
            return Result<void>::fail("fake: non-finite scroll", ResultStatus::INVALID_REQUEST);
        }
        m_last_scroll_h = horizontal;
        m_last_scroll_v = vertical;
        ++m_scroll_count;
        return Result<void>::ok();
    }

    // ─── Keyboard ─────────────────────────────────────────────────────────

    Result<void> key_action(const KeyAction& action) override {
        std::lock_guard<std::mutex> lock(m_mutex);
        record("key_action", "key=" + std::to_string(static_cast<uint16_t>(action.key))
                              + " mods=" + std::to_string(action.modifiers.size())
                              + " down=" + std::to_string(action.down)
                              + " chord=" + std::to_string(action.atomic_chord));
        if (m_cfg.permission_denied) {
            return Result<void>::fail("fake: permission denied", ResultStatus::PERMISSION_DENIED);
        }
        if (!is_valid_semantic_key(action.key)) {
            return Result<void>::fail("fake: invalid semantic key", ResultStatus::INVALID_REQUEST);
        }
        // Validate modifiers: all must be modifier keys and unique
        std::unordered_set<uint16_t> seen_mods;
        for (SemanticKey mod : action.modifiers) {
            if (!is_modifier_key(mod)) {
                return Result<void>::fail("fake: non-modifier key in modifiers", ResultStatus::INVALID_REQUEST);
            }
            uint16_t mk = static_cast<uint16_t>(mod);
            if (!seen_mods.insert(mk).second) {
                return Result<void>::fail("fake: duplicate modifier in chord", ResultStatus::INVALID_REQUEST);
            }
        }

        if (action.atomic_chord) {
            // 1. Press modifiers in deterministic order
            std::vector<uint16_t> pressed_mods;
            for (SemanticKey mod : action.modifiers) {
                uint16_t mk = static_cast<uint16_t>(mod);
                if (m_cfg.fail_modifier_press) {
                    // Rollback already-pressed modifiers in reverse order
                    for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
                        m_keys_down.erase(*it);
                        ++m_key_up_count;
                        record("mod_up_rollback", std::to_string(*it));
                    }
                    return Result<void>::fail("fake: modifier press failed", ResultStatus::BACKEND_FAILURE);
                }
                m_keys_down.insert(mk);
                ++m_key_down_count;
                pressed_mods.push_back(mk);
                record("mod_down", std::to_string(mk));
            }

            // 2. Press main key
            uint16_t main_k = static_cast<uint16_t>(action.key);
            if (m_cfg.fail_key_action) {
                for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
                    m_keys_down.erase(*it);
                    ++m_key_up_count;
                    record("mod_up_rollback", std::to_string(*it));
                }
                return Result<void>::fail("fake: key_action failed", ResultStatus::BACKEND_FAILURE);
            }
            m_keys_down.insert(main_k);
            ++m_key_down_count;
            record("key_down", std::to_string(main_k));

            // 3. Release main key
            if (m_cfg.fail_key_release) {
                m_keys_down.erase(main_k);
                for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
                    m_keys_down.erase(*it);
                    ++m_key_up_count;
                }
                return Result<void>::fail("fake: key release failed", ResultStatus::BACKEND_FAILURE);
            }
            m_keys_down.erase(main_k);
            ++m_key_up_count;
            record("key_up", std::to_string(main_k));

            // 4. Release modifiers in reverse order
            for (auto it = pressed_mods.rbegin(); it != pressed_mods.rend(); ++it) {
                m_keys_down.erase(*it);
                ++m_key_up_count;
                record("mod_up", std::to_string(*it));
            }
            ++m_chord_count;
            return Result<void>::ok();
        }

        if (m_cfg.fail_key_action) {
            return Result<void>::fail("fake: key_action failed", ResultStatus::BACKEND_FAILURE);
        }
        auto key = static_cast<uint16_t>(action.key);
        if (action.down) {
            for (SemanticKey mod : action.modifiers) {
                uint16_t mk = static_cast<uint16_t>(mod);
                m_keys_down.insert(mk);
                ++m_key_down_count;
            }
            m_keys_down.insert(key);
            ++m_key_down_count;
        } else {
            m_keys_down.erase(key);
            ++m_key_up_count;
            for (auto it = action.modifiers.rbegin(); it != action.modifiers.rend(); ++it) {
                uint16_t mk = static_cast<uint16_t>(*it);
                m_keys_down.erase(mk);
                ++m_key_up_count;
            }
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
        if (m_cfg.fail_release_all) {
            return Result<void>::fail("fake: release_all failed", ResultStatus::BACKEND_FAILURE);
        }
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
        {
            std::lock_guard<std::mutex> lock(m_mutex);
            record("shutdown", "");
            if (m_cfg.fail_shutdown) {
                return Result<void>::fail("fake: shutdown failed", ResultStatus::BACKEND_FAILURE);
            }
        }
        return release_all();
    }

    // ─── Cursor query ─────────────────────────────────────────────────────

    Result<PointerTarget> get_cursor_position() override {
        std::lock_guard<std::mutex> lock(m_mutex);
        if (m_cfg.fail_cursor_query) {
            return Result<PointerTarget>::fail("fake: cursor query failed", ResultStatus::BACKEND_FAILURE);
        }
        return Result<PointerTarget>::ok({m_cursor_display, m_cursor_x, m_cursor_y});
    }

    void set_external_cursor_position(double nx, double ny, std::string display_id = "primary") {
        std::lock_guard<std::mutex> lock(m_mutex);
        m_cursor_x = nx;
        m_cursor_y = ny;
        m_cursor_display = std::move(display_id);
    }

    // ─── Inspection (test helpers) ────────────────────────────────────────

    std::vector<FakeCall> calls_snapshot() const {
        std::lock_guard<std::mutex> lock(m_mutex);
        return m_calls;
    }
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
    int chord_count()        const { std::lock_guard<std::mutex> l(m_mutex); return m_chord_count; }
    int release_all_count()  const { std::lock_guard<std::mutex> l(m_mutex); return m_release_all_count; }

    double last_scroll_h() const { std::lock_guard<std::mutex> l(m_mutex); return m_last_scroll_h; }
    double last_scroll_v() const { std::lock_guard<std::mutex> l(m_mutex); return m_last_scroll_v; }

    double cursor_x() const { std::lock_guard<std::mutex> l(m_mutex); return m_cursor_x; }
    double cursor_y() const { std::lock_guard<std::mutex> l(m_mutex); return m_cursor_y; }
    std::string cursor_display() const { std::lock_guard<std::mutex> l(m_mutex); return m_cursor_display; }

    Config& config() { return m_cfg; }
    void set_config(Config cfg) { std::lock_guard<std::mutex> l(m_mutex); m_cfg = std::move(cfg); }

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
    int    m_chord_count       = 0;
    int    m_release_all_count = 0;
    double m_last_scroll_h     = 0.0;
    double m_last_scroll_v     = 0.0;
};

} // namespace platform
} // namespace gestureflow
