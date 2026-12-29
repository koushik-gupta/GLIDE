use anyhow::{anyhow, Context, Result};
use chrono::{Local, NaiveDateTime, TimeZone};
use serde::{Deserialize, Serialize};
use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct MemoryHit {
    pub file: String,
    pub heading: String,
    pub snippet: String,
    pub score: usize,
}

/// Compact working-memory entry tracking a browser tab, URL, or desktop window recently visited
/// by the user or agent so `"go back to <site/app>"` and 5–30 minute recall never lose track of open tabs.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct RecentVisit {
    pub timestamp_epoch: i64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub url: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub host: Option<String>,
    pub tab_title: String,
    pub window_title: String,
    pub process_name: String,
}

/// Persistent human-readable Markdown memory & scratchpad store (`%APPDATA%\GLIDE\memory\`).
///
/// Maintains:
/// - `scratchpad.md`: active working context, pending messages/drafts, multi-task state (deduplicated by heading)
/// - `memory.md`: durable timestamped long-term facts, drafts, people, preferences (searchable across 1M+ tokens)
/// - `session-log.md`: automatic rolling log of every completed turn so nothing is ever lost after diversions
/// - `notes/<topic>.md`: optional topic-specific markdown files
#[derive(Debug, Clone)]
pub struct MemoryStore {
    root: PathBuf,
}

impl Default for MemoryStore {
    fn default() -> Self {
        Self::new_default()
    }
}

impl MemoryStore {
    pub fn new_default() -> Self {
        let root = crate::AppConfig::config_path()
            .parent()
            .map(|p| p.join("memory"))
            .unwrap_or_else(|| std::env::temp_dir().join("glide-memory"));
        let store = Self { root };
        let _ = store.ensure_initialized();
        store
    }

