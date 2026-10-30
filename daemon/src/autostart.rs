//! Start-at-boot registration.
//!
//! GestureFlow is a background utility: the whole point is that it is already
//! running by the time the user sits down, and the settings window is something
//! they open occasionally rather than launch. That means the installer has to
//! register a boot entry, and the tray menu has to be able to undo it.
//!
//! Implementation: the per-user Run key under HKCU. Three reasons over the
//! alternatives:
//!
//!   · HKCU needs no elevation, so toggling it never triggers a UAC prompt —
//!     an admin prompt for "start when I log in" is a bad trade.
//!   · A Run entry starts at *login*, not at boot, which is correct: there is
//!     no camera or desktop session before login, so a machine-level service
//!     would start into a context where the engine cannot do anything.
//!   · `reg.exe` is present on every Windows install, so this needs no extra
//!     crate and no COM initialisation.
//!
//! The registered command is the daemon itself with `--tray`, which means
//! "start hidden": at login the engine comes up and the window stays out of the
//! way until the user asks for it from the tray.

use anyhow::{Context, Result};
use std::process::Command;

/// `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` — the per-user startup
/// list. Exposed as a constant so the tray and the settings API agree.
const RUN_KEY: &str = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run";
const VALUE_NAME: &str = "GestureFlow";

/// The exact command that will run at login.
///
/// Quoted, because the executable normally lives under
/// `C:\Program Files\...` — an unquoted path with a space is the classic
/// auto-start bug, where Windows runs `C:\Program` and silently fails.
fn command_line() -> Result<String> {
    let exe = std::env::current_exe().context("could not resolve the daemon's own path")?;
    Ok(format!("\"{}\" --tray", exe.display()))
}

/// True when the Run entry exists, whatever it points at.
pub fn is_enabled() -> bool {
    Command::new("reg")
        .args(["query", RUN_KEY, "/v", VALUE_NAME])
        .output()
        .map(|out| out.status.success())
        .unwrap_or(false)
}

/// Register (or refresh) the Run entry.
///
/// Always rewritten rather than skipped when it already exists: the recorded
/// path goes stale the moment the app is updated or moved, and a stale entry is
/// worse than none because it fails silently at login.
pub fn enable() -> Result<String> {
    let command = command_line()?;

    let output = Command::new("reg")
        .args([
            "add",
            RUN_KEY,
            "/v",
            VALUE_NAME,
            "/t",
            "REG_SZ",
            "/d",
            &command,
            "/f",
        ])
        .output()
        .context("failed to run reg.exe")?;

    if !output.status.success() {
        anyhow::bail!(
            "reg add failed: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        );
    }

    Ok(command)
}

/// Remove the Run entry. Succeeds even if it was never there.
pub fn disable() -> Result<()> {
    let output = Command::new("reg")
        .args(["delete", RUN_KEY, "/v", VALUE_NAME, "/f"])
        .output()
        .context("failed to run reg.exe")?;

    // `reg delete` returns a non-zero code when the value is absent, which is
    // the desired end state either way — so only propagate real failures.
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        if !stderr.contains("unable to find") && !stderr.contains("ERROR_FILE_NOT_FOUND") {
            anyhow::bail!("reg delete failed: {}", stderr.trim());
        }
    }

    Ok(())
}

