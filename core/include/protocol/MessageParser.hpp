/**
 * @file protocol/MessageParser.hpp
 * @brief Parse, validate, and serialize versioned IPC message envelopes.
 *
 * Parses newline-delimited JSON messages from the Python input client.
 * Validates UTF-8 encoding, strict JSON grammar, protocol version,
 * session_id presence, sequence monotonicity, message type, payload fields,
 * modifier arrays, semantic keys, and coordinate/scroll bounds.
 */

#pragma once

#include "protocol/MessageEnvelope.hpp"
#include "platform/Types.hpp"
#include <optional>
#include <string>
#include <string_view>

namespace gestureflow {
namespace protocol {

struct ParseResult {
    bool                 ok     = false;
    platform::ResultStatus status = platform::ResultStatus::INVALID_REQUEST;
    std::string          error;
    MessageEnvelope      envelope;
};

/// Validate that a byte sequence is well-formed UTF-8 with no embedded NUL bytes.
bool is_valid_utf8(std::string_view input) noexcept;

/// Escape an arbitrary string for safe inclusion inside JSON quotes.
std::string json_escape(std::string_view raw);

/// Parse a single newline-delimited JSON message.
/// Also accepts the legacy flat GestureEvent JSON for backwards compatibility.
ParseResult parse_message(const std::string& json);

/// Validate that the sequence number is strictly greater than the previous one.
/// Returns true (and updates last_seq) if valid.
bool check_sequence(int64_t seq, int64_t& last_seq) noexcept;

/// Build a single-line JSON response envelope (terminated by '\n').
std::string build_response_json(
    const std::string& session_id,
    int64_t            sequence,
    const std::string& type,
    const std::string& payload_json
);

/// Build a structured ack or error JSON line for a command outcome.
std::string build_status_response_json(
    const std::string&     session_id,
    int64_t                sequence,
    const std::string&     request_type,
    platform::ResultStatus status,
    std::string_view       message = "",
    std::string_view       extra_fields_json = ""
);

} // namespace protocol
} // namespace gestureflow
