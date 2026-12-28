//! Only install the provider chosen by the user. Leave sign-in to the vendor CLI.
#[cfg(target_os = "macos")]
use std::{collections::HashMap, path::Path};
use anyhow::{Context, Result, ensure};
use glide_core::ProviderKind;
use glide_cursor::AppCatalog;
use glide_providers::{
    discovery::{account_env, command_for_provider, login_command_for_provider, signed_in},
    resolve_executable,
};

#[cfg(windows)]
pub const INSTALL_NOTE: &str = "Windows Package Manager will install the CLI and dependencies.";
#[cfg(target_os = "macos")]
pub const INSTALL_NOTE: &str = "Homebrew will install the CLI.";

#[cfg(target_os = "macos")]
pub fn package(kind: &ProviderKind) -> Option<&'static str> {
    use ProviderKind::*;
    Some(match kind {
        Codex => "--cask codex",
        Antigravity => "--cask antigravity-cli",
        Claude => "--cask claude-code",
        OpenCode => "--formula opencode",
        _ => return None,
    })
}

#[cfg(windows)]
pub fn package(kind: &ProviderKind) -> Option<&'static str> {
    glide_providers::discovery::winget_package(command_for_provider(kind))
}

fn guide(kind: &ProviderKind) -> Option<&'static str> {
    use ProviderKind::*;
    Some(match kind {
        Cursor => "https://cursor.com/docs/cli/installation",
        Kiro => "https://kiro.dev/docs/cli/",
        Grok => "https://docs.x.ai/",
        Pi => "https://pi.dev/",
        _ => return None,
    })
}

#[cfg(windows)]
/// `winget install` reports an up-to-date package as an error.
fn already_installed(code: Option<i32>) -> bool {
    const UPDATE_NOT_APPLICABLE: i32 = 0x8A15_002B_u32 as i32;
    const PACKAGE_ALREADY_INSTALLED: i32 = 0x8A15_0061_u32 as i32;
    matches!(code, Some(UPDATE_NOT_APPLICABLE | PACKAGE_ALREADY_INSTALLED))
}

#[cfg(target_os = "macos")]
const BREW_INSTALL_TIMEOUT: std::time::Duration = std::time::Duration::from_secs(5 * 60);

#[cfg(target_os = "macos")]
fn brew_install_command(brew: &Path, package: &str) -> tokio::process::Command {
    let mut cmd = tokio::process::Command::new(brew);
    cmd.arg("install")
        .args(package.split(' '))
        .env("NONINTERACTIVE", "1")
        .env("HOMEBREW_NO_AUTO_UPDATE", "1")
        .env("HOMEBREW_NO_INSTALL_CLEANUP", "1")
        .env("HOMEBREW_NO_ENV_HINTS", "1")
        .stdin(std::process::Stdio::null())
        .kill_on_drop(true);
    cmd
}

#[cfg(target_os = "macos")]
async fn install_package(package: &str) -> Result<()> {
    let Some(brew) = resolve_executable("brew") else {
        AppCatalog::open_url("https://brew.sh")?;
        anyhow::bail!("Install Homebrew, then retry.");
    };
    let mut child = brew_install_command(&brew, package)
        .spawn()
        .context("Homebrew could not start")?;
    let status = tokio::time::timeout(BREW_INSTALL_TIMEOUT, child.wait())
        .await
        .map_err(|_| {
            anyhow::anyhow!(
                "Homebrew install timed out. Run `brew install {package}` in Terminal."
            )
        })??;
    ensure!(status.success(), "Homebrew could not install it. Run `brew install {package}` in Terminal.");
    Ok(())
}

#[cfg(target_os = "macos")]
pub async fn speech_runtime() -> Result<()> {
    Ok(())
}

#[cfg(windows)]
async fn install_package(id: &str) -> Result<()> {
    let Some(path) = resolve_executable("winget") else {
        AppCatalog::open_url("https://apps.microsoft.com/detail/9nblggh4nns1")?;
        anyhow::bail!("Get App Installer from Microsoft, then retry.");
    };
    let status = tokio::process::Command::new(path)
        .args([
            "install",
            "--exact",
            "--id",
            id,
            "--source",
            "winget",
            "--silent",
            "--disable-interactivity",
            "--accept-source-agreements",
            "--accept-package-agreements",
        ])
        .creation_flags(0x08000000)
        .status()
        .await
        .context("Windows Package Manager could not start")?;
    ensure!(
        status.success() || already_installed(status.code()),
        "WinGet could not install {id} ({status}). Check App Installer and retry."
    );
    Ok(())
}

#[cfg(windows)]
pub async fn speech_runtime() -> Result<()> {
    let system = std::path::PathBuf::from(
        std::env::var_os("SystemRoot").context("Missing Windows directory")?,
    )
    .join("System32");
    let missing = || [
        "vcruntime140.dll",
        "vcruntime140_1.dll",
        "msvcp140.dll",
        "msvcp140_1.dll",
    ]
    .iter()
    .any(|name| !system.join(name).is_file());
    if missing() {
        install_package("Microsoft.VCRedist.2015+.x64").await?;
        ensure!(!missing(), "Visual C++ Runtime files are missing. Repair it in Windows Settings, then retry.");
    }
    Ok(())
}

