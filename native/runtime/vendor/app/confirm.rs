//! Dive 3 sleek dark monotone human confirmation popup with live voice Yes/No approval
//! and 1-click "Bypass all" toggle.
//!
//! Replaces the legacy Win32 `MessageBoxW` with a custom borderless layered obsidian card
//! (`tiny_skia` + bundled Inter typography) positioned cleanly below the Dynamic Notch:
//! - Registers `set_confirm_dialog_hwnd(hwnd)` on creation so GLIDE's own synthetic
//!   mouse/keyboard engine cannot click or type into it
//! - Listens to live local speech via `VoiceEngine::set_confirm_intercept(true)` so saying
//!   **"Yes" / "Allow" / "Go ahead"** approves, **"No" / "Cancel" / "Stop"** denies, and
//!   **"Bypass all" / "Always allow"** disables future popups automatically
//! - Also responds to mouse clicks (**Allow**, **Deny**, **Bypass all**) and keyboard
//!   (`Y` = Allow, `N` / `Esc` = Deny)

use glide_core::SteeringHub;
use glide_cursor::set_confirm_dialog_hwnd;
use glide_cursor::typography::{draw_text, inter, measure_text};
use glide_voice::VoiceEngine;
#[cfg(windows)]
use parking_lot::Mutex;
#[cfg(windows)]
use std::sync::OnceLock;
use std::time::{Duration, Instant};
use tiny_skia::{Color, FillRule, LineCap, LineJoin, Paint, PathBuilder, Pixmap, Stroke, Transform};
#[cfg(windows)]
use windows::core::w;
#[cfg(windows)]
use windows::Win32::Foundation::{COLORREF, HWND, LPARAM, LRESULT, POINT, SIZE, WPARAM};
#[cfg(windows)]
use windows::Win32::Graphics::Gdi::{
    CreateCompatibleDC, CreateDIBSection, DeleteDC, DeleteObject, SelectObject, AC_SRC_ALPHA,
    AC_SRC_OVER, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, BLENDFUNCTION, DIB_RGB_COLORS,
};
#[cfg(windows)]
use windows::Win32::System::LibraryLoader::GetModuleHandleW;
#[cfg(windows)]
use windows::Win32::UI::Input::KeyboardAndMouse::{GetAsyncKeyState, VK_ESCAPE};
#[cfg(windows)]
use windows::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, GetMessageW,
    GetSystemMetrics, KillTimer, LoadCursorW, PostQuitMessage, RegisterClassW, SetCursor,
    SetTimer, SetWindowPos, ShowWindow, TranslateMessage, UpdateLayeredWindow, CS_HREDRAW,
    CS_VREDRAW, HWND_TOPMOST, IDC_ARROW, IDC_HAND, MSG, SM_CXSCREEN, SWP_NOACTIVATE, SWP_SHOWWINDOW,
    SW_SHOWNOACTIVATE, ULW_ALPHA, WM_DESTROY, WM_KEYDOWN, WM_LBUTTONUP, WM_MOUSEMOVE, WM_SETCURSOR,
    WM_TIMER, WNDCLASSW, WS_EX_LAYERED, WS_EX_TOOLWINDOW, WS_EX_TOPMOST, WS_POPUP,
};

