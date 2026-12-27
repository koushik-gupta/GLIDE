#include "pipeline/BridgeGate.hpp"
#include <string>

int main() {
    using gestureflow::pipeline::BridgeGate;
    BridgeGate legacy;
    legacy.enable_hand_mode(true, true);
    legacy.begin_session();
    if (legacy.enabled()) return 1;
    BridgeGate gate;
    gate.enable_hand_mode(true, true);
    gate.enable_hands_free();
    gate.begin_session();
    if (!gate.enabled()) return 2;
    auto first = gate.epoch();
    gate.physical_override();
    if (gate.enabled() || gate.epoch() == first ||
        gate.health_fields().find("\"assistant_active\":true") == std::string::npos ||
        gate.health_fields().find("\"bridge_center\":false") == std::string::npos) return 3;
    gate.toggle();
    if (!gate.enabled()) return 4;
    gate.toggle();
    if (gate.enabled() || gate.health_fields().find("\"assistant_active\":false") == std::string::npos) return 5;
    gate.begin_session();
    if (gate.enabled()) return 6;
    BridgeGate paused;
    paused.enable_hand_mode(true, true);
    paused.enable_hands_free();
    paused.pause();
    paused.begin_session();
    return paused.enabled() ? 7 : 0;
}
