//! Authentication lifecycle test. Never launch the real CLI or sign out a real account.
#![cfg(windows)]
#[allow(dead_code)]
#[path = "../src/dependencies.rs"]
mod dependencies;

use glide_core::{AppConfig, ProviderKind, Uuid};
use glide_providers::{discovery::signed_in, resolve_executable};
use std::{env, fs, process::Command};

#[test]
fn login_and_logout_are_scoped_to_one_account() {
    if env::var_os("GLIDE_AUTH_TEST").is_some() {
        return tokio::runtime::Runtime::new()
            .unwrap()
            .block_on(isolated_login_worker());
    }
    // Use a new process so no other tests inherit the fixture PATH or APPDATA.
    let root = env::temp_dir().join(format!("glide-auth-test-{}", Uuid::new_v4()));
    fs::create_dir(&root).unwrap();
    let shim = root.join("codex.cmd");
    fs::write(
        &shim,
        r#"@echo off
if not defined CODEX_HOME exit /b 2
if "%2"=="status" (
    if exist "%CODEX_HOME%\test-login" exit /b 0
    exit /b 1
)
if "%1"=="login" (
    echo mock>"%CODEX_HOME%\test-login"
    exit /b 0
)
if "%1"=="logout" (
    ren "%CODEX_HOME%\test-login" test-logged-out
    exit /b 0
)
exit /b 2
"#,
    )
    .unwrap();
    let status = Command::new(env::current_exe().unwrap())
        .args(["--exact", "login_and_logout_are_scoped_to_one_account"])
        .env("APPDATA", &root)
        .env("PATH", &root)
        .env("GLIDE_AUTH_TEST", &root)
        .status()
        .unwrap();
    fs::remove_dir_all(&root).unwrap();
    assert!(status.success());
}

async fn isolated_login_worker() {
    let Some(root) = env::var_os("GLIDE_AUTH_TEST") else {
        return;
    };
    let root = std::path::PathBuf::from(root);
    assert!(
        root.file_name()
            .unwrap()
            .to_string_lossy()
            .starts_with("glide-auth-test-")
    );
    let shim = root.join("codex.cmd");
    assert_eq!(resolve_executable("codex").as_deref(), Some(shim.as_path()));
    assert!(AppConfig::config_path().starts_with(&root));
    let kind = ProviderKind::Codex;
    let a = Some(Uuid::new_v4());
    let b = Some(Uuid::new_v4());
    for id in [a, b] {
        assert_eq!(signed_in(&kind, &shim, id).await, Some(false));
        dependencies::setup(&kind, true, id, false).await.unwrap();
        assert_eq!(signed_in(&kind, &shim, id).await, Some(true));
    }
    dependencies::setup(&kind, true, a, true).await.unwrap();
    assert_eq!(signed_in(&kind, &shim, a).await, Some(false));
    assert_eq!(signed_in(&kind, &shim, b).await, Some(true));
}

#[tokio::test]
async fn antigravity_identity_updates_without_restarting() {
    use glide_providers::discovery::login_info;
    let path = env::temp_dir().join(format!("glide-login-{}.cmd", Uuid::new_v4()));
    let kind = ProviderKind::Antigravity;
    for email in [Some("first@example.test"), None, Some("second@example.test")] {
        let response = match email {
            Some(mail) => format!("@echo Signed in as {mail} (Google OAuth).\r\n@exit /b 0\r\n"),
            None => "@echo Signed out\r\n@exit /b 1\r\n".to_owned(),
        };
        fs::write(&path, response).unwrap();
        assert_eq!(
            login_info(&kind, &path, None).await,
            Some((email.is_some(), email.map(str::to_owned)))
        );
    }
    fs::remove_file(path).unwrap();
}