const CARD_W: i32 = 432;
const CARD_H: i32 = 164;
#[cfg(windows)]
const TIMER_POLL_ID: usize = 0xC0F1;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ConfirmRequest {
    pub action: String,
    pub target: String,
    pub detail: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ConfirmOutcome {
    Approved,
    Denied,
    /// Approves this action AND toggles Bypass Action Permissions ON (`confirm_dialog_enabled = false`).
    BypassAll,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HitBtn {
    None,
    Allow,
    Deny,
    BypassAll,
}

impl ConfirmRequest {
    #[allow(dead_code)]
    pub fn format_body(&self) -> String {
        let mut s = format!(
            "Action: {}\nTarget: {}",
            self.action.trim(),
            if self.target.trim().is_empty() {
                "Active window"
            } else {
                self.target.trim()
            }
        );
        if !self.detail.trim().is_empty() {
            s.push_str("\nDetails: ");
            s.push_str(self.detail.trim());
        }
        s
    }
}

fn is_refusal(word: &str) -> bool {
    matches!(
        word,
        "no" | "nope" | "nah" | "deny" | "denied" | "cancel" | "stop" | "abort" | "reject" | "don't"
    )
}

/// Classifies a live spoken phrase heard while the confirmation card is active.
#[allow(dead_code)]
pub fn classify_voice_approval(transcript: &str) -> Option<ConfirmOutcome> {
    // Before the English words, because "Okay, jangan" is a refusal.
    if let Some(approved) = glide_core::indonesian::answer(transcript) {
        return Some(if approved { ConfirmOutcome::Approved } else { ConfirmOutcome::Denied });
    }
    // There is no Romanian phrase for turning confirmations off. That needs the button or the English one.
    if let Some(approved) = glide_core::romanian::answer(transcript) {
        return Some(if approved { ConfirmOutcome::Approved } else { ConfirmOutcome::Denied });
    }
    let norm: String = transcript
        .to_ascii_lowercase()
        .replace('’', "'")
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '\'' || c.is_whitespace() {
                c
            } else {
                ' '
            }
        })
        .collect();
    let clean = norm.split_whitespace().collect::<Vec<_>>().join(" ");
    if clean.is_empty() {
        return None;
    }

    // Words left once the bypass phrases are taken out. "Don't ask again" is a bypass phrase,
    // but the "don't" in "No, don't bypass" is a refusal.
    let mut rest = clean.clone();
    for phrase in [
        "bypass all",
        "always allow",
        "bypass permissions",
        "bypass action",
        "bypass",
        "stop asking",
        "don't ask again",
        "do not ask again",
    ] {
        rest = rest.replace(phrase, " ");
    }
    if rest != clean {
        let refused = rest.split_whitespace().any(|t| is_refusal(t) || matches!(t, "not" | "never" | "dont"));
        return Some(if refused { ConfirmOutcome::Denied } else { ConfirmOutcome::BypassAll });
    }

    let tokens: Vec<&str> = clean.split_whitespace().collect();
    let has_deny = tokens.iter().any(|t| is_refusal(t)) || clean.contains("do not")
        || clean.contains("never mind")
        || clean.contains("nevermind");
    if has_deny {
        return Some(ConfirmOutcome::Denied);
    }

    let has_allow = tokens.iter().any(|t| {
        matches!(
            *t,
            "yes" | "yeah" | "yep" | "yup" | "allow" | "approve" | "approved" | "confirm" | "confirmed" | "okay" | "ok" | "sure" | "continue"
        )
    }) || clean.contains("go ahead")
        || clean.contains("do it")
        || clean.contains("send it")
        || clean.contains("post it")
        || clean.contains("submit it");
    if has_allow {
        return Some(ConfirmOutcome::Approved);
    }
    None
}

/// The transcript grows while the person is still speaking, so "Da" may be the start of "Dar nu trimite".
/// A refusal counts at once. An approval counts once the words have stayed the same for a moment.
#[cfg_attr(not(any(windows, target_os = "linux")), allow(dead_code))]
#[derive(Default)]
struct SpokenAnswer {
    words: String,
    since: Option<Instant>,
}

#[cfg_attr(not(any(windows, target_os = "linux")), allow(dead_code))]
impl SpokenAnswer {
    /// Longer than the gap between two live updates on a laptop CPU.
    const SETTLED: Duration = Duration::from_millis(900);

    fn update(&mut self, heard: &str, now: Instant) -> Option<ConfirmOutcome> {
        // The final transcript often differs only in punctuation, which must not restart the wait.
        let words: String = heard.chars().filter(|c| c.is_alphanumeric()).flat_map(char::to_lowercase).collect();
        if words != self.words {
            self.words = words;
            self.since = Some(now);
        }
        let outcome = classify_voice_approval(heard)?;
        let settled = self.since.is_some_and(|t| now.duration_since(t) >= Self::SETTLED);
        (outcome == ConfirmOutcome::Denied || settled).then_some(outcome)
    }
}

#[cfg(windows)]
struct ActiveConfirm {
    req: ConfirmRequest,
    scale: f32,
    hover: HitBtn,
    outcome: Option<ConfirmOutcome>,
    voice_listening: bool,
    heard: String,
    answer: SpokenAnswer,
    voice: Option<VoiceEngine>,
    hub: Option<SteeringHub>,
}

#[cfg(windows)]
static CONFIRM_STATE: OnceLock<Mutex<Option<ActiveConfirm>>> = OnceLock::new();
#[cfg(windows)]
static CLASS_REGISTERED: OnceLock<bool> = OnceLock::new();

#[cfg(windows)]
fn state_slot() -> &'static Mutex<Option<ActiveConfirm>> {
    CONFIRM_STATE.get_or_init(|| Mutex::new(None))
}

#[allow(dead_code)]
struct ConfirmGuard {
    voice: Option<VoiceEngine>,
    started_mic_temporarily: bool,
}

impl Drop for ConfirmGuard {
    fn drop(&mut self) {
        set_confirm_dialog_hwnd(0);
        if let Some(ref v) = self.voice {
            v.set_confirm_intercept(false);
            if self.started_mic_temporarily {
                v.stop_listening();
            }
        }
        #[cfg(windows)]
        {
            *state_slot().lock() = None;
        }
    }
}

fn btn_rects() -> (
    (f32, f32, f32, f32),
    (f32, f32, f32, f32),
    (f32, f32, f32, f32),
) {
    // Logical coordinates inside (CARD_W x CARD_H)
    let by = CARD_H as f32 - 46.0;
    let bh = 30.0;
    let bypass = (18.0, by, 108.0, bh);
    let deny = (CARD_W as f32 - 186.0, by, 76.0, bh);
    let allow = (CARD_W as f32 - 100.0, by, 82.0, bh);
    (bypass, deny, allow)
}

