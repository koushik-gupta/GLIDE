mod shapes;
mod bot;
#[cfg(target_os = "linux")]
mod linux_board;
#[cfg(target_os = "linux")]
mod linux_blocks;
#[cfg(target_os = "linux")]
mod linux_gameplay;
mod search;
mod agenda;
mod local;
pub use local::known_site_url;
#[cfg(target_os = "linux")]
mod jev_navigation;
#[cfg(test)]
mod dive4_tests;
pub mod arena;
mod consent;
pub mod controller;
pub mod draft_stream;
pub mod executor;
pub mod fixture;
pub mod gate;
pub mod harness;
pub mod lens_flow;
mod point;
pub mod model_profile;
pub mod numbers;
pub mod observer;
pub mod plan_guard;
pub mod prepare;
pub mod prompt;
pub mod reflex_guard;
pub mod sandbox;
pub mod settle;
pub mod task_record;
pub mod thought_spec;
pub mod tictactoe;
pub mod verify;

pub use arena::{run_dive_arena, ArenaReport, ArenaScenarioOutcome};
pub use executor::{ExecutedAction, ToolExecutor};
pub use agenda::PausedTaskStatus;
pub use harness::{AgentHarness, AgentRunOutcome, LiveStatus, SessionTurn};
pub use prompt::system_prompt;
pub use sandbox::{
    run_sandbox_deterministic_tests, run_sandbox_window_process, run_test_case, SandboxHandle,
    TestCaseResult, TestMode,
};
pub use task_record::TaskRecord;
