//! Detects vendor CLIs that are too old for the commands GLIDE runs.
use crate::discovery::{account_env, spawn_cli_command};
use glide_core::ProviderKind;
use serde::{Deserialize, Serialize};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::Duration;

type Version = (u64, u64, u64);

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct OutdatedCli {
    pub installed: String,
    pub required: String,
    pub update_command: String,
}

impl OutdatedCli {
    pub fn message(&self, name: &str) -> String {
        format!(
            "{name} CLI {} is too old. GLIDE needs {} or later. To update, run: {}",
            self.installed, self.required, self.update_command
        )
    }
}

/// What `--version` said about a CLI.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CliVersion {
    /// New enough, or a provider with no minimum.
    Supported,
    Outdated(OutdatedCli),
    /// Timed out, failed to run or printed no version, for example halfway through an update.
    Unknown,
}

fn minimum(kind: &ProviderKind) -> Option<Version> {
    match kind {
        // First release with `agy login`, `agy login --status` and `agy logout`.
        ProviderKind::Antigravity => Some((1, 5, 28)),
        // First release with `codex app-server --listen stdio://`.
        ProviderKind::Codex => Some((0, 100, 0)),
        // First release with `claude auth login`, `claude auth status` and `claude auth logout`.
        ProviderKind::Claude => Some((2, 1, 41)),
        _ => None,
    }
}

/// Reads `1.5.10`, `codex-cli 0.180.0-alpha.5.1` and similar.
fn parse_version(output: &str) -> Option<(String, Version)> {
    output.split_whitespace().find_map(|word| {
        let word = word.strip_prefix('v').unwrap_or(word);
        let mut parts = word.split(['-', '+']).next()?.split('.').map(|n| n.parse().ok());
        let version = (parts.next()??, parts.next()??, parts.next()??);
        Some((word.to_owned(), version))
    })
}

/// Call this before any other command: old Codex and Claude releases have no sign-in subcommand
/// and would treat `login status` or `auth status` as a prompt.
pub async fn check_version(kind: &ProviderKind, path: &Path) -> CliVersion {
    let Some(required) = minimum(kind) else { return CliVersion::Supported };
    let Some((installed, version)) = read_version(kind, path).await else { return CliVersion::Unknown };
    if version >= required { return CliVersion::Supported; }
    CliVersion::Outdated(OutdatedCli {
        installed,
        required: format!("{}.{}.{}", required.0, required.1, required.2),
        update_command: update_command(kind, path),
    })
}

async fn read_version(kind: &ProviderKind, path: &Path) -> Option<(String, Version)> {
    let mut cmd = spawn_cli_command(path, &["--version"]);
    cmd.current_dir(std::env::temp_dir()).env_clear().envs(account_env(kind, None).ok()?)
        .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).kill_on_drop(true);
    #[cfg(windows)]
    cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    let out = tokio::time::timeout(Duration::from_secs(6), cmd.output()).await.ok()?.ok()?;
    if !out.status.success() { return None; }
    parse_version(&String::from_utf8_lossy(&out.stdout))
}

/// The command that updates this copy, based on where it was installed from.
fn update_command(kind: &ProviderKind, path: &Path) -> String {
    let target = std::fs::canonicalize(path).unwrap_or_else(|_| path.to_path_buf());
    let (cask, npm) = match kind {
        ProviderKind::Codex => ("codex", Some("@openai/codex@latest")),
        ProviderKind::Claude => ("claude-code", Some("@anthropic-ai/claude-code@latest")),
        _ => ("antigravity-cli", None),
    };
    if from_homebrew(path, &target) {
        // Claude Code has a stable and a `@latest` cask, so name the installed one.
        let mut dirs = target.iter().skip_while(|dir| *dir != "Caskroom");
        let cask = dirs.nth(1).and_then(|dir| dir.to_str()).unwrap_or(cask);
        // Refresh first: an old Homebrew cannot read the current cask definitions.
        return format!("brew update && brew upgrade --cask {cask}");
    }
    #[cfg(windows)]
    if path.components().any(|dir| dir.as_os_str().eq_ignore_ascii_case("WinGet")) {
        let id = match kind {
            ProviderKind::Codex => "OpenAI.Codex",
            ProviderKind::Claude => "Anthropic.ClaudeCode",
            _ => "Google.AntigravityCLI",
        };
        return format!("winget upgrade --exact --id {id}");
    }
    if let Some(package) = npm {
        if target.components().any(|dir| dir.as_os_str() == ".bun") {
            return format!("bun install -g {package}");
        }
        if !cfg!(windows) && let Some(prefix) = npm_prefix(&target) {
            // npm's current prefix can differ from the one this copy lives in.
            return format!("npm install -g --prefix {} {package}", shell_quote(&prefix));
        }
        // On Windows npm puts its launchers straight into `%APPDATA%\npm`.
        let npm_launcher = cfg!(windows) && path.parent().is_some_and(|dir| dir.ends_with("npm"));
        if *kind == ProviderKind::Codex || npm_launcher {
            return format!("npm install -g {package}");
        }
    }
    // `agy` and Claude Code's own installer update themselves. The shell may not find this copy,
    // or may find another one first, so spell it out.
    match kind {
        ProviderKind::Claude if cfg!(windows) => "claude update".into(),
        _ if cfg!(windows) => "agy update".into(),
        _ => format!("{} update", shell_quote(path)),
    }
}

