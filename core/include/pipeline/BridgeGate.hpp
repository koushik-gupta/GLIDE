#pragma once

#include "protocol/MessageEnvelope.hpp"
#include <atomic>
#include <cstdint>
#include <string>

namespace gestureflow::pipeline {

// The native input thread can revoke a move even while the camera worker
// is stalled. Each user action invalidates requests from the previous epoch.
class BridgeGate {
    static constexpr uint64_t active = 1, center = 2;
    std::atomic<uint64_t> state{0};

    void transition(uint64_t flags) noexcept {
        auto old = state.load();
        while (!state.compare_exchange_weak(old, ((old | 3ULL) + 1) | flags)) {}
    }

#ifdef _WIN32
    static constexpr bool virtual_desktop = true;
#else
    static constexpr bool virtual_desktop = false;
#endif
    bool hand = false, buttons = false, voice = false, hands_free = false;
    // The center bit alone denotes voice without pointer ownership.
    static constexpr uint64_t voice_only = center;

public:
    void enable_hand_mode(bool allow_buttons, bool voice_controls = false) noexcept {
        hand = true;
        buttons = allow_buttons;
        voice = voice_controls;
    }
    void enable_hands_free() noexcept { hands_free = hand && voice; }
    void begin_session() noexcept {
        // A new process may start once. Reconnect, pause and watchdog never rearm.
        uint64_t initial = 0;
        if (!hands_free || !state.compare_exchange_strong(initial, 4 | active)) pause();
    }
    void physical_override() noexcept {
        auto old = state.load();
        while ((old & active) && !state.compare_exchange_weak(
            old, ((old | 3ULL) + 1) | (hands_free ? voice_only : 0))) {}
    }
    bool hand_mode() const noexcept { return hand; }
    uint64_t epoch() const noexcept { return state.load(); }
    void pause() noexcept { transition(0); }
    void toggle() noexcept { transition(enabled() ? 0 : active); }
    bool enabled() const noexcept { return (state.load() & active) != 0; }
    void recenter() noexcept {
        if (enabled()) transition(active | center);
    }

    std::string health_fields() const {
        const auto snapshot = state.load();
        return ",\"bridge_epoch\":" + std::to_string(snapshot)
            + ",\"bridge_virtual\":" + (virtual_desktop ? "true" : "false")
            + ",\"voice_controls\":" + (voice ? "true" : "false")
            + ",\"hand_buttons\":" + (buttons ? "true" : "false")
            + ",\"hand_mode\":" + (hand ? "true" : "false")
            + ",\"bridge_active\":" + ((snapshot & active) ? "true" : "false")
            + ",\"hands_free\":" + (hands_free ? "true" : "false")
            + ",\"assistant_active\":" + ((hands_free && (snapshot & 3)) ? "true" : "false")
            + ",\"bridge_center\":" + ((snapshot & center) && (snapshot & active) ? "true" : "false");
    }

    bool allows(const protocol::MessageEnvelope& env) const {
        using Type = protocol::MessageType;
        switch (env.type) {
            case Type::PointerMove: {
                const auto snapshot = state.load();
                return (snapshot & active) && (env.pointer_move.display_id == "primary"
                    || (virtual_desktop && env.pointer_move.display_id == "virtual"))
                    && env.pointer_move.source == (hand ? "hand-" : "bridge-") + std::to_string(snapshot);
            }
            case Type::ButtonSet: {
                const auto snapshot = state.load();
                return buttons && (snapshot & active)
                    && (env.button_set.button == "left" || env.button_set.button == "right")
                    && env.button_set.source == "hand-" + std::to_string(snapshot);
            }
            case Type::Scroll: {
                const auto snapshot = state.load();
                return voice && (snapshot & active) && env.scroll.horizontal == 0
                    && (env.scroll.vertical == 1 || env.scroll.vertical == -1)
                    && env.scroll.source == "voice-" + std::to_string(snapshot);
            }
            case Type::Heartbeat:
            case Type::HealthStatus:
            case Type::CursorQuery:
            case Type::DisplayQuery:
            case Type::InputReleaseAll:
            case Type::ControlPause:
            case Type::ControlEmergencyStop:
            case Type::SessionShutdown:
                return true;
            case Type::ControlResume:
                return enabled();
            default:
                return false;
        }
    }
};
} // namespace gestureflow::pipeline
