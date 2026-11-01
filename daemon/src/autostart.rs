//! Start-at-boot registration (Cross-Platform).
//!
//! Uses per-user Run key on Windows, LaunchAgent plist on macOS,
//! and XDG autostart desktop entry on Linux.

use anyhow::{Context, Result};
use std::path::PathBuf;

fn command_line() -> Result<String> {
    let exe = std::env::current_exe().context("could not resolve the daemon's own path")?;
    Ok(format!("\"{}\" --tray", exe.display()))
}

#[cfg(windows)]
const RUN_KEY: &str = r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run";
#[cfg(windows)]
const VALUE_NAME: &str = "GestureFlow";

#[cfg(not(windows))]
fn autostart_file_path() -> Option<PathBuf> {
    let home = std::env::var_os("HOME").map(PathBuf::from)?;
    #[cfg(target_os = "macos")]
    {
        Some(
            home.join("Library")
                .join("LaunchAgents")
                .join("com.gestureflow.daemon.plist"),
        )
    }
    #[cfg(not(target_os = "macos"))]
    {
        let config_base = std::env::var_os("XDG_CONFIG_HOME")
            .map(PathBuf::from)
            .unwrap_or_else(|| home.join(".config"));
        Some(config_base.join("autostart").join("gestureflow.desktop"))
    }
}

pub fn is_enabled() -> bool {
    #[cfg(windows)]
    {
        use std::process::Command;
        Command::new("reg")
            .args(["query", RUN_KEY, "/v", VALUE_NAME])
            .output()
            .map(|out| out.status.success())
            .unwrap_or(false)
    }
    #[cfg(not(windows))]
    {
        autostart_file_path().map(|p| p.is_file()).unwrap_or(false)
    }
}

pub fn enable() -> Result<String> {
    let command = command_line()?;

    #[cfg(windows)]
    {
        use std::process::Command;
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

    #[cfg(not(windows))]
    {
        let path = autostart_file_path().context("HOME directory is not set")?;
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)?;
        }
        let exe = std::env::current_exe().context("could not resolve current_exe")?;
        #[cfg(target_os = "macos")]
        let content = format!(
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n\
             <!DOCTYPE plist PUBLIC \"-//Apple//DTD PLIST 1.0//EN\" \"http://www.apple.com/DTDs/PropertyList-1.0.dtd\">\n\
             <plist version=\"1.0\">\n<dict>\n\
             <key>Label</key><string>com.gestureflow.daemon</string>\n\
             <key>ProgramArguments</key><array><string>{}</string><string>--tray</string></array>\n\
             <key>RunAtLoad</key><true/>\n\
             </dict>\n</plist>\n",
            exe.display()
        );
        #[cfg(not(target_os = "macos"))]
        let content = format!(
            "[Desktop Entry]\nType=Application\nName=GestureFlow\nExec={} --tray\nTerminal=false\n",
            exe.display()
        );
        std::fs::write(&path, content)?;
        Ok(command)
    }
}

pub fn disable() -> Result<()> {
    #[cfg(windows)]
    {
        use std::process::Command;
        let output = Command::new("reg")
            .args(["delete", RUN_KEY, "/v", VALUE_NAME, "/f"])
            .output()
            .context("failed to run reg.exe")?;

        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            if !stderr.contains("unable to find") && !stderr.contains("ERROR_FILE_NOT_FOUND") {
                anyhow::bail!("reg delete failed: {}", stderr.trim());
            }
        }
        Ok(())
    }

    #[cfg(not(windows))]
    {
        if let Some(path) = autostart_file_path() {
            if path.exists() {
                std::fs::remove_file(path)?;
            }
        }
        Ok(())
    }
}