pub async fn setup(kind: &ProviderKind, installed: bool, id: Option<glide_core::Uuid>, logout: bool) -> Result<String> {
    ensure!(installed || !logout, "Provider not installed.");
    let command = command_for_provider(kind);
    if !installed {
        if let Some(id) = package(kind) {
            install_package(id).await?;
            ensure!(
                resolve_executable(command).is_some(),
                "Installed. Restart GLIDE to find it."
            );
            return Ok(format!(
                "{} installed. Choose Sign in to connect your account.",
                kind.short_name()
            ));
        }
        AppCatalog::open_url(guide(kind).context("Use an API key in Controls")?)?;
        return Ok("Follow the provider instructions, then refresh models.".into());
    }
    let path = resolve_executable(command)
        .context("Provider missing. Refresh models and install it again.")?;
    if !logout && signed_in(kind, &path, id).await == Some(true) {
        return Ok(format!("{} is signed in.", kind.short_name()));
    }
    let args = auth_args(kind, logout)?;
    // The vendor owns the interactive OAuth browser/device flow. Never put
    // tokens in the UI, command line, trace, or the parent process environment.
    let mut window = tokio::spawn(account_window(path.clone(), args, account_env(kind, id)?));
    // OAuth may have completed while the CLI is still waiting for its terminal to close.
    let finished = loop {
        tokio::select! {
            finished = &mut window => break finished??,
            _ = tokio::time::sleep(std::time::Duration::from_secs(2)), if *kind == ProviderKind::Antigravity => {
                if signed_in(kind, &path, id).await == Some(!logout) {
                    return Ok(if logout {"Signed out."} else {"Signed in."}.into());
                }
            }
        }
    };
    let confirmed = signed_in(kind, &path, id).await;
    ensure!(confirmed.map_or(finished, |yes| yes != logout),
        "Account change unfinished. Try again or refresh models.");
    let label = match (logout, confirmed) {
        (_, None) => "account window closed. Check your provider to confirm.",
        (true, _) => "signed out.",
        _ => "signed in.",
    };
    Ok(format!("{} {label}", kind.short_name()))
}

/// Runs the vendor's command in its own console and reports whether it succeeded.
#[cfg(windows)]
async fn account_window(
    path: std::path::PathBuf, args: Vec<&'static str>, env: std::collections::HashMap<String, String>,
) -> Result<bool> {
    let mut cmd = glide_providers::discovery::spawn_cli_command(&path, &args);
    cmd.current_dir(std::env::temp_dir()).env_clear().envs(env)
        .creation_flags(0x00000010); // CREATE_NEW_CONSOLE
    let mut child = cmd.spawn().context("Could not open the provider window")?;
    Ok(child.wait().await?.success())
}

/// Runs the vendor's command in Terminal and reports whether it succeeded.
#[cfg(target_os = "macos")]
async fn account_window(
    path: std::path::PathBuf, args: Vec<&'static str>, env: HashMap<String, String>,
) -> Result<bool> {
    use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
    let dir = std::env::temp_dir().join(format!("glide-account-{}", glide_core::Uuid::new_v4()));
    std::fs::DirBuilder::new().mode(0o700).create(&dir)?;
    let (script, status) = (dir.join("GLIDE account.command"), dir.join("status"));
    std::fs::write(&script, account_script(&path, &args, &env, &status))?;
    std::fs::set_permissions(&script, std::fs::Permissions::from_mode(0o700))?;
    let opened = tokio::process::Command::new("/usr/bin/open").args(["-a", "Terminal"]).arg(&script).status().await?;
    ensure!(opened.success(), "Could not open Terminal");
    let started = std::time::Instant::now();
    let code = loop {
        tokio::time::sleep(std::time::Duration::from_millis(500)).await;
        let code = std::fs::read_to_string(&status).unwrap_or_default();
        if code.ends_with('\n') || started.elapsed().as_secs() > 15 * 60 { break code; }
    };
    let _ = std::fs::remove_dir_all(dir);
    Ok(code.trim() == "0")
}

