//! A locked file next to the settings marks the running copy. Finder and the Dock already reopen a
//! running app, so this covers a second copy of the app and launches from Terminal.
use parking_lot::Mutex;
use std::{
    fs::{File, TryLockError},
    path::{Path, PathBuf},
};

/// Held by the running copy. The system drops the lock with the process, so a crash never blocks
/// the next launch.
pub struct Instance {
    lock: Mutex<Option<File>>,
    request: PathBuf,
}

fn beside(config: &Path, suffix: &str) -> PathBuf {
    let mut path = config.as_os_str().to_owned();
    path.push(suffix);
    path.into()
}

/// Returns `None` after asking the copy that already runs to show its window.
pub fn claim(config: &Path) -> Option<Instance> {
    let request = beside(config, ".open");
    let file = config
        .parent()
        .map_or(Ok(()), std::fs::create_dir_all)
        .and_then(|_| File::create(beside(config, ".lock")));
    let lock = match file.map(|file| (file.try_lock(), file)) {
        Ok((Ok(()), file)) => {
            let _ = std::fs::remove_file(&request);
            Some(file)
        }
        Ok((Err(TryLockError::WouldBlock), _)) => {
            if let Err(e) = File::create(&request) {
                tracing::warn!("Could not reach the running copy: {e}");
            }
            return None;
        }
        // Starting twice is better than not starting.
        Ok((Err(TryLockError::Error(e)), _)) | Err(e) => {
            tracing::warn!("Could not check for a running copy: {e}");
            None
        }
    };
    Some(Instance { lock: Mutex::new(lock), request })
}

impl Instance {
    /// Whether another launch asked for the window since the last call.
    pub fn open_requested(&self) -> bool {
        self.lock.lock().is_some() && std::fs::remove_file(&self.request).is_ok()
    }

    /// Lets the next launch start normally. Call before restarting for an update.
    pub fn release(&self) {
        self.lock.lock().take();
    }
}
