//! Linux-only Jev credentials. Keep secrets out of the application's JSON and logs.

use anyhow::{Result, anyhow};
use parking_lot::Mutex;
use reqwest::header::HeaderValue;
use std::{
    fs::{self, File, Metadata, OpenOptions},
    io::{self, Read, Write},
    os::unix::{
        fs::{DirBuilderExt, MetadataExt, OpenOptionsExt, PermissionsExt},
        io::AsRawFd,
    },
    path::{Path, PathBuf},
    sync::LazyLock,
};

const MAX_KEY_BYTES: usize = 4096;

static KEYS: LazyLock<Mutex<Keys>> = LazyLock::new(|| {
    let path = glide_core::AppConfig::config_path().with_file_name("jev.key");
    Mutex::new(Keys::load(
        path,
        std::env::var("TYPESAFE_API_KEY").ok().as_deref(),
    ))
});

pub(super) fn auth() -> Option<HeaderValue> {
    KEYS.lock().active().cloned()
}

pub fn is_configured() -> bool {
    KEYS.lock().active().is_some()
}

pub fn has_saved_key() -> bool {
    KEYS.lock().saved.is_some()
}

pub fn save_key(key: &str) -> Result<()> {
    KEYS.lock().save(key)
}

pub fn remove_key() -> Result<()> {
    KEYS.lock().remove()
}

fn bearer(key: &str) -> Option<HeaderValue> {
    if key.is_empty()
        || key.len() > MAX_KEY_BYTES
        || !key.as_bytes().iter().all(u8::is_ascii_graphic)
    {
        return None;
    }
    let mut value = HeaderValue::from_str(&format!("Bearer {key}")).ok()?;
    value.set_sensitive(true);
    Some(value)
}

struct Keys {
    path: PathBuf,
    saved: Option<HeaderValue>,
    environment: Option<HeaderValue>,
}

impl Keys {
    fn load(path: PathBuf, environment: Option<&str>) -> Self {
        let saved = read_saved(&path).ok().flatten();
        Self {
            path,
            saved,
            environment: environment.and_then(|key| bearer(key.trim())),
        }
    }

    fn active(&self) -> Option<&HeaderValue> {
        self.saved.as_ref().or(self.environment.as_ref())
    }

    fn save(&mut self, key: &str) -> Result<()> {
        let key = key.trim();
        let value = bearer(key).ok_or_else(|| anyhow!("Enter a single valid Jev API key."))?;
        replace(&self.path, key)
            .map_err(|_| anyhow!("Could not save the private Jev key file."))?;
        self.saved = Some(value);
        Ok(())
    }

    fn remove(&mut self) -> Result<()> {
        match remove_saved(&self.path) {
            Ok(()) => {}
            Err(err) if err.kind() == io::ErrorKind::NotFound => {}
            Err(_) => return Err(anyhow!("Could not remove the private Jev key file.")),
        }
        self.saved = None;
        Ok(())
    }
}

