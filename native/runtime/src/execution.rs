//! Inherited-pipe adapter for the vendored agent harness. The parent retains
//! permission checks and tool implementations. Only opaque plan digests cross here.
use super::{receive, send};
use anyhow::{Context, Result, bail, ensure};
use glide_agent::{
    TaskRecord,
    gate::{ActionKey, DispatchCheck, ExecutionGate, GateVerdict},
};
use glide_core::{SteerEvent, VerificationState};
use serde_json::{Value, json};
use std::{collections::HashSet, io};

struct Execution {
    gate: ExecutionGate,
    record: TaskRecord,
    epoch: u64,
    attempted: HashSet<String>,
    pending: Option<String>,
    remaining: u64,
    replace: bool,
}

fn number(q: &Value, key: &str) -> Result<u64> {
    q[key].as_u64().context("invalid counter")
}

fn digest(v: &Value) -> Result<String> {
    let s = v.as_str().context("missing digest")?;
    ensure!(
        s.len() == 64 && s.bytes().all(|c| c.is_ascii_hexdigit()),
        "bad digest"
    );
    Ok(s.to_owned())
}

impl Execution {
    fn begin(q: &Value) -> Result<Self> {
        let steps = q["steps"].as_array().context("missing steps")?;
        ensure!((1..=10).contains(&steps.len()), "invalid plan size");
        let mut record = TaskRecord::from_utterance(&SteerEvent::text_final("workflow", 1));
        record.unresolved_steps = steps.iter().map(digest).collect::<Result<_>>()?;
        let mut gate = ExecutionGate::new();
        gate.next_plan_revision();
        Ok(Self {
            gate,
            record,
            epoch: number(q, "epoch")?,
            attempted: HashSet::new(),
            pending: None,
            remaining: number(q, "retries")?.min(2),
            replace: false,
        })
    }

    fn apply(&mut self, q: &Value) -> Result<Value> {
        let seq = number(q, "seq")?;
        ensure!(
            q["run"].as_str() == Some(self.record.id.as_str())
                && seq == self.record.completed_effects.len() as u64 + 1
                && !self.record.unresolved_steps.is_empty(),
            "stale task"
        );
        let key = digest(&q["key"])?;
        let epoch = number(q, "epoch")?;
        ensure!(epoch == self.epoch, "session changed");
        match q["op"].as_str() {
            Some("dispatch") => {
                ensure!(
                    self.pending.is_none() && !self.attempted.contains(&key),
                    "duplicate"
                );
                if self.replace {
                    ensure!(
                        !self.record.unresolved_steps.contains(&key) && self.remaining > 0,
                        "invalid revision"
                    );
                    self.remaining -= 1;
                    self.gate.next_plan_revision();
                    self.record.unresolved_steps[0] = key.clone();
                    self.replace = false;
                }
                ensure!(key == self.record.unresolved_steps[0], "unapproved action");
                let tool = q["tool"].as_str().context("missing tool")?;
                ensure!(!tool.is_empty() && tool.len() <= 64, "bad tool");
                // Adapted from the local dispatch branch in glide-agent/src/harness.rs.
                // The same revision covers every step until an approved replacement.
                let exec_gate = &mut self.gate;
                let local_key = ActionKey {
                    run_id: self.record.id.clone(),
                    plan_revision: exec_gate.plan_revision(),
                    seq,
                };
                let verdict = exec_gate.check_and_commit(&DispatchCheck {
                    key: local_key,
                    action_cancel_generation: self.epoch,
                    current_cancel_generation: epoch,
                    action_dom_generation: exec_gate.dom_generation(),
                    provider_ready: q["ready"] == true,
                    tool,
                    args: &json!({"digest":key}),
                    bound_window: None,
                    current_window: None,
                    consequential_authorized: false,
                });
                ensure!(verdict == GateVerdict::Allow, "dispatch blocked");
                self.attempted.insert(key.clone());
                self.pending = Some(tool.to_owned());
                self.record
                    .record_verification(VerificationState::Checking, "");
            }
            Some("result") => {
                ensure!(key == self.record.unresolved_steps[0], "stale result");
                let tool = self.pending.take().context("no pending action")?;
                match q["status"].as_str() {
                    Some("verified") => {
                        self.record.record_effect(
                            seq as usize,
                            tool,
                            &key,
                            VerificationState::Verified,
                        );
                        self.record
                            .record_verification(VerificationState::Verified, key.clone());
                        self.record.unresolved_steps.remove(0);
                    }
                    Some("replaceable") if self.remaining > 0 => {
                        self.record
                            .record_verification(VerificationState::Blocked, "");
                        self.replace = true;
                    }
                    Some("uncertain" | "replaceable") => {
                        self.record
                            .record_verification(VerificationState::Uncertain, "");
                        self.gate.on_cancel();
                        self.remaining = 0;
                    }
                    _ => bail!("invalid outcome"),
                }
            }
            _ => bail!("invalid operation"),
        }
        Ok(
            json!({"run":self.record.id,"seq":seq,"key":key,"op":q["op"],
                  "verified":self.record.completed_effects.len(),
                  "remaining":self.record.unresolved_steps.len()}),
        )
    }
}