fn from_homebrew(path: &Path, target: &Path) -> bool {
    // npm packages installed with Homebrew's Node share its bin folder.
    if target.components().any(|dir| dir.as_os_str() == "node_modules") { return false; }
    path.starts_with("/opt/homebrew") || target.components().any(|dir| dir.as_os_str() == "Caskroom")
}

/// `<prefix>/lib/node_modules/@openai/codex/…` → `<prefix>`
fn npm_prefix(target: &Path) -> Option<PathBuf> {
    target.ancestors().find(|dir| dir.ends_with("lib/node_modules"))?.ancestors().nth(2).map(Path::to_path_buf)
}

fn shell_quote(path: &Path) -> String {
    let path = path.to_string_lossy();
    if path.chars().all(|c| c.is_ascii_alphanumeric() || "/._-+@".contains(c)) {
        path.into_owned()
    } else {
        format!("'{}'", path.replace('\'', r"'\''"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_vendor_version_output() {
        let version = |s| parse_version(s).map(|v| v.1);
        assert_eq!(version("1.5.10\n"), Some((1, 5, 10)));
        assert_eq!(version("0.1.2504161551\n"), Some((0, 1, 2504161551)));
        assert_eq!(version("codex-cli 0.180.0-alpha.5.1\n"), Some((0, 180, 0)));
        assert_eq!(version("agy v1.6.4 (build 7)"), Some((1, 6, 4)));
        assert_eq!(version("Missing OpenAI API key."), None);
        assert_eq!(version(""), None);
    }

    #[test]
    fn minimums_compare_as_numbers() {
        let old = |kind, s| parse_version(s).unwrap().1 < minimum(&kind).unwrap();
        assert!(old(ProviderKind::Antigravity, "1.5.10"));
        assert!(old(ProviderKind::Antigravity, "1.5.9"));
        assert!(!old(ProviderKind::Antigravity, "1.5.28"));
        assert!(!old(ProviderKind::Antigravity, "1.6.0"));
        assert!(old(ProviderKind::Codex, "0.1.2504161551"));
        assert!(old(ProviderKind::Codex, "0.99.0"));
        assert!(!old(ProviderKind::Codex, "0.100.0"));
        assert!(old(ProviderKind::Claude, "0.2.9"));
        assert!(old(ProviderKind::Claude, "2.1.40 (Claude Code)"));
        assert!(!old(ProviderKind::Claude, "2.1.41 (Claude Code)"));
        assert!(minimum(&ProviderKind::OpenCode).is_none());
    }

    #[cfg(not(windows))]
    #[test]
    fn update_command_matches_the_installer() {
        use ProviderKind::*;
        let command = |kind, path: &str| update_command(&kind, Path::new(path));
        assert_eq!(command(Antigravity, "/Users/no one/.gemini/bin/agy"), "'/Users/no one/.gemini/bin/agy' update");
        assert_eq!(command(Antigravity, "/opt/homebrew/bin/agy"), "brew update && brew upgrade --cask antigravity-cli");
        assert_eq!(command(Codex, "/opt/homebrew/Caskroom/codex/0.9.0/codex"), "brew update && brew upgrade --cask codex");
        assert_eq!(command(Codex, "/opt/homebrew/lib/node_modules/@openai/codex/dist/cli.js"),
            "npm install -g --prefix /opt/homebrew @openai/codex@latest");
        assert_eq!(command(Codex, "/Users/x/.bun/install/global/node_modules/@openai/codex/bin/codex.js"),
            "bun install -g @openai/codex@latest");
        assert_eq!(command(Codex, "/Users/x/bin/codex"), "npm install -g @openai/codex@latest");
        assert_eq!(command(Claude, "/usr/local/lib/node_modules/@anthropic-ai/claude-code/cli.mjs"),
            "npm install -g --prefix /usr/local @anthropic-ai/claude-code@latest");
        assert_eq!(command(Claude, "/Users/x/.bun/install/global/node_modules/@anthropic-ai/claude-code/cli.js"),
            "bun install -g @anthropic-ai/claude-code@latest");
        assert_eq!(command(Claude, "/opt/homebrew/bin/claude"), "brew update && brew upgrade --cask claude-code");
        assert_eq!(command(Claude, "/opt/homebrew/Caskroom/claude-code@latest/2.1.40/claude"),
            "brew update && brew upgrade --cask claude-code@latest");
        assert_eq!(command(Claude, "/Users/x/.local/bin/claude"), "/Users/x/.local/bin/claude update");
    }

    #[cfg(windows)]
    #[test]
    fn update_command_matches_the_windows_installer() {
        use ProviderKind::*;
        let command = |kind, path: &str| update_command(&kind, Path::new(path));
        assert_eq!(command(Claude, r"C:\Users\x\AppData\Local\Microsoft\WinGet\Links\claude.exe"),
            "winget upgrade --exact --id Anthropic.ClaudeCode");
        assert_eq!(command(Claude, r"C:\Users\x\AppData\Roaming\npm\claude.cmd"),
            "npm install -g @anthropic-ai/claude-code@latest");
        assert_eq!(command(Claude, r"C:\Users\x\.local\bin\claude.exe"), "claude update");
        assert_eq!(command(Codex, r"C:\Users\x\AppData\Roaming\npm\codex.cmd"), "npm install -g @openai/codex@latest");
        assert_eq!(command(Antigravity, r"C:\Users\x\AppData\Local\agy\bin\agy.exe"), "agy update");
    }

    #[cfg(not(windows))]
    #[tokio::test]
    async fn finds_old_npm_clis_through_their_symlinks() {
        use std::os::unix::fs::PermissionsExt;
        for (kind, name, package, old, required, new) in [
            (ProviderKind::Codex, "codex", "@openai/codex", "0.1.2504161551", "0.100.0", "codex-cli 0.180.0"),
            (ProviderKind::Claude, "claude", "@anthropic-ai/claude-code", "0.2.9", "2.1.41", "2.1.322 '(Claude Code)'"),
        ] {
            let made = std::env::temp_dir().join(format!("glide-{name}-{}", uuid::Uuid::new_v4()));
            std::fs::create_dir_all(&made).unwrap();
            let root = made.canonicalize().unwrap();
            let files = root.join("lib/node_modules").join(package);
            std::fs::create_dir_all(&files).unwrap();
            std::fs::create_dir(root.join("bin")).unwrap();
            let cli = files.join("cli.js");
            let release = |version: &str| {
                // Anything but `--version` fails, like a prompt sent to a CLI without subcommands.
                std::fs::write(&cli, format!("#!/bin/sh\n[ \"$*\" = --version ] || exit 9\necho {version}\n")).unwrap();
                std::fs::set_permissions(&cli, std::fs::Permissions::from_mode(0o755)).unwrap();
            };
            let link = root.join("bin").join(name);
            std::os::unix::fs::symlink(&cli, &link).unwrap();

            release(old);
            let CliVersion::Outdated(found) = check_version(&kind, &link).await else { panic!("{name} not outdated") };
            assert_eq!((found.installed.as_str(), found.required.as_str()), (old, required));
            assert_eq!(found.update_command, format!("npm install -g --prefix {} {package}@latest", root.display()));

            release(new);
            assert_eq!(check_version(&kind, &link).await, CliVersion::Supported);
            release("unknown");
            assert_eq!(check_version(&kind, &link).await, CliVersion::Unknown);
            release(&format!("{new}; exit 1"));
            assert_eq!(check_version(&kind, &link).await, CliVersion::Unknown);
            std::fs::remove_dir_all(root).unwrap();
        }
    }
}