    pub fn in_dir(root: PathBuf) -> Self {
        let store = Self { root };
        let _ = store.ensure_initialized();
        store
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    fn ensure_initialized(&self) -> Result<()> {
        fs::create_dir_all(self.root.join("notes"))
            .with_context(|| format!("failed to create memory dir {}", self.root.display()))?;
        let scratch = self.root.join("scratchpad.md");
        if !scratch.exists() {
            fs::write(
                &scratch,
                "# GLIDE Working Scratchpad\n\nActive tasks, drafts, and mid-task context.\n",
            )?;
        }
        let mem = self.root.join("memory.md");
        if !mem.exists() {
            fs::write(
                &mem,
                "# GLIDE Long-Term Memory\n\nSaved facts, messages, people, and notes across sessions.\n",
            )?;
        }
        Ok(())
    }

    /// Clears all saved memory (`scratchpad.md`, `memory.md`, `session-log.md`,
    /// `recent-tabs.json`, and all topic notes in `notes/`) and re-initializes clean headers.
    pub fn clear_all(&self) -> Result<usize> {
        let mut cleared = 0usize;
        for name in ["scratchpad.md", "memory.md", "session-log.md", "recent-tabs.json"] {
            let p = self.root.join(name);
            if p.is_file() && fs::remove_file(&p).is_ok() {
                cleared += 1;
            }
        }
        let notes_dir = self.root.join("notes");
        if let Ok(entries) = fs::read_dir(&notes_dir) {
            for e in entries.flatten() {
                let p = e.path();
                if p.is_file() && fs::remove_file(&p).is_ok() {
                    cleared += 1;
                }
            }
        }
        self.ensure_initialized()?;
        Ok(cleared)
    }

    /// Saves or updates a Markdown entry in `scratchpad.md`, `memory.md`, or `notes/<key>.md`.
    pub fn save(&self, kind: &str, key: &str, content: &str) -> Result<String> {
        self.ensure_initialized()?;
        let key = key.trim();
        let content = content.trim();
        if key.is_empty() || content.is_empty() {
            return Err(anyhow!("memory_save requires non-empty 'key' and 'content'"));
        }
        let stamp = Local::now().format("%Y-%m-%d %H:%M").to_string();
        match kind.trim().to_ascii_lowercase().as_str() {
            "scratchpad" | "scratch" | "task" => {
                let path = self.root.join("scratchpad.md");
                let existing = fs::read_to_string(&path).unwrap_or_default();
                let updated = upsert_markdown_section(&existing, key, &format!("_Updated {}_\n{}", stamp, content));
                fs::write(&path, updated)?;
                Ok(format!("Saved '{}' to scratchpad.md", key))
            }
            "note" | "topic" => {
                let slug = sanitize_slug(key);
                let rel = format!("notes/{}.md", slug);
                let path = self.root.join(&rel);
                let mut f = OpenOptions::new().create(true).append(true).open(&path)?;
                writeln!(f, "\n## [{}] {}\n{}\n", stamp, key, content)?;
                Ok(format!("Saved '{}' to {}", key, rel))
            }
            _ => {
                let path = self.root.join("memory.md");
                let mut f = OpenOptions::new().create(true).append(true).open(&path)?;
                writeln!(f, "\n## [{}] {}\n{}\n", stamp, key, content)?;
                Ok(format!("Saved '{}' to memory.md", key))
            }
        }
    }

    /// Appends a compact one-line turn checkpoint to `session-log.md` for long-horizon recall.
    pub fn append_session_turn(&self, goal: &str, summary: &str) {
        let goal = goal.trim();
        let summary = summary.trim();
        if goal.is_empty() || summary.is_empty() {
            return;
        }
        let _ = self.ensure_initialized();
        let path = self.root.join("session-log.md");
        if let Ok(mut f) = OpenOptions::new().create(true).append(true).open(&path) {
            let stamp = Local::now().format("%Y-%m-%d %H:%M:%S");
            let g_clean = goal.replace('\n', " ");
            let s_clean = summary.replace('\n', " ");
            let _ = writeln!(f, "- [{}] **Goal**: {} | **Result**: {}", stamp, g_clean, s_clean);
        }
    }

    /// Reads one of the memory markdown files (`scratchpad.md`, `memory.md`, `session-log.md`, or `notes/<name>.md`).
    pub fn read(&self, file: &str, max_chars: usize) -> Result<String> {
        self.ensure_initialized()?;
        let clean = file.trim().replace('\\', "/");
        if clean.contains("..") || clean.starts_with('/') {
            return Err(anyhow!("invalid memory file path '{}'", file));
        }
        let rel = if clean.is_empty() || clean.eq_ignore_ascii_case("scratchpad") {
            "scratchpad.md".to_string()
        } else if clean.eq_ignore_ascii_case("memory") {
            "memory.md".to_string()
        } else if clean.eq_ignore_ascii_case("session-log") || clean.eq_ignore_ascii_case("log") {
            "session-log.md".to_string()
        } else if clean.ends_with(".md") {
            clean
        } else {
            format!("notes/{}.md", sanitize_slug(&clean))
        };
        let path = self.root.join(&rel);
        if !path.is_file() {
            return Ok(format!("({} does not exist yet)", rel));
        }
        let raw = fs::read_to_string(&path)?;
        let total = raw.chars().count();
        if total <= max_chars {
            Ok(raw)
        } else {
            // Keep the newest tail (most recent entries!) when truncating
            let skip = total - max_chars;
            let tail: String = raw.chars().skip(skip).collect();
            Ok(format!("…(truncated older entries)\n{}", tail))
        }
    }

    /// Fast full-text keyword search across ALL `.md` files in `memory/` (including `notes/*.md`).
    pub fn search(&self, query: &str, max_hits: usize) -> Result<Vec<MemoryHit>> {
        self.ensure_initialized()?;
        let q_low = query.trim().to_lowercase();
        let terms: Vec<String> = q_low
            .split(|c: char| !c.is_alphanumeric())
            .filter(|w| {
                w.len() >= 2
                    && !matches!(
                        *w,
                        "the" | "and" | "for" | "that" | "this" | "with" | "from" | "what" | "was" | "were" | "did"
                    )
            })
            .map(|w| w.to_string())
            .collect();
        if terms.is_empty() {
            return Ok(Vec::new());
        }

        let mut files: Vec<(String, PathBuf)> = Vec::new();
        for name in ["scratchpad.md", "memory.md", "session-log.md"] {
            let p = self.root.join(name);
            if p.is_file() {
                files.push((name.to_string(), p));
            }
        }
        if let Ok(entries) = fs::read_dir(self.root.join("notes")) {
            for e in entries.flatten() {
                let p = e.path();
                if p.extension().and_then(|s| s.to_str()) == Some("md") {
                    if let Some(fname) = p.file_name().and_then(|s| s.to_str()) {
                        files.push((format!("notes/{}", fname), p));
                    }
                }
            }
        }

        let mut hits = Vec::new();
        for (rel, path) in files {
            let Ok(content) = fs::read_to_string(&path) else {
                continue;
            };
            let blocks = split_markdown_blocks(&content);
            let total_blocks = blocks.len().max(1);
            for (idx, (heading, body)) in blocks.into_iter().enumerate() {
                let combined = format!("{}\n{}", heading, body);
                let low = combined.to_lowercase();
                let mut score = 0usize;
                for term in &terms {
                    if low.contains(term) {
                        score += 10;
                    }
                }
                if score == 0 {
                    continue;
                }
                if !q_low.is_empty() && low.contains(&q_low) {
                    score += 25;
                }
                // Slight recency preference for newer entries in append-only files
                score += (idx * 3) / total_blocks;
                let snippet: String = combined.trim().chars().take(360).collect();
                hits.push(MemoryHit {
                    file: rel.clone(),
                    heading,
                    snippet,
                    score,
                });
            }
        }

        hits.sort_by(|a, b| b.score.cmp(&a.score));
        hits.truncate(max_hits.max(1));
        Ok(hits)
    }

    /// Records a visited browser tab, URL, or desktop window into `recent-tabs.json`
    /// so returning to a tab/app 5–30 minutes later resolves its exact live tab title instantly.
    pub fn record_visit(
        &self,
        url: Option<&str>,
        tab_title: &str,
        window_title: &str,
        process_name: &str,
    ) {
        let proc_low = process_name.trim().to_ascii_lowercase();
        let win_trim = window_title.trim();
        let tab_trim = tab_title.trim();
        if matches!(proc_low.as_str(), "glide.exe" | "glide" | "glide-native.exe")
            || win_trim.eq_ignore_ascii_case("glide")
            || (tab_trim.is_empty() && win_trim.is_empty() && url.is_none())
        {
            return;
        }
        let _ = self.ensure_initialized();
        let now = Local::now().timestamp();
        let clean_url = url
            .map(str::trim)
            .filter(|u| !u.is_empty() && (u.contains("://") || u.contains('.')))
            .map(|u| u.to_string());
        let host = clean_url.as_deref().and_then(extract_url_host);
        let effective_tab = if !tab_trim.is_empty() {
            tab_trim.to_string()
        } else {
            strip_browser_space_prefix(win_trim)
        };
        if effective_tab.eq_ignore_ascii_case("New Tab") && host.is_none() {
            return;
        }

        let mut visits = self.load_recent_visits();
        // Prune stale visits older than 6 hours
        visits.retain(|v| now.saturating_sub(v.timestamp_epoch) <= 6 * 3600);

        let eff_low = effective_tab.to_lowercase();
        // Prevent cross-site pollution: never associate a URL/host from one known brand
        // (e.g. youtube.com) with a tab title that explicitly belongs to another brand (e.g. GitHub)!
        let url_brand = host
            .as_deref()
            .and_then(detect_known_site_brand)
            .or_else(|| clean_url.as_deref().and_then(detect_known_site_brand));
        let title_brand = detect_known_site_brand(&effective_tab)
            .or_else(|| detect_known_site_brand(win_trim));
        let (clean_url, host) = match (url_brand, title_brand) {
            (Some(ub), Some(tb)) if ub != tb => (None, None),
            _ => (clean_url, host),
        };

        let mut preserved_url = clean_url.clone();
        let mut preserved_host = host.clone();
        if let Some(pos) = visits.iter().position(|v| {
            let same_host = host.is_some() && v.host == host && v.tab_title.eq_ignore_ascii_case(&effective_tab);
            let same_tab = !eff_low.is_empty()
                && v.tab_title.to_lowercase() == eff_low
                && v.process_name.eq_ignore_ascii_case(process_name.trim());
            let same_url = clean_url.is_some() && v.url == clean_url;
            same_host || same_tab || same_url
        }) {
            let old = visits.remove(pos);
            let old_brand = old.host.as_deref().and_then(detect_known_site_brand);
            let old_conflicts = match (old_brand, title_brand) {
                (Some(ob), Some(tb)) if ob != tb => true,
                _ => false,
            };
            if preserved_url.is_none() && !old_conflicts {
                preserved_url = old.url;
            }
            if preserved_host.is_none() && !old_conflicts {
                preserved_host = old.host;
            }
        }

        visits.push(RecentVisit {
            timestamp_epoch: now,
            url: preserved_url,
            host: preserved_host,
            tab_title: effective_tab,
            window_title: win_trim.to_string(),
            process_name: process_name.trim().to_string(),
        });
        if visits.len() > 30 {
            let drop_n = visits.len() - 30;
            visits.drain(0..drop_n);
        }
        let path = self.root.join("recent-tabs.json");
        if let Ok(json) = serde_json::to_string_pretty(&visits) {
            let _ = fs::write(path, json);
        }
    }

    fn load_recent_visits(&self) -> Vec<RecentVisit> {
        let path = self.root.join("recent-tabs.json");
        fs::read_to_string(path)
            .ok()
            .and_then(|raw| serde_json::from_str::<Vec<RecentVisit>>(&raw).ok())
            .unwrap_or_default()
    }

    /// Returns recent visited tabs/windows within `max_age_secs`, newest first.
    pub fn recent_visits(&self, max_age_secs: i64, limit: usize) -> Vec<RecentVisit> {
        let now = Local::now().timestamp();
        self.load_recent_visits()
            .into_iter()
            .rev()
            .filter(|v| now.saturating_sub(v.timestamp_epoch) <= max_age_secs)
            .take(limit)
            .collect()
    }

    /// Returns the most recently recorded host for an exact live tab title (ignoring browser
    /// space prefixes like `"Main: "` and unread prefixes like `"(3) "`), so `switch_tab` never
    /// mistakenly switches a known `github.com` tab when looking for `"youtube"`.
    pub fn host_for_tab_title(&self, tab_title: &str) -> Option<String> {
        let target = normalize_tab_match_key(tab_title);
        if target.len() < 2 {
            return None;
        }
        for visit in self.recent_visits(6 * 3600, 30) {
            let v_tab = normalize_tab_match_key(&visit.tab_title);
            let v_win = normalize_tab_match_key(&visit.window_title);
            if v_tab == target || v_win == target {
                if let Some(h) = visit.host {
                    return Some(h);
                }
            }
        }
        None
    }

    /// Looks up recently observed tab titles matching a site name, domain, or keyword
    /// (e.g. `"youtube"` -> `["(39) lofi music"]`, `"github"` -> `["koushik-gupta/GLIDE..."]`),
    /// newest first, so `switch_tab` finds existing tabs even when the tab title omits the brand name!
    pub fn lookup_recent_tab_titles(&self, query: &str) -> Vec<String> {
        let q = query.trim().to_lowercase();
        if q.len() < 2 {
            return Vec::new();
        }
        let expanded = expand_site_aliases(&q);
        let mut titles = Vec::new();
        for visit in self.recent_visits(6 * 3600, 30) {
            let haystack = format!(
                "{} {} {} {}",
                visit.url.as_deref().unwrap_or(""),
                visit.host.as_deref().unwrap_or(""),
                visit.tab_title,
                visit.window_title
            )
            .to_lowercase();
            let matched = expanded.iter().any(|term| haystack.contains(term));
            if !matched {
                continue;
            }
            if !visit.tab_title.is_empty()
                && !is_generic_tab_title(&visit.tab_title)
                && !titles.iter().any(|t: &String| t.to_lowercase() == visit.tab_title.to_lowercase())
            {
                titles.push(visit.tab_title.clone());
            }
            let stripped = strip_browser_space_prefix(&visit.window_title);
            if !stripped.is_empty()
                && !is_generic_tab_title(&stripped)
                && !titles.iter().any(|t: &String| t.to_lowercase() == stripped.to_lowercase())
            {
                titles.push(stripped);
            }
        }
        titles
    }

    /// Returns a compact, high-signal summary of working scratchpad, saved memory facts (with values!),
    /// recently visited tabs/apps, and recent session turns (last 30 minutes) for prompt injection.
    pub fn compact_prompt_context(&self, max_chars: usize) -> String {
        let mut out = String::new();
        let now = Local::now().timestamp();

        if let Ok(scratch) = fs::read_to_string(self.root.join("scratchpad.md")) {
            let blocks = split_markdown_blocks(&scratch);
            let mut active: Vec<String> = blocks
                .into_iter()
                .filter(|(h, b)| !h.starts_with("# GLIDE") && !b.trim().is_empty())
                .rev()
                .take(4)
                .map(|(h, b)| {
                    let body_short: String = b.trim().replace('\n', " ").chars().take(150).collect();
                    format!("- {}: {}", h.trim_start_matches('#').trim(), body_short)
                })
                .collect();
            active.reverse();
            if !active.is_empty() {
                out.push_str("[SCRATCHPAD (scratchpad.md)]:\n");
                out.push_str(&active.join("\n"));
                out.push('\n');
            }
        }

        if let Ok(mem) = fs::read_to_string(self.root.join("memory.md")) {
            let blocks = split_markdown_blocks(&mem);
            let mut saved: Vec<String> = blocks
                .into_iter()
                .filter(|(h, b)| h.starts_with("## ") && !b.trim().is_empty())
                .rev()
                .take(4)
                .map(|(h, b)| {
                    let clean_h = h.trim_start_matches('#').trim();
                    let body_short: String = b.trim().replace('\n', " ").chars().take(120).collect();
                    format!("- {}: {}", clean_h, body_short)
                })
                .collect();
            saved.reverse();
            if !saved.is_empty() {
                out.push_str("[SAVED MEMORY (memory.md — use memory_search for older entries)]:\n");
                out.push_str(&saved.join("\n"));
                out.push('\n');
            }
        }

        let recent_tabs = self.recent_visits(30 * 60, 6);
        if !recent_tabs.is_empty() {
            let items: Vec<String> = recent_tabs
                .into_iter()
                .map(|v| {
                    let age = format_relative_age(now.saturating_sub(v.timestamp_epoch));
                    let title: String = v.tab_title.chars().take(36).collect();
                    if let Some(host) = v.host {
                        format!("\"{}\" ({}, {})", title, host, age)
                    } else {
                        format!("\"{}\" ({}, {})", title, v.process_name, age)
                    }
                })
                .collect();
            out.push_str("[RECENT TABS & APPS (last 30m — prefer switch_tab over opening duplicate tabs)]: ");
            out.push_str(&items.join(" | "));
            out.push('\n');
        }

        if let Ok(log) = fs::read_to_string(self.root.join("session-log.md")) {
            let mut recent_turns: Vec<String> = log
                .lines()
                .rev()
                .filter(|l| l.starts_with("- ["))
                .filter_map(|line| {
                    let age_secs = parse_session_log_age_secs(line, now)?;
                    if age_secs > 30 * 60 {
                        return None;
                    }
                    let rest = line.split_once("] ").map(|(_, r)| r).unwrap_or(line);
                    let compact: String = rest
                        .replace("**Goal**: ", "")
                        .replace(" | **Result**: ", " -> ")
                        .chars()
                        .take(120)
                        .collect();
                    Some(format!("- [{}] {}", format_relative_age(age_secs), compact))
                })
                .take(5)
                .collect();
            recent_turns.reverse();
            if !recent_turns.is_empty() {
                out.push_str("[RECENT SESSION MEMORY (last 30m)]:\n");
                out.push_str(&recent_turns.join("\n"));
                out.push('\n');
            }
        }

        if out.chars().count() > max_chars {
            out.chars().take(max_chars).collect()
        } else {
            out
        }
    }
}

fn extract_url_host(url: &str) -> Option<String> {
    let after_scheme = url.split_once("://").map_or(url, |(_, rest)| rest);
    let host_port = after_scheme.split(['/', '?', '#']).next()?.trim();
    let host = host_port
        .rsplit('@')
        .next()?
        .split(':')
        .next()?
        .trim()
        .trim_start_matches("www.")
        .to_ascii_lowercase();
    if host.is_empty() || !host.contains('.') {
        None
    } else {
        Some(host)
    }
}

fn strip_browser_space_prefix(title: &str) -> String {
    let t = title.trim();
    // Dia / Arc prefix window titles with the Space name, e.g. "Main: (170) WhatsApp"
    if let Some((prefix, rest)) = t.split_once(": ") {
        if prefix.len() <= 20 && !prefix.contains("http") && !rest.trim().is_empty() {
            return rest.trim().to_string();
        }
    }
    t.to_string()
}

pub fn normalize_tab_match_key(title: &str) -> String {
    let stripped = strip_browser_space_prefix(title);
    let mut s = stripped.trim();
    // Strip leading unread counter like "(39) " or "(170) "
    if let Some(rest) = s.strip_prefix('(') {
        if let Some((digits, after)) = rest.split_once(')') {
            if !digits.is_empty() && digits.chars().all(|c| c.is_ascii_digit()) {
                s = after.trim();
            }
        }
    }
    s.to_lowercase()
}

pub fn detect_known_site_brand(text: &str) -> Option<&'static str> {
    let low = text.trim().to_ascii_lowercase();
    if low.is_empty() {
        return None;
    }
    const BRANDS: &[(&str, &[&str])] = &[
        ("youtube", &["youtube.com", "youtu.be", "youtube"]),
        ("github", &["github.com", "github"]),
        ("whatsapp", &["web.whatsapp.com", "whatsapp"]),
        ("docs", &["docs.google.com", "google docs"]),
        ("sheets", &["sheets.google.com", "google sheets"]),
        ("slides", &["slides.google.com", "google slides"]),
        ("drive", &["drive.google.com", "google drive"]),
        ("gmail", &["mail.google.com", "gmail"]),
        ("excalidraw", &["excalidraw.com", "excalidraw"]),
        ("chess", &["chess.com"]),
        ("linkedin", &["linkedin.com", "linkedin"]),
        ("huggingface", &["huggingface.co", "hugging face"]),
        ("chatgpt", &["chatgpt.com", "chatgpt"]),
        ("claude", &["claude.ai"]),
        ("gemini", &["gemini.google.com"]),
        ("reddit", &["reddit.com", "reddit"]),
        ("figma", &["figma.com", "figma"]),
        ("notion", &["notion.so", "notion"]),
    ];
    for (brand, needles) in BRANDS {
        if needles.iter().any(|n| low.contains(n)) {
            return Some(*brand);
        }
    }
    None
}

