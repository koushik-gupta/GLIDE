//! Opt-in FlashCUA-inspired Real-time Interaction Language (RIL) compact action dialect (D4.6).
//!
//! Default OFF (`AppConfig::dive4_experiments.compact_ril_dialect == false`). JSON remains the
//! primary wire format. When explicitly enabled per provider, lowers validated compact records
//! such as `«click!e12>type!"hello \"world\"">key!return>scroll!down,4»` or `«click!511,413»`
//! strictly into typed `PlannedStep` values checked by `validate_tool_schema` and `ExecutionGate`.

use crate::decision::PlannedStep;
use crate::stream_parser::{is_consequential_step, is_navigation_tool, validate_tool_schema, StreamParseEvent, StreamedAction};
use serde_json::json;

pub const MAX_RIL_BUFFER_BYTES: usize = 16 * 1024;
pub const MAX_RIL_STEPS: usize = 16;

/// Incremental, escape-aware streaming parser for opt-in RIL compact actions.
/// Handles arbitrary chunk splits across UTF-8 characters, quotes, and backslash escapes (`\"`, `\\`, `\>`).
#[derive(Debug, Default)]
pub struct RilStreamParser {
    buf: String,
    started: bool,
    finished: bool,
    failed: bool,
    seq: u64,
    in_quotes: bool,
    escaped: bool,
    current_token: String,
}

impl RilStreamParser {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn has_failed(&self) -> bool {
        self.failed
    }

    pub fn push_chunk(&mut self, chunk: &str) -> Vec<StreamParseEvent> {
        if self.failed || self.finished || chunk.is_empty() {
            return Vec::new();
        }
        if self.buf.len() + chunk.len() > MAX_RIL_BUFFER_BYTES {
            self.failed = true;
            return vec![StreamParseEvent::Rejected {
                reason: "RIL stream exceeded max safety size limit".into(),
            }];
        }
        self.buf.push_str(chunk);
        let mut events = Vec::new();

        for ch in chunk.chars() {
            if !self.started {
                if ch.is_whitespace() {
                    continue;
                }
                if ch == '«' {
                    self.started = true;
                    continue;
                }
                self.failed = true;
                events.push(StreamParseEvent::Rejected {
                    reason: format!("RIL stream must begin with '«', got {:?}", ch),
                });
                return events;
            }

            if self.in_quotes {
                if self.escaped {
                    self.current_token.push('\\');
                    self.current_token.push(ch);
                    self.escaped = false;
                } else if ch == '\\' {
                    self.escaped = true;
                } else if ch == '"' {
                    self.current_token.push('"');
                    self.in_quotes = false;
                } else {
                    self.current_token.push(ch);
                }
                continue;
            }

            match ch {
                '"' => {
                    self.in_quotes = true;
                    self.current_token.push('"');
                }
                '>' => {
                    let atom = std::mem::take(&mut self.current_token);
                    if let Some(ev) = self.emit_atom(&atom) {
                        let stop = matches!(ev, StreamParseEvent::Rejected { .. } | StreamParseEvent::Done { .. });
                        events.push(ev);
                        if stop {
                            return events;
                        }
                    }
                }
                '»' => {
                    let atom = std::mem::take(&mut self.current_token);
                    if !atom.trim().is_empty() {
                        if let Some(ev) = self.emit_atom(&atom) {
                            events.push(ev);
                        }
                    }
                    self.finished = true;
                    return events;
                }
                _ => self.current_token.push(ch),
            }
        }
        events
    }

    pub fn finish(&mut self) -> Vec<StreamParseEvent> {
        if self.failed || self.finished {
            return Vec::new();
        }
        if self.in_quotes || self.escaped || !self.current_token.trim().is_empty() {
            self.failed = true;
            return vec![StreamParseEvent::Rejected {
                reason: "unterminated RIL record or unclosed quote".into(),
            }];
        }
        self.finished = true;
        Vec::new()
    }

