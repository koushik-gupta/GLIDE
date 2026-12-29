//! Hosted turn loop. The parent translates capability IDs into checked plans,
//! presents the actual actions and returns local, correlated outcome codes.
use anyhow::{Context, Result, ensure};
use glide_agent::TaskRecord;
use glide_core::VerificationState;
use serde_json::{Value, json};
use std::collections::HashSet;

pub fn drive(
    task: &mut TaskRecord,
    limit: usize,
    mut exchange: impl FnMut(Value) -> Result<Value>,
) -> Result<(bool, String, usize)> {
    ensure!((1..=10).contains(&limit), "invalid step budget");
    let mut attempted = HashSet::new();
    let mut verified = 0usize;
    let mut turns = 0;
    let mut retry = false;
    let mut more = false;
    loop {
        if verified == limit || turns >= limit + 2 {
            return Ok((false, "limit".into(), turns));
        }
        turns += 1;
        let plan = exchange(json!({"op":"plan","run":task.id,"turn":turns,
            "verified":verified,"budget":limit-verified,"retry":retry}))?;
        ensure!(
            plan["run"] == task.id && plan["turn"] == turns,
            "stale proposal"
        );
        if plan["op"] == "answer" && turns == 1 {
            return Ok((true, "answer".into(), turns));
        }
        if plan["op"] == "stop" {
            return Ok((false, "blocked".into(), turns));
        }
        if plan["op"] == "keep" {
            ensure!(
                !retry && !task.unresolved_steps.is_empty(),
                "nothing to continue"
            );
        } else {
            ensure!(plan["op"] == "revise", "unknown proposal");
            let steps = plan["steps"].as_array().context("missing steps")?;
            more = plan["more"].as_bool().context("missing continuation")?;
            ensure!(
                !steps.is_empty() && steps.len() + verified + usize::from(more) <= limit,
                "invalid remaining plan"
            );
            let mut seen = attempted.clone();
            let mut pending = Vec::new();
            for step in steps {
                let id = step.as_str().context("step")?;
                ensure!(
                    id.len() == 64
                        && id.bytes().all(|b| b.is_ascii_hexdigit())
                        && seen.insert(id.to_owned()),
                    "duplicate or invalid step"
                );
                pending.push(id.to_owned());
            }
            task.unresolved_steps = pending;
        }
        let key = task.unresolved_steps[0].clone();
        ensure!(attempted.insert(key.clone()), "replayed action");
        task.record_verification(VerificationState::Checking, "");
        let result = exchange(json!({"op":"execute","run":task.id,"turn":turns,
            "verified":verified,"key":key,"remaining":task.unresolved_steps.len()}))?;
        ensure!(
            result["op"] == "result"
                && result["run"] == task.id
                && result["turn"] == turns
                && result["key"] == key,
            "stale receipt"
        );
        match result["status"].as_str() {
            Some("verified") => {
                verified += 1;
                task.record_effect(
                    verified,
                    result["tool"].as_str().context("operation")?,
                    &key,
                    VerificationState::Verified,
                );
                task.record_verification(VerificationState::Verified, key);
                task.unresolved_steps.remove(0);
                retry = false;
                if task.unresolved_steps.is_empty() && !more {
                    return Ok((true, "verified".into(), turns));
                }
            }
            Some("replaceable") => {
                task.record_verification(VerificationState::Blocked, "");
                retry = true;
            }
            _ => {
                task.record_verification(VerificationState::Uncertain, "");
                return Ok((false, "uncertain".into(), turns));
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use glide_core::SteerEvent;

    fn task() -> TaskRecord {
        TaskRecord::from_utterance(&SteerEvent::text_final("test", 1))
    }

    fn simulate(
        task: &mut TaskRecord,
        limit: usize,
        replies: Vec<Value>,
    ) -> Result<(bool, String, usize)> {
        let mut responses = replies.into_iter();
        drive(task, limit, |packet| {
            let mut reply = responses.next().context("unexpected extra turn")?;
            reply["run"] = packet["run"].clone();
            reply["turn"] = packet["turn"].clone();
            Ok(reply)
        })
    }

    fn plan(id: &str, more: bool) -> Value {
        json!({"op":"revise","steps":[id.repeat(64)],"more":more})
    }

    fn receipt(id: &str, status: &str) -> Value {
        json!({"op":"result","key":id.repeat(64),"tool":"example","status":status})
    }

    #[test]
    fn verified_prefix_survives_replanning_and_replacement() {
        let mut task = task();
        let (success, _, turns) = simulate(
            &mut task,
            2,
            vec![
                plan("a", true),
                receipt("a", "verified"),
                plan("b", false),
                receipt("b", "replaceable"),
                plan("c", false),
                receipt("c", "verified"),
            ],
        )
        .unwrap();
        assert!(success);
        assert_eq!(turns, 3);
        assert_eq!(task.completed_effects.len(), 2);
        assert!(task.unresolved_steps.is_empty());
    }

    #[test]
    fn stale_and_duplicate_receipts_do_not_advance() {
        let mut task = task();
        assert!(
            simulate(
                &mut task,
                2,
                vec![plan("a", false), receipt("b", "verified")]
            )
            .is_err()
        );
        assert!(task.completed_effects.is_empty());
        assert!(
            simulate(
                &mut task,
                2,
                vec![plan("a", true), receipt("a", "verified"), plan("a", false)]
            )
            .is_err()
        );
        assert_eq!(task.completed_effects.len(), 1);
    }

    #[test]
    fn uncertainty_and_budgets_stop_the_loop() {
        let mut task = task();
        assert!(simulate(&mut task, 1, vec![plan("a", true)]).is_err());
        let (ok, reason, _) = simulate(
            &mut task,
            1,
            vec![plan("a", false), receipt("a", "uncertain")],
        )
        .unwrap();
        assert!(!ok);
        assert_eq!(reason, "uncertain");
        assert!(task.completed_effects.is_empty());
    }
}