fn is_generic_tab_title(title: &str) -> bool {
    let k = normalize_tab_match_key(title);
    matches!(
        k.as_str(),
        "" | "new tab" | "untitled" | "feed" | "home" | "settings" | "profile" | "dashboard" | "notifications"
    )
}

fn expand_site_aliases(q: &str) -> Vec<String> {
    let mut terms = vec![q.to_string()];
    let extras: &[&str] = match q {
        "whatsapp" | "whats app" => &["web.whatsapp.com", "whatsapp"],
        "youtube" | "you tube" | "yt" => &["youtube.com", "youtu.be", "youtube"],
        "gmail" | "google mail" | "email" | "mail" => &["mail.google.com", "gmail", "inbox"],
        "docs" | "google docs" | "google doc" => &["docs.google.com", "google docs"],
        "sheets" | "google sheets" => &["sheets.google.com", "google sheets"],
        "slides" | "google slides" => &["slides.google.com", "google slides"],
        "drive" | "google drive" => &["drive.google.com", "google drive"],
        "calendar" | "google calendar" => &["calendar.google.com", "google calendar"],
        "x" | "twitter" => &["x.com", "twitter.com", "/ x"],
        "github" | "git hub" => &["github.com", "github"],
        "excalidraw" => &["excalidraw.com", "excalidraw"],
        "linkedin" | "linked in" => &["linkedin.com", "linkedin"],
        "chess" | "chess.com" => &["chess.com", "chess"],
        "krillion" | "krillian" => &["krillion.io", "krillion"],
        "chatgpt" | "chat gpt" => &["chatgpt.com", "chatgpt"],
        "claude" => &["claude.ai", "claude"],
        "gemini" => &["gemini.google.com", "gemini"],
        "notion" => &["notion.so", "notion"],
        "figma" => &["figma.com", "figma"],
        "reddit" => &["reddit.com", "reddit"],
        "netflix" => &["netflix.com", "netflix"],
        _ => &[],
    };
    for e in extras {
        if !terms.iter().any(|t| t == e) {
            terms.push((*e).to_string());
        }
    }
    terms
}