    fn emit_atom(&mut self, raw: &str) -> Option<StreamParseEvent> {
        let atom = raw.trim();
        if atom.is_empty() {
            return None;
        }
        if self.seq as usize >= MAX_RIL_STEPS {
            self.failed = true;
            return Some(StreamParseEvent::Rejected {
                reason: "RIL stream exceeded max step cap".into(),
            });
        }
        let Some((verb_raw, arg_raw)) = atom.split_once('!') else {
            self.failed = true;
            return Some(StreamParseEvent::Rejected {
                reason: format!("RIL atom missing '!' delimiter: {}", atom),
            });
        };
        let verb = verb_raw.trim().to_ascii_lowercase();
        let arg = arg_raw.trim();
        let next_seq = self.seq + 1;

        let step = match verb.as_str() {
            "done" => {
                let summary = match parse_ril_string(arg) {
                    Ok(s) => s,
                    Err(reason) => {
                        self.failed = true;
                        return Some(StreamParseEvent::Rejected { reason });
                    }
                };
                self.seq = next_seq;
                self.finished = true;
                return Some(StreamParseEvent::Done {
                    seq: next_seq,
                    summary,
                });
            }
            "click" => {
                if let Some((xs, ys)) = arg.split_once(',') {
                    let (Ok(x), Ok(y)) = (xs.trim().parse::<i64>(), ys.trim().parse::<i64>()) else {
                        self.failed = true;
                        return Some(StreamParseEvent::Rejected {
                            reason: format!("invalid RIL click coordinates: {arg}"),
                        });
                    };
                    PlannedStep {
                        tool: "click".into(),
                        args: json!({"x": x, "y": y}),
                    }
                } else if arg.starts_with('"') {
                    let name = match parse_ril_string(arg) {
                        Ok(s) => s,
                        Err(reason) => {
                            self.failed = true;
                            return Some(StreamParseEvent::Rejected { reason });
                        }
                    };
                    PlannedStep {
                        tool: "click".into(),
                        args: json!({"name": name}),
                    }
                } else if !arg.is_empty() && arg.chars().all(|c| c.is_ascii_alphanumeric() || c == '_') {
                    PlannedStep {
                        tool: "click".into(),
                        args: json!({"id": arg}),
                    }
                } else {
                    self.failed = true;
                    return Some(StreamParseEvent::Rejected {
                        reason: format!("invalid RIL click target: {arg}"),
                    });
                }
            }
            "scroll" => {
                let (dir, amt) = match arg.split_once(',') {
                    Some((d, a)) => match a.trim().parse::<i64>() {
                        Ok(n) if (1..=30).contains(&n) => (d.trim().to_ascii_lowercase(), n),
                        _ => {
                            self.failed = true;
                            return Some(StreamParseEvent::Rejected {
                                reason: format!("invalid RIL scroll amount: {arg}"),
                            });
                        }
                    },
                    None => (arg.to_ascii_lowercase(), 6),
                };
                if !matches!(dir.as_str(), "up" | "down" | "left" | "right") {
                    self.failed = true;
                    return Some(StreamParseEvent::Rejected {
                        reason: format!("invalid RIL scroll direction: {dir}"),
                    });
                }
                PlannedStep {
                    tool: "scroll".into(),
                    args: json!({"direction": dir, "amount": amt}),
                }
            }
            "key" => {
                if arg.is_empty() || arg.contains(char::is_whitespace) {
                    self.failed = true;
                    return Some(StreamParseEvent::Rejected {
                        reason: format!("invalid RIL key: {arg}"),
                    });
                }
                let keys = if arg.eq_ignore_ascii_case("return") {
                    "enter"
                } else {
                    arg
                };
                PlannedStep {
                    tool: "hotkey".into(),
                    args: json!({"keys": keys}),
                }
            }
            "type" => {
                let text = match parse_ril_string(arg) {
                    Ok(s) => s,
                    Err(reason) => {
                        self.failed = true;
                        return Some(StreamParseEvent::Rejected { reason });
                    }
                };
                PlannedStep {
                    tool: "type_text".into(),
                    args: json!({"text": text}),
                }
            }
            "open" => {
                let url = match parse_ril_string(arg) {
                    Ok(s) => s,
                    Err(reason) => {
                        self.failed = true;
                        return Some(StreamParseEvent::Rejected { reason });
                    }
                };
                PlannedStep {
                    tool: "open_url".into(),
                    args: json!({"url": url}),
                }
            }
            other => {
                self.failed = true;
                return Some(StreamParseEvent::Rejected {
                    reason: format!("disallowed RIL verb '{}'", other),
                });
            }
        };

        if let Err(reason) = validate_tool_schema(&step.tool, &step.args) {
            self.failed = true;
            return Some(StreamParseEvent::Rejected { reason });
        }

        self.seq = next_seq;
        let invalidates_elements = is_navigation_tool(&step.tool);
        let is_consequential = is_consequential_step(&step.tool, &step.args);
        Some(StreamParseEvent::Action(StreamedAction {
            seq: next_seq,
            step,
            invalidates_elements,
            is_consequential,
        }))
    }
}