// Pin the inspected inode before opening it for I/O. Linux O_PATH lets us
// inspect even a raced-in FIFO or device without blocking or activating it.
fn pin(path: &Path) -> io::Result<(File, Metadata)> {
    #[cfg(any(target_arch = "sparc", target_arch = "sparc64"))]
    const O_PATH: i32 = 0x1000000;
    #[cfg(not(any(target_arch = "sparc", target_arch = "sparc64")))]
    const O_PATH: i32 = 0o10000000;
    let before = fs::symlink_metadata(path)?;
    if before.is_symlink() || before.uid() != fs::metadata("/proc/self")?.uid() {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    let handle = OpenOptions::new()
        .read(true)
        .custom_flags(O_PATH)
        .open(path)?;
    let meta = handle.metadata()?;
    if (before.dev(), before.ino()) != (meta.dev(), meta.ino()) {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    Ok((handle, meta))
}

fn pinned_path(handle: &File) -> PathBuf {
    PathBuf::from(format!("/proc/self/fd/{}", handle.as_raw_fd()))
}

// Hold the directory descriptor until the operation finishes, including rename.
fn location(path: &Path) -> io::Result<(File, PathBuf)> {
    let (dir, meta) = pin(path.parent().ok_or(io::ErrorKind::InvalidInput)?)?;
    if !meta.is_dir() || meta.mode() & 0o022 != 0 {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    let file = pinned_path(&dir).join(path.file_name().ok_or(io::ErrorKind::InvalidInput)?);
    Ok((dir, file))
}

fn regular(path: &Path) -> io::Result<(File, Metadata)> {
    let (handle, meta) = pin(path)?;
    if !meta.is_file() || meta.nlink() != 1 {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    Ok((handle, meta))
}

fn read_saved(path: &Path) -> io::Result<Option<HeaderValue>> {
    let (_dir, path) = location(path)?;
    let (handle, meta) = regular(&path)?;
    if meta.mode() & 0o077 != 0 || meta.len() > MAX_KEY_BYTES as u64 {
        return Ok(None);
    }
    let mut key = String::new();
    File::open(pinned_path(&handle))?
        .take(MAX_KEY_BYTES as u64 + 1)
        .read_to_string(&mut key)?;
    Ok(bearer(&key))
}

fn replace(path: &Path, key: &str) -> io::Result<()> {
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(path.parent().ok_or(io::ErrorKind::InvalidInput)?)?;
    let (_dir, path) = location(path)?;
    if let Err(err) = regular(&path)
        && err.kind() != io::ErrorKind::NotFound
    {
        return Err(err);
    }
    let tmp = path.with_file_name(format!(".jev-{}.tmp", uuid::Uuid::new_v4()));
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&tmp)?;
    let result = (|| {
        file.set_permissions(fs::Permissions::from_mode(0o600))?;
        file.write_all(key.as_bytes())?;
        file.sync_all()?;
        fs::rename(&tmp, &path)
    })();
    if result.is_err() {
        let _ = fs::remove_file(tmp);
    }
    result
}

fn remove_saved(path: &Path) -> io::Result<()> {
    let (_dir, path) = location(path)?;
    regular(&path)?;
    fs::remove_file(path)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;

    // Inject both the location and the environment. Never initialize KEYS here.
    fn fixture(test: impl FnOnce(&Path)) {
        let dir = std::env::temp_dir().join(format!("glide-jev-{}", uuid::Uuid::new_v4()));
        fs::DirBuilder::new().mode(0o700).create(&dir).unwrap();
        test(&dir.join("app/jev.key"));
        fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn saved_key_overrides_environment_until_removed() {
        fixture(|path| {
            let mut keys = Keys::load(path.into(), Some("env-token"));
            assert!(keys.saved.is_none());
            assert!(keys.active().unwrap().is_sensitive());
            keys.save(" first-token\n").unwrap();
            assert!(keys.active().unwrap() == "Bearer first-token");
            let before = fs::metadata(path).unwrap();
            assert_eq!(before.mode() & 0o777, 0o600);
            keys.save("second-token").unwrap();
            let after = fs::metadata(path).unwrap();
            assert_eq!(after.mode() & 0o777, 0o600);
            assert_ne!(before.ino(), after.ino());
            assert!(keys.active().unwrap() == "Bearer second-token");
            assert_eq!(fs::read_dir(path.parent().unwrap()).unwrap().count(), 1);
            let reloaded = Keys::load(path.into(), None);
            assert!(reloaded.active().unwrap() == "Bearer second-token");
            assert!(reloaded.active().unwrap().is_sensitive());
            assert!(!format!("{:?}", reloaded.active()).contains("second-token"));
            keys.remove().unwrap();
            assert!(!path.exists());
            assert!(keys.active().unwrap() == "Bearer env-token");
            keys.remove().unwrap();
            assert!(Keys::load(path.into(), None).active().is_none());
        });
    }

    #[test]
    fn malformed_input_preserves_the_saved_key_and_never_appears_in_errors() {
        fixture(|path| {
            let mut keys = Keys::load(path.into(), Some("bad environment"));
            assert!(keys.active().is_none());
            keys.save("valid").unwrap();
            for input in [
                "",
                "  ",
                "secret value",
                "secret\r\nX: injected",
                "secret\0",
                "é",
                &"a".repeat(MAX_KEY_BYTES + 1),
            ] {
                let error = keys.save(input).unwrap_err();
                assert!(!format!("{error:?}").contains("secret"));
                assert!(keys.active().unwrap() == "Bearer valid");
            }
            assert!(Keys::load(path.into(), None).active().unwrap() == "Bearer valid");
            fs::set_permissions(path, fs::Permissions::from_mode(0o644)).unwrap();
            assert!(Keys::load(path.into(), None).saved.is_none());
            keys.save("repaired").unwrap();
            assert_eq!(fs::metadata(path).unwrap().mode() & 0o777, 0o600);
            fs::write(path, "invalid key").unwrap();
            assert!(Keys::load(path.into(), None).saved.is_none());
            assert!(keys.active().unwrap() == "Bearer repaired");
        });
    }

    #[test]
    fn refuses_unsafe_files_and_directories_without_touching_the_target() {
        fixture(|path| {
            let dir = path.parent().unwrap();
            fs::DirBuilder::new().mode(0o700).create(dir).unwrap();
            let other = dir.join("other");
            fs::write(&other, "unchanged").unwrap();
            fs::set_permissions(&other, fs::Permissions::from_mode(0o600)).unwrap();
            let unsafe_path = |path: &Path| {
                let mut keys = Keys::load(path.into(), None);
                assert!(keys.active().is_none());
                assert!(keys.save("new").is_err());
                assert!(keys.remove().is_err());
                assert!(keys.active().is_none());
            };
            symlink(&other, path).unwrap();
            unsafe_path(path);
            fs::remove_file(path).unwrap();
            fs::hard_link(&other, path).unwrap();
            unsafe_path(path);
            fs::remove_file(path).unwrap();
            fs::create_dir(path).unwrap();
            unsafe_path(path);
            let alias = dir.with_file_name("link");
            symlink(dir, &alias).unwrap();
            unsafe_path(&alias.join("other"));
            assert!(fs::read_to_string(other).unwrap() == "unchanged");
        });
    }

    #[test]
    fn failed_replacement_or_removal_preserves_cached_auth() {
        fixture(|path| {
            let mut keys = Keys::load(path.into(), Some("env-token"));
            keys.save("original").unwrap();
            fs::set_permissions(path.parent().unwrap(), fs::Permissions::from_mode(0o777)).unwrap();
            assert!(keys.save("replacement").is_err());
            assert!(keys.remove().is_err());
            assert!(keys.active().unwrap() == "Bearer original");
            assert!(fs::read_to_string(path).unwrap() == "original");
        });
    }
}