fn format_relative_age(secs: i64) -> String {
    if secs < 60 {
        "just now".to_string()
    } else if secs < 3600 {
        format!("{}m ago", secs / 60)
    } else {
        format!("{}h ago", secs / 3600)
    }
}

fn parse_session_log_age_secs(line: &str, now_epoch: i64) -> Option<i64> {
    let inner = line.strip_prefix("- [")?;
    let (stamp, _) = inner.split_once(']')?;
    let naive = NaiveDateTime::parse_from_str(stamp.trim(), "%Y-%m-%d %H:%M:%S").ok()?;
    let dt = Local.from_local_datetime(&naive).single()?;
    Some(now_epoch.saturating_sub(dt.timestamp()))
}

fn sanitize_slug(raw: &str) -> String {
    let slug: String = raw
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() { c.to_ascii_lowercase() } else { '-' })
        .collect();
    let trimmed = slug.trim_matches('-');
    if trimmed.is_empty() {
        "note".to_string()
    } else {
        trimmed.chars().take(48).collect()
    }
}

fn upsert_markdown_section(existing: &str, key: &str, new_body: &str) -> String {
    let target_header = format!("## {}", key);
    let target_low = target_header.to_ascii_lowercase();
    let lines: Vec<&str> = existing.lines().collect();
    let mut out: Vec<String> = Vec::with_capacity(lines.len() + 4);
    let mut replaced = false;
    let mut skipping = false;

    for line in lines {
        if line.starts_with("## ") {
            if skipping {
                skipping = false;
            }
            if line.trim().to_ascii_lowercase() == target_low {
                out.push(target_header.clone());
                out.push(new_body.to_string());
                out.push(String::new());
                replaced = true;
                skipping = true;
                continue;
            }
        }
        if !skipping {
            out.push(line.to_string());
        }
    }

    if !replaced {
        if !out.last().is_some_and(|l| l.trim().is_empty()) {
            out.push(String::new());
        }
        out.push(target_header);
        out.push(new_body.to_string());
        out.push(String::new());
    }
    out.join("\n")
}