/// Starts from an empty environment like the other provider calls. Only values this app changed
/// are written out, so inherited secrets never reach the file.
#[cfg(target_os = "macos")]
fn account_script(path: &Path, args: &[&str], env: &HashMap<String, String>, status: &Path) -> String {
    let quote = |s: &str| format!("'{}'", s.replace('\'', r"'\''"));
    let mut changed: Vec<_> = env.iter()
        .filter(|(k, v)| std::env::var(k).ok().as_ref() != Some(v) || *k == "PATH")
        .map(|(k, v)| quote(&format!("{k}={v}")))
        .collect();
    changed.sort();
    let command: Vec<_> = std::iter::once(path.to_string_lossy().into_owned())
        .chain(args.iter().map(|a| a.to_string())).map(|a| quote(&a)).collect();
    format!(
        "#!/bin/sh\nSTATUS={}\ntrap 'echo $? > \"$STATUS\"' EXIT\ntrap 'exit 1' HUP INT TERM\ncd \"$HOME\"\n\
         env -i HOME=\"$HOME\" USER=\"$USER\" LOGNAME=\"$LOGNAME\" SHELL=\"$SHELL\" TERM=\"$TERM\" \
         TMPDIR=\"$TMPDIR\" LANG=\"${{LANG:-en_US.UTF-8}}\" {} {}\n",
        quote(&status.to_string_lossy()), changed.join(" "), command.join(" "),
    )
}

#[cfg(target_os = "macos")]
#[test]
fn brew_install_disables_auto_update() {
    let cmd = brew_install_command(Path::new("/opt/homebrew/bin/brew"), "--cask antigravity-cli");
    let std_cmd = cmd.as_std();
    let args: Vec<_> = std_cmd.get_args().map(|a| a.to_string_lossy()).collect();
    assert_eq!(args, ["install", "--cask", "antigravity-cli"]);
    let envs: HashMap<_, _> = std_cmd
        .get_envs()
        .filter_map(|(k, v)| Some((k.to_string_lossy(), v?.to_string_lossy())))
        .collect();
    assert_eq!(envs.get("NONINTERACTIVE").map(AsRef::as_ref), Some("1"));
    assert_eq!(envs.get("HOMEBREW_NO_AUTO_UPDATE").map(AsRef::as_ref), Some("1"));
    assert_eq!(envs.get("HOMEBREW_NO_INSTALL_CLEANUP").map(AsRef::as_ref), Some("1"));
    assert_eq!(envs.get("HOMEBREW_NO_ENV_HINTS").map(AsRef::as_ref), Some("1"));
}

#[cfg(target_os = "macos")]
#[test]
fn account_script_passes_arguments_and_reports_the_exit_code() {
    let dir = std::env::temp_dir().join(format!("glide account's {}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let (script, status) = (dir.join("run"), dir.join("status"));
    let env = HashMap::from([("CODEX_HOME".to_string(), "/tmp/it's here".to_string())]);
    for (test, code) in [("test \"$CODEX_HOME\" = \"/tmp/it's here\" && test -z \"$GLIDE_LEAK\"", "0\n"), ("exit 3", "3\n")] {
        std::fs::write(&script, account_script(Path::new("/bin/sh"), &["-c", test], &env, &status)).unwrap();
        std::process::Command::new("/bin/sh").arg(&script).env("GLIDE_LEAK", "1").status().unwrap();
        assert_eq!(std::fs::read_to_string(&status).unwrap(), code);
    }
    std::fs::remove_dir_all(dir).unwrap();
}

fn auth_args(kind: &ProviderKind, logout: bool) -> Result<Vec<&'static str>> {
    ensure!(!kind.is_byok(), "Use API settings for this provider.");
    // Pi uses interactive /login and /logout commands inside its terminal.
    if *kind == ProviderKind::Pi { return Ok(vec![]); }
    let mut args: Vec<_> = login_command_for_provider(kind).split_whitespace().skip(1).collect();
    ensure!(args.last() == Some(&"login"), "Unsupported authentication command.");
    if logout { *args.last_mut().unwrap() = "logout"; }
    Ok(args)
}

#[test]
fn auth_commands_use_the_vendor_entrypoint() {
    use ProviderKind::*;
    for kind in [Antigravity, Codex, Cursor, Grok, Kiro] {
        assert_eq!(auth_args(&kind, true).unwrap(), ["logout"]);
        assert_eq!(auth_args(&kind, false).unwrap(), ["login"]);
    }
    for kind in [Claude, OpenCode] {
        assert_eq!(auth_args(&kind, true).unwrap(), ["auth", "logout"]);
        assert_eq!(auth_args(&kind, false).unwrap(), ["auth", "login"]);
    }
    assert!(auth_args(&OpenAiByok, true).is_err());
}

#[cfg(windows)]
#[test]
fn up_to_date_packages_are_not_install_failures() {
    assert!(already_installed(Some(0x8A15_002B_u32 as i32)));
    assert!(already_installed(Some(0x8A15_0061_u32 as i32)));
    assert!(!already_installed(Some(1)));
    assert!(!already_installed(None));
}

#[test]
fn every_subscription_has_an_install_path() {
    for kind in ProviderKind::all_byos() {
        assert!(package(kind).is_some() || guide(kind).is_some());
        assert_eq!(
            login_command_for_provider(kind).split_whitespace().next(),
            Some(command_for_provider(kind))
        );
    }
    #[cfg(windows)]
    assert_eq!(package(&ProviderKind::Codex), Some("OpenAI.Codex"));
}