#[allow(dead_code)]
fn hit_test(lx: f32, ly: f32) -> HitBtn {
    let (bypass, deny, allow) = btn_rects();
    let in_rect = |(x, y, w, h): (f32, f32, f32, f32)| lx >= x && lx <= x + w && ly >= y && ly <= y + h;
    if in_rect(allow) {
        HitBtn::Allow
    } else if in_rect(deny) {
        HitBtn::Deny
    } else if in_rect(bypass) {
        HitBtn::BypassAll
    } else {
        HitBtn::None
    }
}

#[allow(dead_code)]
fn rounded_rect(x: f32, y: f32, w: f32, h: f32, r: f32) -> Option<tiny_skia::Path> {
    let r = r.min(w * 0.5).min(h * 0.5).max(0.0);
    let k = r * 0.55228475;
    let mut pb = PathBuilder::new();
    pb.move_to(x + r, y);
    pb.line_to(x + w - r, y);
    pb.cubic_to(x + w - r + k, y, x + w, y + r - k, x + w, y + r);
    pb.line_to(x + w, y + h - r);
    pb.cubic_to(x + w, y + h - r + k, x + w - r + k, y + h, x + w - r, y + h);
    pb.line_to(x + r, y + h);
    pb.cubic_to(x + r - k, y + h, x, y + h - r + k, x, y + h - r);
    pb.line_to(x, y + r);
    pb.cubic_to(x, y + r - k, x + r - k, y, x + r, y);
    pb.close();
    pb.finish()
}

#[allow(dead_code)]
fn truncate_to_width(s: &str, max_px: f32, size: f32, font: Option<&fontdue::Font>) -> String {
    if measure_text(s, size, font) <= max_px {
        return s.to_string();
    }
    let mut out = String::new();
    for ch in s.chars() {
        let mut next = out.clone();
        next.push(ch);
        next.push('…');
        if measure_text(&next, size, font) > max_px {
            break;
        }
        out.push(ch);
    }
    out.push('…');
    out
}