fn parse_ril_string(raw: &str) -> Result<String, String> {
    let trimmed = raw.trim();
    if !(trimmed.starts_with('"') && trimmed.ends_with('"') && trimmed.len() >= 2) {
        return Err(format!("expected quoted RIL string, got: {trimmed}"));
    }
    let inner = &trimmed[1..trimmed.len() - 1];
    let mut out = String::with_capacity(inner.len());
    let mut chars = inner.chars();
    while let Some(c) = chars.next() {
        if c == '\\' {
            match chars.next() {
                Some('"') => out.push('"'),
                Some('\\') => out.push('\\'),
                Some('>') => out.push('>'),
                Some('»') => out.push('»'),
                Some('n') => out.push('\n'),
                Some('t') => out.push('\t'),
                Some(other) => return Err(format!("unsupported RIL escape '\\{other}'")),
                None => return Err("dangling escape at end of RIL string".into()),
            }
        } else {
            out.push(c);
        }
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn lowers_split_chunks_with_escaped_delimiters_and_rejects_disallowed_verbs() {
        let mut p = RilStreamParser::new();
        // Split right across an escaped quote and '>' delimiter inside quoted text!
        let e1 = p.push_chunk(r#"«click!e12>type!"hello \"a>b\" world"#);
        assert_eq!(e1.len(), 1);
        assert!(matches!(&e1[0], StreamParseEvent::Action(a) if a.seq == 1 && a.step.tool == "click" && a.step.args["id"] == "e12"));

        let e2 = p.push_chunk(r#"">key!return>scroll!down,4>click!511,413»"#);
        assert_eq!(e2.len(), 4);
        match &e2[0] {
            StreamParseEvent::Action(a) => {
                assert_eq!(a.seq, 2);
                assert_eq!(a.step.tool, "type_text");
                assert_eq!(a.step.args["text"], r#"hello "a>b" world"#);
            }
            other => panic!("unexpected: {other:?}"),
        }
        assert!(matches!(&e2[1], StreamParseEvent::Action(a) if a.step.tool == "hotkey" && a.step.args["keys"] == "enter"));
        assert!(matches!(&e2[2], StreamParseEvent::Action(a) if a.step.tool == "scroll" && a.step.args["amount"] == 4));
        assert!(matches!(&e2[3], StreamParseEvent::Action(a) if a.step.tool == "click" && a.step.args["x"] == 511 && a.step.args["y"] == 413));
        assert!(p.finish().is_empty());

        // Escaped backslash + quote split right across chunks never breaks out of quotes!
        let mut p2 = RilStreamParser::new();
        assert!(p2.push_chunk("«type!\"a\\").is_empty());
        let evs = p2.push_chunk("\" > b\"»");
        assert_eq!(evs.len(), 1);
        assert!(matches!(&evs[0], StreamParseEvent::Action(a) if a.step.args["text"] == "a\" > b"));

        // Disallowed verb is rejected!
        let mut p3 = RilStreamParser::new();
        let bad = p3.push_chunk("«shell!\"rm -rf /\"»");
        assert!(matches!(bad.as_slice(), [StreamParseEvent::Rejected { .. }]));
        assert!(p3.has_failed());
    }
}