pub fn run() -> Result<()> {
    let mut input = io::stdin().lock();
    send(json!({"ready":1}))?;
    let mut active = None;
    while let Some(q) = receive(&mut input)? {
        if q["op"] == "begin" {
            let task = Execution::begin(&q)?;
            send(json!({"run":task.record.id}))?;
            active = Some(task);
        } else {
            send(active.as_mut().context("missing task")?.apply(&q)?)?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn task() -> Execution {
        Execution::begin(&json!({"epoch":7,"steps":["a".repeat(64),"b".repeat(64)],"retries":1}))
            .unwrap()
    }
    fn packet(t: &Execution, seq: u64, id: &str) -> Value {
        json!({"op":"dispatch","run":t.record.id,"seq":seq,"key":id.repeat(64),"epoch":7,"ready":true,"tool":"example"})
    }
    fn finish(t: &mut Execution, mut q: Value, status: &str) -> Result<Value> {
        q["op"] = json!("result");
        q["status"] = json!(status);
        t.apply(&q)
    }
    #[test]
    fn requires_order_current_epoch_and_matching_receipt() {
        let mut t = task();
        let a = packet(&t, 1, "a");
        let b = packet(&t, 2, "b");
        for (field, bad) in [
            ("epoch", json!(9)),
            ("run", json!("old")),
            ("ready", json!(false)),
            ("key", b["key"].clone()),
        ] {
            let mut q = a.clone();
            q[field] = bad;
            assert!(t.apply(&q).is_err());
        }
        assert!(t.apply(&b).is_err());
        assert!(finish(&mut t, a.clone(), "verified").is_err());
        t.apply(&a).unwrap();
        assert!(t.apply(&a).is_err());
        assert!(t.apply(&b).is_err());
        assert_eq!(
            finish(&mut t, a.clone(), "verified").unwrap()["remaining"],
            1
        );
        assert!(t.apply(&a).is_err());
        t.apply(&b).unwrap();
        assert_eq!(
            finish(&mut t, b.clone(), "verified").unwrap()["verified"],
            2
        );
        assert!(t.apply(&b).is_err());
    }
    #[test]
    fn replacement_cannot_repeat_or_steal_a_future_step() {
        let mut t = task();
        let a = packet(&t, 1, "a");
        t.apply(&a).unwrap();
        finish(&mut t, a.clone(), "replaceable").unwrap();
        assert!(t.apply(&a).is_err());
        let future = packet(&t, 1, "b");
        assert!(t.apply(&future).is_err());
        let c = packet(&t, 1, "c");
        t.apply(&c).unwrap();
        finish(&mut t, c, "replaceable").unwrap();
        let d = packet(&t, 1, "d");
        assert!(t.apply(&d).is_err());
        assert_eq!(t.gate.stats().allowed, 2);
    }
    #[test]
    fn uncertain_outcome_stops_every_suffix() {
        let mut t = task();
        let a = packet(&t, 1, "a");
        t.apply(&a).unwrap();
        finish(&mut t, a.clone(), "uncertain").unwrap();
        assert!(t.apply(&a).is_err());
        for (seq, id) in [(1, "c"), (2, "b")] {
            let q = packet(&t, seq, id);
            assert!(t.apply(&q).is_err());
        }
    }
}