/// Renders the dark monotone confirmation card into a premultiplied RGBA `Pixmap`
/// (shared by both the live layered Win32 popup and headless UI preview tests).
#[allow(dead_code)]
pub fn render_confirm_card_pixmap(
    req: &ConfirmRequest,
    scale: f32,
    hover: HitBtn,
    voice_listening: bool,
    heard: &str,
) -> Option<Pixmap> {
    let lw = CARD_W as f32;
    let lh = CARD_H as f32;
    let w = (lw * scale).round().max(1.0) as u32;
    let h = (lh * scale).round().max(1.0) as u32;
    let mut pm = Pixmap::new(w, h)?;
    let tr = Transform::from_scale(scale, scale);

    let mut paint = Paint::default();
    paint.anti_alias = true;

    // Obsidian monotone card body + crisp hairline border (no glow, no harsh warning colors)
    if let Some(body) = rounded_rect(1.0, 1.0, lw - 2.0, lh - 2.0, 16.0) {
        paint.set_color(Color::from_rgba8(11, 11, 13, 248));
        pm.fill_path(&body, &paint, FillRule::Winding, tr, None);

        paint.set_color(Color::from_rgba8(42, 42, 48, 255));
        let stroke = Stroke {
            width: 1.0,
            line_cap: LineCap::Round,
            line_join: LineJoin::Round,
            ..Stroke::default()
        };
        pm.stroke_path(&body, &paint, &stroke, tr, None);
    }

    let font_reg = inter(false);
    let font_bold = inter(true);

    // Subtle monochrome shield glyph
    let sx = 24.0;
    let sy = 25.0;
    let mut shield = PathBuilder::new();
    shield.move_to(sx, sy - 6.5);
    shield.line_to(sx + 5.5, sy - 4.2);
    shield.line_to(sx + 5.0, sy + 1.5);
    shield.line_to(sx, sy + 6.5);
    shield.line_to(sx - 5.0, sy + 1.5);
    shield.line_to(sx - 5.5, sy - 4.2);
    shield.close();
    if let Some(p) = shield.finish() {
        paint.set_color(Color::from_rgba8(228, 228, 232, 230));
        let st = Stroke { width: 1.35, line_join: LineJoin::Round, ..Stroke::default() };
        pm.stroke_path(&p, &paint, &st, tr, None);
    }

    // Title
    if let Some(fb) = font_bold {
        draw_text(
            &mut pm,
            fb,
            "Confirm action",
            14.0 * scale,
            (38.0 * scale).round() as i32,
            (29.5 * scale).round() as i32,
            (244, 244, 246),
        );
    }

    // Right-side monochrome voice hint pill
    let hint_text = if !heard.trim().is_empty() {
        truncate_to_width(&format!("Heard: \"{}\"", heard.trim()), 180.0 * scale, 10.5 * scale, font_reg)
    } else if voice_listening {
        "Say \"Yes\" or \"No\"".to_string()
    } else {
        "Y = Allow · Esc = Deny".to_string()
    };
    let hint_w = (measure_text(&hint_text, 10.5 * scale, font_reg) / scale + 16.0).min(196.0);
    let hint_x = lw - 16.0 - hint_w;
    if let Some(pill) = rounded_rect(hint_x, 14.0, hint_w, 21.0, 10.5) {
        paint.set_color(Color::from_rgba8(24, 24, 28, 255));
        pm.fill_path(&pill, &paint, FillRule::Winding, tr, None);
        paint.set_color(Color::from_rgba8(48, 48, 56, 255));
        pm.stroke_path(&pill, &paint, &Stroke { width: 0.9, ..Stroke::default() }, tr, None);
    }
    if let Some(fr) = font_reg {
        draw_text(
            &mut pm,
            fr,
            &hint_text,
            10.5 * scale,
            ((hint_x + 8.0) * scale).round() as i32,
            (28.0 * scale).round() as i32,
            if voice_listening { (212, 212, 220) } else { (148, 148, 158) },
        );
    }

    // Subtle divider line
    paint.set_color(Color::from_rgba8(32, 32, 38, 255));
    if let Some(div) = rounded_rect(16.0, 44.0, lw - 32.0, 1.0, 0.5) {
        pm.fill_path(&div, &paint, FillRule::Winding, tr, None);
    }

    // Action + Target lines
    let action_line = truncate_to_width(
        if req.action.trim().is_empty() { "Consequential action" } else { req.action.trim() },
        (lw - 36.0) * scale,
        13.2 * scale,
        font_bold,
    );
    let target_raw = if req.target.trim().is_empty() {
        "Active window".to_string()
    } else {
        req.target.trim().to_string()
    };
    let target_line = truncate_to_width(&target_raw, (lw - 36.0) * scale, 11.6 * scale, font_reg);

    if let Some(fb) = font_bold {
        draw_text(
            &mut pm,
            fb,
            &action_line,
            13.2 * scale,
            (18.0 * scale).round() as i32,
            (69.0 * scale).round() as i32,
            (238, 238, 242),
        );
    }
    if let Some(fr) = font_reg {
        draw_text(
            &mut pm,
            fr,
            &target_line,
            11.6 * scale,
            (18.0 * scale).round() as i32,
            (91.0 * scale).round() as i32,
            (146, 146, 156),
        );
    }

    // Buttons row: [Bypass all]               [Deny]  [Allow]
    let (bypass_r, deny_r, allow_r) = btn_rects();

    // Bypass all (muted ghost pill)
    if let Some(p) = rounded_rect(bypass_r.0, bypass_r.1, bypass_r.2, bypass_r.3, 9.0) {
        let bg = if hover == HitBtn::BypassAll {
            Color::from_rgba8(34, 34, 40, 255)
        } else {
            Color::from_rgba8(20, 20, 24, 255)
        };
        paint.set_color(bg);
        pm.fill_path(&p, &paint, FillRule::Winding, tr, None);
        paint.set_color(Color::from_rgba8(44, 44, 52, 255));
        pm.stroke_path(&p, &paint, &Stroke { width: 1.0, ..Stroke::default() }, tr, None);
    }
    if let Some(fr) = font_reg {
        let lbl = "Bypass all";
        let tw = measure_text(lbl, 11.5 * scale, Some(fr)) / scale;
        draw_text(
            &mut pm,
            fr,
            lbl,
            11.5 * scale,
            ((bypass_r.0 + (bypass_r.2 - tw) * 0.5) * scale).round() as i32,
            ((bypass_r.1 + 19.0) * scale).round() as i32,
            if hover == HitBtn::BypassAll { (236, 236, 240) } else { (152, 152, 162) },
        );
    }

    // Deny (monochrome secondary dark pill)
    if let Some(p) = rounded_rect(deny_r.0, deny_r.1, deny_r.2, deny_r.3, 9.0) {
        let bg = if hover == HitBtn::Deny {
            Color::from_rgba8(46, 46, 54, 255)
        } else {
            Color::from_rgba8(28, 28, 34, 255)
        };
        paint.set_color(bg);
        pm.fill_path(&p, &paint, FillRule::Winding, tr, None);
        paint.set_color(Color::from_rgba8(64, 64, 74, 255));
        pm.stroke_path(&p, &paint, &Stroke { width: 1.0, ..Stroke::default() }, tr, None);
    }
    if let Some(fb) = font_bold {
        let lbl = "Deny";
        let tw = measure_text(lbl, 12.0 * scale, Some(fb)) / scale;
        draw_text(
            &mut pm,
            fb,
            lbl,
            12.0 * scale,
            ((deny_r.0 + (deny_r.2 - tw) * 0.5) * scale).round() as i32,
            ((deny_r.1 + 19.5) * scale).round() as i32,
            (236, 236, 240),
        );
    }

    // Allow (high-contrast monochrome white pill with obsidian text)
    if let Some(p) = rounded_rect(allow_r.0, allow_r.1, allow_r.2, allow_r.3, 9.0) {
        let bg = if hover == HitBtn::Allow {
            Color::from_rgba8(255, 255, 255, 255)
        } else {
            Color::from_rgba8(236, 236, 240, 255)
        };
        paint.set_color(bg);
        pm.fill_path(&p, &paint, FillRule::Winding, tr, None);
    }
    if let Some(fb) = font_bold {
        let lbl = "Allow";
        let tw = measure_text(lbl, 12.0 * scale, Some(fb)) / scale;
        draw_text(
            &mut pm,
            fb,
            lbl,
            12.0 * scale,
            ((allow_r.0 + (allow_r.2 - tw) * 0.5) * scale).round() as i32,
            ((allow_r.1 + 19.5) * scale).round() as i32,
            (11, 11, 13),
        );
    }

    Some(pm)
}