fn split_markdown_blocks(content: &str) -> Vec<(String, String)> {
    let mut blocks = Vec::new();
    let mut cur_heading = String::new();
    let mut cur_body = String::new();

    for line in content.lines() {
        if line.starts_with("# ") || line.starts_with("## ") || line.starts_with("### ") {
            if !cur_heading.is_empty() || !cur_body.trim().is_empty() {
                blocks.push((cur_heading.clone(), cur_body.clone()));
            }
            cur_heading = line.trim().to_string();
            cur_body.clear();
        } else if line.starts_with("- [") {
            // Session log lines are each their own searchable unit
            if !cur_heading.is_empty() || !cur_body.trim().is_empty() {
                blocks.push((cur_heading.clone(), cur_body.clone()));
                cur_heading.clear();
                cur_body.clear();
            }
            blocks.push(("session-log".to_string(), line.to_string()));
        } else {
            cur_body.push_str(line);
            cur_body.push('\n');
        }
    }
    if !cur_heading.is_empty() || !cur_body.trim().is_empty() {
        blocks.push((cur_heading, cur_body));
    }
    blocks
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn unicode_memory_and_tab_search_preserve_display_case() {
        let dir = std::env::temp_dir().join(format!("glide-unicode-{}", uuid::Uuid::new_v4()));
        let store = MemoryStore::in_dir(dir.clone());
        store.save("memory", "Встреча с Иваном", "José's café order").unwrap();
        for query in ["встреча иваном", "JOSÉ CAFÉ"] {
            let hits = store.search(query, 5).unwrap();
            assert!(hits.iter().any(|h| h.snippet.contains("José's café order")));
        }
        let title = "Москва — Википедия";
        store.record_visit(None, title, title, "firefox");
        assert_eq!(store.lookup_recent_tab_titles("москва"), [title]);
        assert_eq!(store.lookup_recent_tab_titles("ВИКИПЕДИЯ"), [title]);
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn saves_updates_scratchpad_and_recalls_across_long_memory() {
        let dir = std::env::temp_dir().join(format!("glide-mem-test-{}", uuid::Uuid::new_v4()));
        let store = MemoryStore::in_dir(dir.clone());

        store
            .save("memory", "Message for Ahmad", "Tell Ahmad the build ships at 8 PM sharp.")
            .unwrap();
        store
            .save("scratchpad", "Active Task", "Step 1: check Gmail, Step 2: reply to Ahmad")
            .unwrap();
        store
            .save("scratchpad", "Active Task", "Step 2: reply to Ahmad on WhatsApp")
            .unwrap();
        store.append_session_turn("Open Gmail", "Summarized 4 emails including NayaPay.");

        let scratch = store.read("scratchpad.md", 4000).unwrap();
        assert!(scratch.contains("reply to Ahmad on WhatsApp"));
        assert!(!scratch.contains("Step 1: check Gmail"));

        let hits = store.search("Ahmad build ships", 5).unwrap();
        assert!(!hits.is_empty());
        assert_eq!(hits[0].file, "memory.md");
        assert!(hits[0].snippet.contains("8 PM sharp"));

        let log_hits = store.search("NayaPay Gmail", 5).unwrap();
        assert!(log_hits.iter().any(|h| h.file == "session-log.md"));

        let ctx = store.compact_prompt_context(1400);
        assert!(ctx.contains("Active Task"));
        assert!(ctx.contains("Message for Ahmad"));
        assert!(ctx.contains("8 PM sharp"));
        assert!(ctx.contains("Open Gmail -> Summarized 4 emails"));

        // Verify recent-tabs working memory remembers URL -> non-brand tab titles!
        store.record_visit(
            Some("https://web.whatsapp.com/"),
            "WhatsApp",
            "Main: (170) WhatsApp",
            "Dia.exe",
        );
        store.record_visit(
            Some("https://www.youtube.com/watch?v=12345"),
            "(39) lofi music",
            "Main: (39) lofi music - YouTube",
            "Dia.exe",
        );
        store.record_visit(None, "GLIDE", "GLIDE", "glide.exe");

        let yt_tabs = store.lookup_recent_tab_titles("youtube");
        assert!(yt_tabs.iter().any(|t| t == "(39) lofi music"));
        let wa_tabs = store.lookup_recent_tab_titles("whatsapp");
        assert!(wa_tabs.iter().any(|t| t == "WhatsApp"));

        let ctx2 = store.compact_prompt_context(1600);
        assert!(ctx2.contains("[RECENT TABS & APPS"));
        assert!(ctx2.contains("web.whatsapp.com"));
        assert!(ctx2.contains("(39) lofi music"));
        assert!(!ctx2.contains("GLIDE"));

        // Verify clear_all wipes scratchpad, long-term memory, session log, notes, and recent tabs!
        store.save("note", "Project Ideas", "Some saved topic note").unwrap();
        let cleared = store.clear_all().unwrap();
        assert!(cleared >= 4);
        assert!(store.search("Ahmad", 5).unwrap().is_empty());
        assert!(store.recent_visits(3600, 10).is_empty());
        assert!(store.compact_prompt_context(1600).trim().is_empty());

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn guards_against_cross_site_tab_pollution_and_tracks_exact_hosts() {
        let dir = std::env::temp_dir().join(format!("glide-tabguard-{}", uuid::Uuid::new_v4()));
        let store = MemoryStore::in_dir(dir.clone());

        store.record_visit(
            Some("https://www.youtube.com/@alisharjeelofficial"),
            "Ali Sharjeel",
            "Main: Ali Sharjeel - YouTube",
            "Dia.exe",
        );
        store.record_visit(
            Some("https://github.com/AliSharjeell"),
            "AliSharjeell (Ali Sharjeel)",
            "Main: AliSharjeell (Ali Sharjeel)",
            "Dia.exe",
        );
        // Attempted cross-site corruption: youtube URL paired with a GitHub title must NOT bind!
        store.record_visit(
            Some("https://www.youtube.com/"),
            "Pull requests · GitHub",
            "Main: Pull requests · GitHub",
            "Dia.exe",
        );

        assert_eq!(
            store.host_for_tab_title("AliSharjeell (Ali Sharjeel)").as_deref(),
            Some("github.com")
        );
        assert_eq!(store.host_for_tab_title("Pull requests · GitHub"), None);
        assert_eq!(
            normalize_tab_match_key("Main: (169) WhatsApp"),
            "whatsapp"
        );
        assert_ne!(
            normalize_tab_match_key("Ali Sharjeel"),
            normalize_tab_match_key("AliSharjeell (Ali Sharjeel)")
        );
        assert_eq!(detect_known_site_brand("github.com"), Some("github"));
        assert_eq!(detect_known_site_brand("https://www.youtube.com/"), Some("youtube"));

        let _ = fs::remove_dir_all(&dir);
    }
}
