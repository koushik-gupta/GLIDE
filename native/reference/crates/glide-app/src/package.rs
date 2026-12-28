//! Where the app is installed and how a downloaded update replaces it.

#[cfg(windows)]
#[path = "package/windows.rs"]
mod platform;
#[cfg(target_os = "macos")]
#[path = "package/macos.rs"]
mod platform;

pub use platform::*;