#[cfg(windows)]
fn present_confirm_window(hwnd: HWND) {
    let guard = state_slot().lock();
    let Some(st) = guard.as_ref() else { return };
    let Some(pm) = render_confirm_card_pixmap(
        &st.req,
        st.scale,
        st.hover,
        st.voice_listening,
        &st.heard,
    ) else {
        return;
    };
    let w = pm.width() as i32;
    let h = pm.height() as i32;
    let screen_w = unsafe { GetSystemMetrics(SM_CXSCREEN) }.max(800);
    let left = (screen_w - w) / 2;
    let top = (78.0 * st.scale).round() as i32;
    drop(guard);

    unsafe {
        let hdc_mem = CreateCompatibleDC(None);
        if hdc_mem.is_invalid() {
            return;
        }
        let bmi = BITMAPINFO {
            bmiHeader: BITMAPINFOHEADER {
                biSize: std::mem::size_of::<BITMAPINFOHEADER>() as u32,
                biWidth: w,
                biHeight: -h,
                biPlanes: 1,
                biBitCount: 32,
                biCompression: BI_RGB.0,
                ..Default::default()
            },
            ..Default::default()
        };
        let mut bits: *mut core::ffi::c_void = std::ptr::null_mut();
        let Ok(hbmp) = CreateDIBSection(hdc_mem, &bmi, DIB_RGB_COLORS, &mut bits, None, 0) else {
            let _ = DeleteDC(hdc_mem);
            return;
        };
        if !bits.is_null() {
            let dst = std::slice::from_raw_parts_mut(bits as *mut u8, (w * h * 4) as usize);
            for (src, out) in pm.data().chunks_exact(4).zip(dst.chunks_exact_mut(4)) {
                out[0] = src[2]; // B
                out[1] = src[1]; // G
                out[2] = src[0]; // R
                out[3] = src[3]; // A
            }
        }
        let old = SelectObject(hdc_mem, hbmp);
        let pt_dst = POINT { x: left, y: top };
        let size = SIZE { cx: w, cy: h };
        let pt_src = POINT { x: 0, y: 0 };
        let blend = BLENDFUNCTION {
            BlendOp: AC_SRC_OVER as u8,
            BlendFlags: 0,
            SourceConstantAlpha: 255,
            AlphaFormat: AC_SRC_ALPHA as u8,
        };
        let _ = UpdateLayeredWindow(
            hwnd,
            None,
            Some(&pt_dst),
            Some(&size),
            hdc_mem,
            Some(&pt_src),
            COLORREF(0),
            Some(&blend),
            ULW_ALPHA,
        );
        let _ = SelectObject(hdc_mem, old);
        let _ = DeleteObject(hbmp);
        let _ = DeleteDC(hdc_mem);
    }
}

