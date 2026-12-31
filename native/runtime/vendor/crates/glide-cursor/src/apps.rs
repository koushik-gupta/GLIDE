use anyhow::{anyhow, Context, Result};
use parking_lot::RwLock;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::Arc;

#[cfg(windows)]
#[path = "apps/windows.rs"]
mod platform;
#[cfg(target_os = "macos")]
#[path = "apps/macos.rs"]
mod platform;
#[cfg(target_os = "linux")]
#[path = "apps/linux.rs"]
mod platform;

use platform::shell_execute;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct InstalledApp {
    pub name: String,
    pub launch_target: String,
    pub source: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FileEntry {
    pub name: String,
    pub path: String,
    pub is_dir: bool,
    pub size_bytes: u64,
    #[serde(default)]
    pub modified_secs: u64,
}

/// Fast in-memory catalog of installed apps.
#[derive(Clone, Default)]
pub struct AppCatalog {
    apps: Arc<RwLock<Vec<InstalledApp>>>,
}

impl AppCatalog {
    #[cfg(windows)]
    pub fn store_index() -> Self {
        let catalog = Self::default();
        platform::index_start_apps_uwp(&catalog);
        catalog
    }
    pub fn new_indexed() -> Self {
        let catalog = Self::default();
        catalog.refresh_fast();
        #[cfg(windows)]
        platform::index_store_apps(&catalog);
        catalog
    }

    pub fn refresh_fast(&self) {
        let mut map: HashMap<String, InstalledApp> = HashMap::new();

        // 1. Built-in instant Windows apps & aliases
        for &(name, target) in platform::BUILTINS {
            map.insert(
                name.to_ascii_lowercase(),
                InstalledApp {
                    name: name.to_string(),
                    launch_target: target.to_string(),
                    source: "builtin".to_string(),
                },
            );
        }

        // 2. Installed apps
        platform::scan_installed(&mut map);

        let mut list: Vec<InstalledApp> = map.into_values().collect();
        list.sort_by(|a, b| a.name.to_ascii_lowercase().cmp(&b.name.to_ascii_lowercase()));
        *self.apps.write() = list;
    }

    pub fn search(&self, query: Option<&str>, limit: usize) -> Vec<InstalledApp> {
        let guard = self.apps.read();
        let Some(q) = query.map(|s| s.trim().to_ascii_lowercase()).filter(|s| !s.is_empty()) else {
            return guard.iter().take(limit).cloned().collect();
        };
        let mut scored: Vec<(i32, &InstalledApp)> = guard
            .iter()
            .filter_map(|app| {
                let name_l = app.name.to_ascii_lowercase();
                let target_l = app.launch_target.to_ascii_lowercase();
                let score = if name_l == q {
                    100
                } else if name_l.starts_with(&q) {
                    80
                } else if name_l.contains(&q) {
                    60
                } else if target_l.contains(&q) {
                    40
                } else {
                    return None;
                };
                Some((score, app))
            })
            .collect();
        scored.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| a.1.name.cmp(&b.1.name)));
        scored.into_iter().take(limit).map(|(_, a)| a.clone()).collect()
    }

    /// The alias and the best catalog match that `launch_app` would try, without starting anything.
    pub fn launch_targets(&self, app_query: &str) -> Vec<String> {
        let q = app_query.trim();
        if q.is_empty() {
            return Vec::new();
        }
        let alias = platform::alias(&q.to_ascii_lowercase()).map(str::to_string);
        let best = self.search(Some(q), 1).into_iter().next().map(|app| app.launch_target);
        alias.into_iter().chain(best).collect()
    }

    /// Resolves a user-friendly app name ("spotify", "vs code", "calc", "chrome") and launches it instantly.
    pub fn launch_app(&self, app_query: &str, args: Option<&str>) -> Result<String> {
        let q = app_query.trim();
        if q.is_empty() {
            return Err(anyhow!("app name is empty"));
        }
        if is_self_app_name(q) {
            return Err(anyhow!(
                "GLIDE is already running as your overlay agent; do not launch or focus GLIDE's own window"
            ));
        }

        // Direct path or exe/uri?
        if Path::new(q).exists() || q.contains("://") || q.starts_with("ms-") || q.starts_with("shell:") {
            shell_execute(q, args)?;
            return Ok(format!("Launched '{}'", q));
        }

        // Friendly aliases
        let alias = platform::alias(&q.to_ascii_lowercase());
        if let Some(target) = alias {
            if shell_execute(target, args).is_ok() {
                return Ok(format!("Launched '{}' via {}", q, target));
            }
        }

        // Fuzzy lookup in indexed installed apps catalog
        if let Some(best) = self.search(Some(q), 1).into_iter().next() {
            shell_execute(&best.launch_target, args)?;
            return Ok(format!("Launched '{}' ({})", best.name, best.launch_target));
        }

        // Final fallback: let Windows ShellExecute resolve via App Paths / PATH
        shell_execute(q, args)?;
        Ok(format!("Launched '{}'", q))
    }

    pub fn open_url(url: &str) -> Result<String> {
        let trimmed = url.trim();
        let normalized = if trimmed.contains("://") || trimmed.contains(':') && !trimmed.starts_with('/') {
            let low = trimmed.to_ascii_lowercase();
            // Strict scheme allowlist (#62): block file://, javascript:, ms-msdt:, search-ms:, cmd:, etc.
            let allowed = low.starts_with("https://")
                || low.starts_with("http://")
                || low.starts_with("mailto:")
                || low.starts_with("ms-settings:");
            if !allowed {
                return Err(anyhow!(
                    "Blocked unsafe URL scheme in '{}' (only http/https/mailto/ms-settings allowed)",
                    trimmed
                ));
            }
            trimmed.to_string()
        } else {
            format!("https://{}", trimmed)
        };
        shell_execute(&normalized, None)?;
        Ok(format!("Opened URL {}", normalized))
    }

    /// Launches a fresh incognito / private browser window directly to `url` (Chrome `--incognito`,
    /// Edge `--inprivate`, or Firefox `-private-window`) — ideal for clean sessions or daily web
    /// games already completed in the user's primary browser.
    pub fn open_url_incognito(url: &str) -> Result<String> {
        let trimmed = url.trim();
        let normalized = if trimmed.contains("://") {
            trimmed.to_string()
        } else {
            format!("https://{}", trimmed)
        };
        if let Some(label) = platform::open_private(&normalized)? {
            return Ok(format!("Opened {} in {}", normalized, label));
        }
        Self::open_url(&normalized)
    }

    pub fn resolve_known_path(raw: &str) -> PathBuf {
        let trimmed = raw.trim().trim_matches('"');
        let userprofile = home();
        let lower = trimmed.to_ascii_lowercase();
        match lower.as_str() {
            "" | "~" | "home" | "user" => return userprofile.clone(),
            "desktop" => return userprofile.clone().join("Desktop"),
            "downloads" => return userprofile.clone().join("Downloads"),
            "documents" | "docs" => return userprofile.clone().join("Documents"),
            "pictures" | "photos" => return userprofile.clone().join("Pictures"),
            "videos" => return userprofile.clone().join("Videos"),
            "music" => return userprofile.clone().join("Music"),
            _ => {}
        }
        if let Some(rest) = trimmed.strip_prefix("~/").or_else(|| trimmed.strip_prefix(r"~\")) {
            return userprofile.clone().join(rest);
        }
        // Expand %USERPROFILE% / %APPDATA% / %LOCALAPPDATA%
        let expanded = trimmed
            .replace("%USERPROFILE%", &userprofile.to_string_lossy())
            .replace(
                "%APPDATA%",
                &std::env::var("APPDATA").unwrap_or_default(),
            )
            .replace(
                "%LOCALAPPDATA%",
                &std::env::var("LOCALAPPDATA").unwrap_or_default(),
            );
        PathBuf::from(expanded)
    }

    pub fn open_path(raw_path: &str) -> Result<String> {
        let resolved = Self::resolve_known_path(raw_path);
        if !resolved.exists() {
            return Err(anyhow!("path does not exist: {}", resolved.display()));
        }
        let s = resolved.to_string_lossy().to_string();
        shell_execute(&s, None)?;
        Ok(format!("Opened path {}", s))
    }

    pub fn list_files(
        raw_path: Option<&str>,
        query: Option<&str>,
        max_results: usize,
    ) -> Result<(PathBuf, Vec<FileEntry>)> {
        let default_newest = raw_path
            .is_some_and(|p| p.trim().eq_ignore_ascii_case("downloads"));
        Self::list_files_sorted(raw_path, query, max_results, default_newest)
    }

    pub fn list_files_sorted(
        raw_path: Option<&str>,
        query: Option<&str>,
        max_results: usize,
        sort_newest: bool,
    ) -> Result<(PathBuf, Vec<FileEntry>)> {
        let root = Self::resolve_known_path(raw_path.unwrap_or("Desktop"));
        if !root.exists() {
            return Err(anyhow!("directory not found: {}", root.display()));
        }
        let q = query.map(|s| s.trim().to_ascii_lowercase()).filter(|s| !s.is_empty());
        let mut entries = Vec::new();
        let max_depth = if q.is_some() { 3 } else { 1 };
        // Scan up to 240 candidates before sorting by modified_secs so the newest file is NEVER missed!
        let scan_cap = if sort_newest {
            max_results.clamp(1, 80).max(240)
        } else {
            max_results.clamp(1, 80)
        };
        collect_files(&root, 0, max_depth, q.as_deref(), scan_cap, &mut entries);
        if sort_newest {
            entries.sort_by(|a, b| {
                b.modified_secs
                    .cmp(&a.modified_secs)
                    .then_with(|| a.name.to_ascii_lowercase().cmp(&b.name.to_ascii_lowercase()))
            });
        } else {
            entries.sort_by(|a, b| {
                b.is_dir
                    .cmp(&a.is_dir)
                    .then_with(|| a.name.to_ascii_lowercase().cmp(&b.name.to_ascii_lowercase()))
            });
        }
        entries.truncate(max_results.clamp(1, 80));
        Ok((root, entries))
    }

    pub fn read_file_preview(raw_path: &str, max_chars: usize) -> Result<String> {
        let resolved = Self::resolve_known_path(raw_path);
        let bytes = std::fs::read(&resolved)
            .with_context(|| format!("failed to read {}", resolved.display()))?;
        let text = String::from_utf8_lossy(&bytes);
        let limit = max_chars.clamp(100, 4000);
        if text.chars().count() <= limit {
            Ok(text.into_owned())
        } else {
            let truncated: String = text.chars().take(limit).collect();
            Ok(format!("{}\n... [truncated]", truncated))
        }
    }
}

