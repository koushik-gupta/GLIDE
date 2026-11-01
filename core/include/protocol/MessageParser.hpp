/**
 * @file protocol/MessageParser.hpp
 * @brief Parse and validate versioned IPC message envelopes.
 *
 * Parses newline-delimited JSON messages from the Python input client.
 * Validates protocol version, session_id presence, sequence monotonicity,
 * message type, payload fields, and coordinate bounds.
 *
 * Unknown message types, unsupported protocol versions, invalid numeric
 * values, out-of-range coordinates, and excessive message sizes are rejected.
 */

#pragma once

#include "protocol/MessageEnvelope.hpp"
#include <string>
#include <optional>

namespace gestureflow {
namespace protocol {

struct ParseResult {
    bool              ok          = false;
    std::string       error;
    MessageEnvelope   envelope;
};

/// Parse a single newline-delimited JSON message.
/// Also accepts the legacy flat GestureEvent JSON for backwards compatibility.
ParseResult parse_message(const std::string& json);

/// Validate that the sequence number is greater than the previous one.
/// Returns true (and updates last_seq) if valid.
bool check_sequence(int64_t seq, int64_t& last_seq);

} // namespace protocol
} // namespace gestureflow