#[cfg(windows)]
unsafe extern "system" fn confirm_wnd_proc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    match msg {
        WM_MOUSEMOVE => {
            let x = (lparam.0 & 0xFFFF) as i16 as f32;
            let y = ((lparam.0 >> 16) & 0xFFFF) as i16 as f32;
            let changed = {
                let mut g = state_slot().lock();
                if let Some(st) = g.as_mut() {
                    let next = hit_test(x / st.scale, y / st.scale);
                    if next != st.hover {
                        st.hover = next;
                        true
                    } else {
                        false
                    }
                } else {
                    false
                }
            };
            if changed {
                present_confirm_window(hwnd);
            }
            LRESULT(0)
        }
        WM_SETCURSOR => {
            let is_btn = state_slot()
                .lock()
                .as_ref()
                .is_some_and(|st| st.hover != HitBtn::None);
            unsafe {
                let id = if is_btn { IDC_HAND } else { IDC_ARROW };
                if let Ok(cur) = LoadCursorW(None, id) {
                    SetCursor(cur);
                }
            }
            LRESULT(1)
        }
        WM_LBUTTONUP => {
            let x = (lparam.0 & 0xFFFF) as i16 as f32;
            let y = ((lparam.0 >> 16) & 0xFFFF) as i16 as f32;
            let picked = {
                let mut g = state_slot().lock();
                if let Some(st) = g.as_mut() {
                    let btn = hit_test(x / st.scale, y / st.scale);
                    let out = match btn {
                        HitBtn::Allow => Some(ConfirmOutcome::Approved),
                        HitBtn::Deny => Some(ConfirmOutcome::Denied),
                        HitBtn::BypassAll => Some(ConfirmOutcome::BypassAll),
                        HitBtn::None => None,
                    };
                    if out.is_some() {
                        st.outcome = out;
                    }
                    out
                } else {
                    None
                }
            };
            if picked.is_some() {
                unsafe {
                    let _ = DestroyWindow(hwnd);
                }
            }
            LRESULT(0)
        }
        WM_KEYDOWN => {
            let vk = wparam.0 as u32;
            let out = if vk == 'Y' as u32 {
                Some(ConfirmOutcome::Approved)
            } else if vk == 'N' as u32 || vk == VK_ESCAPE.0 as u32 {
                Some(ConfirmOutcome::Denied)
            } else {
                None
            };
            if let Some(dec) = out {
                if let Some(st) = state_slot().lock().as_mut() {
                    st.outcome = Some(dec);
                }
                unsafe {
                    let _ = DestroyWindow(hwnd);
                }
            }
            LRESULT(0)
        }
        WM_TIMER => {
            let mut should_close = false;
            let mut needs_redraw = false;

            // Global Esc cancels immediately even when unfocused
            let esc_down = unsafe { (GetAsyncKeyState(VK_ESCAPE.0 as i32) as u16) & 0x8000 != 0 };
            {
                let mut g = state_slot().lock();
                if let Some(st) = g.as_mut() {
                    if esc_down || st.hub.as_ref().is_some_and(|h| h.is_cancelled()) {
                        st.outcome = Some(ConfirmOutcome::Denied);
                        should_close = true;
                    } else if let Some(ref v) = st.voice {
                        let heard = v.confirm_transcript();
                        if heard != st.heard {
                            st.heard = heard.clone();
                            needs_redraw = true;
                        }
                        if let Some(dec) = st.answer.update(&heard, Instant::now()) {
                            st.outcome = Some(dec);
                            should_close = true;
                        }
                    }
                }
            }
            if should_close {
                unsafe {
                    let _ = DestroyWindow(hwnd);
                }
            } else if needs_redraw {
                present_confirm_window(hwnd);
            }
            LRESULT(0)
        }
        WM_DESTROY => {
            unsafe {
                let _ = KillTimer(hwnd, TIMER_POLL_ID);
                PostQuitMessage(0);
            }
            LRESULT(0)
        }
        _ => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
    }
}

/// Shows the sleek dark monotone confirmation popup (without voice/hub context, e.g. MCP/CLI).
pub fn request_human_confirmation(req: &ConfirmRequest) -> ConfirmOutcome {
    request_human_confirmation_live(req, None, None)
}

/// Return answers "Deny", so a key pressed as the dialog appears can't approve anything.
#[cfg(target_os = "macos")]
fn confirm_script(req: &ConfirmRequest) -> String {
    let body = req
        .format_body()
        .replace('\\', "\\\\")
        .replace('"', "\\\"")
        .replace('\n', "\\n");
    format!(
        "button returned of (display dialog \"{body}\" with title \"GLIDE — Confirm\" buttons {{\"Bypass all\", \"Deny\", \"Allow\"}} default button \"Deny\" cancel button \"Deny\")"
    )
}

/// Shows the confirmation prompt with live voice Yes/No approval, Stop/Esc cancellation,
/// and a 1-click "Bypass all" button.
#[cfg(target_os = "macos")]
pub fn request_human_confirmation_live(
    req: &ConfirmRequest,
    _voice: Option<VoiceEngine>,
    _hub: Option<SteeringHub>,
) -> ConfirmOutcome {
    let script = confirm_script(req);
    let out = std::process::Command::new("/usr/bin/osascript")
        .args(["-e", &script])
        .output();
    match out {
        Ok(o) if o.status.success() => {
            let txt = String::from_utf8_lossy(&o.stdout);
            if txt.contains("Bypass") {
                ConfirmOutcome::BypassAll
            } else if txt.contains("Allow") {
                ConfirmOutcome::Approved
            } else {
                ConfirmOutcome::Denied
            }
        }
        _ => ConfirmOutcome::Denied,
    }
}