pub(crate) fn home() -> PathBuf {
    glide_core::paths::home_dir().unwrap_or_else(|| {
        if cfg!(windows) { r"C:\Users\Public".into() } else { std::env::temp_dir() }
    })
}

fn is_self_app_name(name: &str) -> bool {
    let low = name.trim().to_ascii_lowercase();
    let compact: String = low.chars().filter(|c| c.is_ascii_alphanumeric()).collect();
    compact == "glide" || compact == "glideexe" || compact == "glidecomputer"
}

fn collect_files(
    dir: &Path,
    depth: usize,
    max_depth: usize,
    query: Option<&str>,
    limit: usize,
    out: &mut Vec<FileEntry>,
) {
    if depth >= max_depth || out.len() >= limit {
        return;
    }
    let Ok(rd) = std::fs::read_dir(dir) else {
        return;
    };
    for entry in rd.flatten() {
        if out.len() >= limit {
            break;
        }
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().to_string();
        if name.starts_with('.') || name.eq_ignore_ascii_case("node_modules") || name.eq_ignore_ascii_case("target") {
            continue;
        }
        let meta = entry.metadata().ok();
        let is_dir = meta.as_ref().is_some_and(|m| m.is_dir());
        let size_bytes = meta.as_ref().map(|m| m.len()).unwrap_or(0);
        let modified_secs = meta
            .as_ref()
            .and_then(|m| m.modified().ok())
            .and_then(|t| t.duration_since(std::time::UNIX_EPOCH).ok())
            .map(|d| d.as_secs())
            .unwrap_or(0);

        let matches = match query {
            Some(q) => name.to_ascii_lowercase().contains(q),
            None => true,
        };
        if matches {
            out.push(FileEntry {
                name,
                path: path.to_string_lossy().to_string(),
                is_dir,
                size_bytes,
                modified_secs,
            });
        }
        if is_dir && depth + 1 < max_depth {
            collect_files(&path, depth + 1, max_depth, query, limit, out);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fast_catalog_indexes_builtins_and_resolves_known_folders() {
        let cat = AppCatalog::default();
        cat.refresh_fast();
        #[cfg(target_os = "linux")]
        let (query, name) = ("File Manager", "File Manager");
        #[cfg(not(target_os = "linux"))]
        let (query, name) = ("calc", "Calculator");
        let calc = cat.search(Some(query), 3);
        assert!(!calc.is_empty());
        assert_eq!(calc[0].name, name);

        let desktop = AppCatalog::resolve_known_path("Desktop");
        assert!(desktop.ends_with("Desktop"));
        assert!(is_self_app_name("GLIDE"));
        assert!(is_self_app_name("glide.exe"));
        assert!(cat.launch_app("GLIDE", None).is_err());
        // Unsafe URI schemes MUST be rejected by open_url (#62)
        for bad in ["file:///C:/Windows/win.ini", "javascript:alert(1)", "ms-msdt:/id", "search-ms:query=pass"] {
            assert!(AppCatalog::open_url(bad).is_err(), "expected open_url to reject {bad}");
        }
    }
}
