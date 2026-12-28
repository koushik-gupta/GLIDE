//! One running app per profile. Launching it again shows the copy that is already running.
#[cfg(windows)]
#[path = "instance/windows.rs"]
mod platform;
#[cfg(target_os = "macos")]
#[path = "instance/macos.rs"]
mod platform;

pub use platform::{Instance, claim};

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn relaunch_asks_the_running_copy_to_open_exactly_once() {
        let config = std::env::temp_dir().join(format!("glide-instance-{}", std::process::id()));
        let running = claim(&config).expect("the first launch runs");
        assert!(!running.open_requested());

        assert!(claim(&config).is_none());
        assert!(running.open_requested());
        assert!(!running.open_requested(), "one launch opens the window once");

        // Windows paths ignore case, so this is still the same profile.
        #[cfg(windows)]
        {
            let upper = config.to_string_lossy().to_uppercase();
            assert!(claim(std::path::Path::new(&upper)).is_none());
            assert!(running.open_requested());
        }
    }

    #[test]
    fn other_profiles_and_update_restarts_are_not_blocked() {
        let config = std::env::temp_dir().join(format!("glide-restart-{}", std::process::id()));
        let running = claim(&config).unwrap();
        let other = claim(&config.with_extension("other")).expect("separate profiles are independent");
        assert!(!running.open_requested());
        drop(other);

        // An update starts the new copy while the old process is still exiting.
        running.release();
        assert!(!running.open_requested());
        assert!(claim(&config).is_some());
    }
}