/// Shows the sleek dark monotone confirmation popup with live voice Yes/No approval,
/// Stop/Esc cancellation, and a 1-click "Bypass all" button.
#[cfg(windows)]
pub fn request_human_confirmation_live(
    req: &ConfirmRequest,
    voice: Option<VoiceEngine>,
    hub: Option<SteeringHub>,
) -> ConfirmOutcome {
    let mut started_mic_temporarily = false;
    let voice_listening = if let Some(ref v) = voice {
        v.set_confirm_intercept(true);
        if v.is_listening() {
            true
        } else if v.ui_state().ready {
            v.start_listening();
            started_mic_temporarily = true;
            true
        } else {
            false
        }
    } else {
        false
    };

    let _guard = ConfirmGuard {
        voice: voice.clone(),
        started_mic_temporarily,
    };

    let class_name = w!("GLIDEDarkConfirmCard");
    unsafe {
        let hinst = GetModuleHandleW(None).unwrap_or_default();
        CLASS_REGISTERED.get_or_init(|| {
            let wc = WNDCLASSW {
                style: CS_HREDRAW | CS_VREDRAW,
                lpfnWndProc: Some(confirm_wnd_proc),
                hInstance: hinst.into(),
                lpszClassName: class_name,
                ..Default::default()
            };
            RegisterClassW(&wc) != 0
        });

        let hwnd = match CreateWindowExW(
            WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW,
            class_name,
            w!("GLIDE — Confirm"),
            WS_POPUP,
            0,
            0,
            CARD_W,
            CARD_H,
            None,
            None,
            hinst,
            None,
        ) {
            Ok(h) if !h.0.is_null() => h,
            _ => return ConfirmOutcome::Denied,
        };

        set_confirm_dialog_hwnd(hwnd.0 as isize);

        let dpi = windows::Win32::UI::HiDpi::GetDpiForWindow(hwnd) as f32 / 96.0;
        let scale = dpi.clamp(1.0, 2.5);
        *state_slot().lock() = Some(ActiveConfirm {
            req: req.clone(),
            scale,
            hover: HitBtn::None,
            outcome: None,
            voice_listening,
            heard: String::new(),
            answer: SpokenAnswer::default(),
            voice,
            hub,
        });

        present_confirm_window(hwnd);
        let _ = ShowWindow(hwnd, SW_SHOWNOACTIVATE);
        let _ = SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOACTIVATE | SWP_SHOWWINDOW | windows::Win32::UI::WindowsAndMessaging::SWP_NOMOVE
                | windows::Win32::UI::WindowsAndMessaging::SWP_NOSIZE,
        );
        let _ = SetTimer(hwnd, TIMER_POLL_ID, 35, None);

        let mut msg = MSG::default();
        while GetMessageW(&mut msg, None, 0, 0).as_bool() {
            let _ = TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }

    state_slot()
        .lock()
        .as_ref()
        .and_then(|st| st.outcome)
        .unwrap_or(ConfirmOutcome::Denied)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn voice_yes_no_and_bypass_phrases_classify_accurately() {
        for yes in ["Yes", "yeah go ahead", "allow it", "approve", "send it", "okay"] {
            assert_eq!(classify_voice_approval(yes), Some(ConfirmOutcome::Approved), "{yes}");
        }
        for no in ["No", "nope", "cancel", "deny", "stop", "don't do it", "never mind"] {
            assert_eq!(classify_voice_approval(no), Some(ConfirmOutcome::Denied), "{no}");
        }
        for bypass in ["bypass all", "always allow", "stop asking", "bypass permissions"] {
            assert_eq!(classify_voice_approval(bypass), Some(ConfirmOutcome::BypassAll), "{bypass}");
        }
        assert_eq!(classify_voice_approval("um let me see"), None);
    }

    #[test]
    fn a_refusal_wins_over_a_bypass_phrase() {
        for no in [
            "No, don't bypass", "Don't bypass all", "Do not bypass permissions", "Never bypass", "Bypass? No!",
            "Don't always allow", "No, don’t always allow it", "Don't stop asking",
        ] {
            assert_eq!(classify_voice_approval(no), Some(ConfirmOutcome::Denied), "{no}");
        }
        // These contain "stop" or "don't" themselves, which is not a refusal.
        for bypass in [
            "Stop asking", "Don't ask again", "Do not ask again", "Yes, don't ask again",
            "Always allow, don't ask again", "Bypass all and stop asking",
        ] {
            assert_eq!(classify_voice_approval(bypass), Some(ConfirmOutcome::BypassAll), "{bypass}");
        }
    }

    #[test]
    fn indonesian_refusals_win_over_an_english_yes() {
        for no in ["Okay, jangan", "Tidak ok", "Jangan confirm", "Jangan"] {
            assert_eq!(classify_voice_approval(no), Some(ConfirmOutcome::Denied), "{no}");
        }
        assert_eq!(classify_voice_approval("Ya, lanjutkan"), Some(ConfirmOutcome::Approved));
        assert_eq!(classify_voice_approval("Itu apa ya?"), None);
    }

    #[test]
    fn romanian_refusals_win_and_only_a_clear_yes_approves() {
        for no in [
            "Nu", "Nu, mersi", "Okay, nu", "Da, nu trimite", "Anulează", "Oprește", "Nu mă mai întreba",
            // How Parakeet Ultra writes a lone "Nu", "Stai" or "Oprește".
            "No.", "Non.", "Ну.", "Стай.", "Стоп.", "Obrešte.",
        ] {
            assert_eq!(classify_voice_approval(no), Some(ConfirmOutcome::Denied), "{no}");
        }
        for yes in ["Da", "Да.", "Da, te rog", "Da, trimite-l", "Sigur", "De acord"] {
            assert_eq!(classify_voice_approval(yes), Some(ConfirmOutcome::Approved), "{yes}");
        }
        for unclear in ["Da ce face asta?", "Trimite un mesaj", "Ce este asta"] {
            assert_eq!(classify_voice_approval(unclear), None, "{unclear}");
        }
    }

    #[test]
    fn a_spoken_yes_waits_for_the_rest_of_the_sentence() {
        let start = Instant::now();
        let at = |ms| start + Duration::from_millis(ms);

        let mut answer = SpokenAnswer::default();
        assert_eq!(answer.update("", at(0)), None);
        assert_eq!(answer.update("Да", at(500)), None);
        assert_eq!(answer.update("Dar nu", at(950)), Some(ConfirmOutcome::Denied), "a refusal counts at once");

        let mut answer = SpokenAnswer::default();
        assert_eq!(answer.update("Da", at(500)), None);
        assert_eq!(answer.update("Da ce face", at(950)), None);
        assert_eq!(answer.update("Da ce face", at(5_000)), None, "a question is not an approval");

        let mut answer = SpokenAnswer::default();
        assert_eq!(answer.update("Da", at(500)), None);
        assert_eq!(answer.update("Da.", at(1_300)), None);
        assert_eq!(answer.update("Da.", at(1_400)), Some(ConfirmOutcome::Approved), "punctuation does not restart the wait");

        let mut answer = SpokenAnswer::default();
        assert_eq!(answer.update("always allow", at(0)), None);
        assert_eq!(answer.update("always allow", at(900)), Some(ConfirmOutcome::BypassAll));
    }

    #[cfg(target_os = "macos")]
    #[test]
    fn return_denies_in_the_mac_dialog() {
        let script = confirm_script(&ConfirmRequest {
            action: "Clicking \"Delete\"".into(),
            target: String::new(),
            detail: String::new(),
        });
        assert!(script.contains(r#"default button "Deny""#), "{script}");
        assert!(script.contains(r#"Clicking \"Delete\""#), "{script}");
    }

    #[test]
    fn renders_dark_monotone_confirm_card_and_clears_hwnd_guard() {
        let req = ConfirmRequest {
            action: "Clicking \"Comment\"".into(),
            target: "Avengers: Doomsday — YouTube".into(),
            detail: "".into(),
        };
        let pm = render_confirm_card_pixmap(&req, 1.5, HitBtn::Allow, true, "").unwrap();
        assert_eq!(pm.width(), (CARD_W as f32 * 1.5).round() as u32);
        assert_eq!(pm.height(), (CARD_H as f32 * 1.5).round() as u32);

        set_confirm_dialog_hwnd(0x7777);
        {
            let _guard = ConfirmGuard {
                voice: None,
                started_mic_temporarily: false,
            };
            assert_eq!(glide_cursor::confirm_dialog_hwnd(), 0x7777);
        }
        assert_eq!(glide_cursor::confirm_dialog_hwnd(), 0);
    }
}

#[cfg(target_os = "linux")]
pub fn request_human_confirmation_live(
    req: &ConfirmRequest,
    voice: Option<VoiceEngine>,
    hub: Option<SteeringHub>,
) -> ConfirmOutcome {
    use std::{io::Write, process::Stdio};
    let mut started_mic_temporarily = false;
    if let Some(v) = &voice {
        v.set_confirm_intercept(true);
        if !v.is_listening() && v.ui_state().ready {
            v.start_listening();
            started_mic_temporarily = true;
        }
    }
    let _guard = ConfirmGuard {
        voice: voice.clone(),
        started_mic_temporarily,
    };
    let request = || -> anyhow::Result<i32> {
        let mut child = glide_core::linux::python(
            r#"
import gi, sys
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
dialog = Gtk.MessageDialog(message_type=Gtk.MessageType.QUESTION, text="GLIDE — Confirm")
dialog.set_title("GLIDE — Confirm")
dialog.format_secondary_text(sys.stdin.read())
dialog.add_button("Bypass all", 12)
dialog.add_button("Deny", 10)
dialog.add_button("Allow", 11)
dialog.set_default_response(10)
dialog.set_keep_above(True)
answer = dialog.run()
sys.exit(answer if answer in (11, 12) else 10)
"#,
        )
        .stdin(Stdio::piped())
        .spawn()?;
        child
            .stdin
            .take()
            .unwrap()
            .write_all(req.format_body().as_bytes())?;
        let mut answer = SpokenAnswer::default();
        loop {
            if hub.as_ref().is_some_and(|h| h.is_cancelled()) {
                let _ = child.kill();
                let _ = child.wait();
                return Ok(10);
            }
            if let Some(choice) = voice
                .as_ref()
                .and_then(|v| answer.update(&v.confirm_transcript(), Instant::now()))
            {
                let _ = child.kill();
                let _ = child.wait();
                return Ok(match choice {
                    ConfirmOutcome::Approved => 11,
                    ConfirmOutcome::BypassAll => 12,
                    _ => 10,
                });
            }
            if let Some(status) = child.try_wait()? {
                return Ok(status.code().unwrap_or(10));
            }
            std::thread::sleep(std::time::Duration::from_millis(40));
        }
    };
    glide_cursor::set_confirm_dialog_hwnd(-1);
    let response = request();
    match response {
        Ok(11) => ConfirmOutcome::Approved,
        Ok(12) => ConfirmOutcome::BypassAll,
        _ => ConfirmOutcome::Denied,
    }
}
