//! Inter is shipped with the app so native overlays and the Rune UI share metrics.
//! When text contains scripts missing from Inter (such as Arabic), we fall back to a system font
//! and apply contextual shaping + visual BiDi ordering for `fontdue`'s glyph-by-glyph rasterizer.
use fontdue::{Font, FontSettings};
use std::borrow::Cow;
use std::sync::OnceLock;
use tiny_skia::Pixmap;

pub const TRACKING: f32 = -0.06;

pub fn inter(semibold: bool) -> Option<&'static Font> {
    static REGULAR: OnceLock<Option<Font>> = OnceLock::new();
    static SEMIBOLD: OnceLock<Option<Font>> = OnceLock::new();
    let (slot, bytes): (_, &[u8]) = if semibold {
        (
            &SEMIBOLD,
            include_bytes!("../../../assets/fonts/Inter-SemiBold.ttf"),
        )
    } else {
        (
            &REGULAR,
            include_bytes!("../../../assets/fonts/Inter-Regular.ttf"),
        )
    };
    slot.get_or_init(|| Font::from_bytes(bytes, FontSettings::default()).ok())
        .as_ref()
}

/// System fallback font for Korean / CJK scripts missing from Inter.
fn cjk_fallback(semibold: bool) -> Option<&'static Font> {
    static REGULAR: OnceLock<Option<Font>> = OnceLock::new();
    static SEMIBOLD: OnceLock<Option<Font>> = OnceLock::new();
    let slot = if semibold { &SEMIBOLD } else { &REGULAR };
    slot.get_or_init(|| {
        #[cfg(target_os = "macos")]
        let candidates: &[(&str, u32)] = &[
            (
                "/System/Library/Fonts/AppleSDGothicNeo.ttc",
                if semibold { 4 } else { 0 },
            ),
            ("/System/Library/Fonts/Supplemental/AppleGothic.ttf", 0),
            ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", 0),
            ("/Library/Fonts/Arial Unicode.ttf", 0),
        ];
        #[cfg(windows)]
        let candidates: &[(&str, u32)] = &[
            (
                if semibold {
                    r"C:\Windows\Fonts\malgunbd.ttf"
                } else {
                    r"C:\Windows\Fonts\malgun.ttf"
                },
                0,
            ),
            (r"C:\Windows\Fonts\malgun.ttf", 0),
            (r"C:\Windows\Fonts\msyh.ttc", 0),
        ];
        #[cfg(not(any(target_os = "macos", windows)))]
        let candidates: &[(&str, u32)] = &[
            ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
            ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", 0),
            ("/usr/share/fonts/truetype/noto/NotoSansKR-Regular.otf", 0),
        ];

        for &(path, collection_index) in candidates {
            let Ok(bytes) = std::fs::read(path) else {
                continue;
            };
            let settings = FontSettings {
                collection_index,
                ..FontSettings::default()
            };
            let Ok(font) = Font::from_bytes(bytes, settings) else {
                continue;
            };
            if font.lookup_glyph_index('한') != 0 && font.lookup_glyph_index('글') != 0 {
                return Some(font);
            }
        }
        None
    })
    .as_ref()
}

/// System fallback font that maps Arabic Presentation Forms-B (`U+FE70..U+FEFF`).
fn arabic_fallback() -> Option<&'static Font> {
    static FALLBACK: OnceLock<Option<Font>> = OnceLock::new();
    FALLBACK
        .get_or_init(|| {
            #[cfg(target_os = "macos")]
            let candidates = [
                "/System/Library/Fonts/Supplemental/Arial.ttf",
                "/System/Library/Fonts/Supplemental/Tahoma.ttf",
                "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
                "/Library/Fonts/Arial Unicode.ttf",
            ];
            #[cfg(windows)]
            let candidates = [
                r"C:\Windows\Fonts\segoeui.ttf",
                r"C:\Windows\Fonts\arial.ttf",
                r"C:\Windows\Fonts\tahoma.ttf",
            ];
            #[cfg(not(any(target_os = "macos", windows)))]
            let candidates = [
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                "/usr/share/fonts/TTF/DejaVuSans.ttf",
            ];

            for path in candidates {
                let Ok(bytes) = std::fs::read(path) else {
                    continue;
                };
                let Ok(font) = Font::from_bytes(bytes, FontSettings::default()) else {
                    continue;
                };
                if font.lookup_glyph_index('\u{FE8E}') != 0
                    && font.lookup_glyph_index('\u{FEFC}') != 0
                {
                    return Some(font);
                }
            }
            None
        })
        .as_ref()
}

fn is_arabic_base(c: char) -> bool {
    matches!(c, '\u{0600}'..='\u{06FF}')
}

fn is_arabic_presentation(c: char) -> bool {
    matches!(c, '\u{FB50}'..='\u{FDFF}' | '\u{FE70}'..='\u{FEFF}')
}

fn is_arabic_mark(c: char) -> bool {
    matches!(c, '\u{064B}'..='\u{065F}' | '\u{0670}')
}

fn is_rtl_char(c: char) -> bool {
    is_arabic_base(c) || is_arabic_presentation(c)
}

/// `(isolated, final, initial, medial)` Unicode Presentation Forms-B for Arabic letters.
/// A `0` entry means the letter does not join on the left.
fn arabic_forms(c: char) -> Option<(u32, u32, u32, u32)> {
    Some(match c {
        'ء' => (0xFE80, 0, 0, 0),
        'آ' => (0xFE81, 0xFE82, 0, 0),
        'أ' => (0xFE83, 0xFE84, 0, 0),
        'ؤ' => (0xFE85, 0xFE86, 0, 0),
        'إ' => (0xFE87, 0xFE88, 0, 0),
        'ئ' => (0xFE89, 0xFE8A, 0xFE8B, 0xFE8C),
        'ا' => (0xFE8D, 0xFE8E, 0, 0),
        'ب' => (0xFE8F, 0xFE90, 0xFE91, 0xFE92),
        'ة' => (0xFE93, 0xFE94, 0, 0),
        'ت' => (0xFE95, 0xFE96, 0xFE97, 0xFE98),
        'ث' => (0xFE99, 0xFE9A, 0xFE9B, 0xFE9C),
        'ج' => (0xFE9D, 0xFE9E, 0xFE9F, 0xFEA0),
        'ح' => (0xFEA1, 0xFEA2, 0xFEA3, 0xFEA4),
        'خ' => (0xFEA5, 0xFEA6, 0xFEA7, 0xFEA8),
        'د' => (0xFEA9, 0xFEAA, 0, 0),
        'ذ' => (0xFEAB, 0xFEAC, 0, 0),
        'ر' => (0xFEAD, 0xFEAE, 0, 0),
        'ز' => (0xFEAF, 0xFEB0, 0, 0),
        'س' => (0xFEB1, 0xFEB2, 0xFEB3, 0xFEB4),
        'ش' => (0xFEB5, 0xFEB6, 0xFEB7, 0xFEB8),
        'ص' => (0xFEB9, 0xFEBA, 0xFEBB, 0xFEBC),
        'ض' => (0xFEBD, 0xFEBE, 0xFEBF, 0xFEC0),
        'ط' => (0xFEC1, 0xFEC2, 0xFEC3, 0xFEC4),
        'ظ' => (0xFEC5, 0xFEC6, 0xFEC7, 0xFEC8),
        'ع' => (0xFEC9, 0xFECA, 0xFECB, 0xFECC),
        'غ' => (0xFECD, 0xFECE, 0xFECF, 0xFED0),
        'ـ' => (0x0640, 0x0640, 0x0640, 0x0640),
        'ف' => (0xFED1, 0xFED2, 0xFED3, 0xFED4),
        'ق' => (0xFED5, 0xFED6, 0xFED7, 0xFED8),
        'ك' => (0xFED9, 0xFEDA, 0xFEDB, 0xFEDC),
        'ل' => (0xFEDD, 0xFEDE, 0xFEDF, 0xFEE0),
        'م' => (0xFEE1, 0xFEE2, 0xFEE3, 0xFEE4),
        'ن' => (0xFEE5, 0xFEE6, 0xFEE7, 0xFEE8),
        'ه' => (0xFEE9, 0xFEEA, 0xFEEB, 0xFEEC),
        'و' => (0xFEED, 0xFEEE, 0, 0),
        'ى' => (0xFEEF, 0xFEF0, 0, 0),
        'ي' => (0xFEF1, 0xFEF2, 0xFEF3, 0xFEF4),
        _ => return None,
    })
}

fn lam_alef(alef: char) -> Option<(u32, u32)> {
    Some(match alef {
        'آ' => (0xFEF5, 0xFEF6),
        'أ' => (0xFEF7, 0xFEF8),
        'إ' => (0xFEF9, 0xFEFA),
        'ا' => (0xFEFB, 0xFEFC),
        _ => return None,
    })
}

fn joins_left(c: char) -> bool {
    arabic_forms(c).is_some_and(|(_, _, init, _)| init != 0)
}

fn joins_right(c: char) -> bool {
    arabic_forms(c).is_some_and(|(_, fin, _, _)| fin != 0)
}

/// Applies contextual Arabic shaping (including Lam-Alef ligatures) and visual BiDi reordering
/// for single-line rendering. Returns `Cow::Borrowed` untouched when no Arabic is present.
pub fn shape_visual(text: &str) -> Cow<'_, str> {
    if !text.chars().any(is_arabic_base) {
        return Cow::Borrowed(text);
    }

    // 1. Strip combining tashkeel marks (fontdue advances every char instead of zero-width marks)
    // and apply contextual joining + Lam-Alef ligatures.
    let base: Vec<char> = text.chars().filter(|&c| !is_arabic_mark(c)).collect();
    let mut shaped = Vec::with_capacity(base.len());
    let mut i = 0;
    while i < base.len() {
        let ch = base[i];
        let prev_joins = i > 0 && joins_left(base[i - 1]);
        if ch == 'ل' && i + 1 < base.len() {
            if let Some((iso, fin)) = lam_alef(base[i + 1]) {
                let code = if prev_joins { fin } else { iso };
                if let Some(lig) = char::from_u32(code) {
                    shaped.push(lig);
                    i += 2;
                    continue;
                }
            }
        }
        if let Some((iso, fin, init, med)) = arabic_forms(ch) {
            let next_joins = i + 1 < base.len() && joins_right(base[i + 1]);
            let code = match (prev_joins && fin != 0, next_joins && init != 0) {
                (true, true) if med != 0 => med,
                (true, _) => fin,
                (false, true) => init,
                (false, false) => iso,
            };
            shaped.push(char::from_u32(code).unwrap_or(ch));
        } else {
            shaped.push(ch);
        }
        i += 1;
    }

    // 2. Visual BiDi reordering for mixed RTL/LTR lines.
    #[derive(Clone, Copy, PartialEq, Eq)]
    enum Dir {
        Rtl,
        Ltr,
        Neutral,
    }
    let char_dir = |c: char| -> Dir {
        if is_rtl_char(c) {
            Dir::Rtl
        } else if c.is_alphanumeric() {
            Dir::Ltr
        } else {
            Dir::Neutral
        }
    };
    let base_rtl = shaped
        .iter()
        .copied()
        .map(char_dir)
        .find(|&d| d != Dir::Neutral)
        .is_none_or(|d| d == Dir::Rtl);

    let mut dirs: Vec<Dir> = shaped.iter().copied().map(char_dir).collect();
    // Resolve neutral characters (spaces, punctuation) between identical directions, else base dir.
    for idx in 0..dirs.len() {
        if dirs[idx] != Dir::Neutral {
            continue;
        }
        let left = dirs[..idx].iter().rev().copied().find(|&d| d != Dir::Neutral);
        let right = dirs[idx + 1..].iter().copied().find(|&d| d != Dir::Neutral);
        dirs[idx] = match (left, right) {
            (Some(l), Some(r)) if l == r => l,
            (Some(Dir::Ltr), None) if !base_rtl => Dir::Ltr,
            _ if base_rtl => Dir::Rtl,
            _ => Dir::Ltr,
        };
    }

    let mirror = |c: char| match c {
        '(' => ')',
        ')' => '(',
        '[' => ']',
        ']' => '[',
        '{' => '}',
        '}' => '{',
        '«' => '»',
        '»' => '«',
        _ => c,
    };

    let mut runs: Vec<(Dir, String)> = Vec::new();
    let mut start = 0;
    while start < shaped.len() {
        let dir = dirs[start];
        let mut end = start + 1;
        while end < shaped.len() && dirs[end] == dir {
            end += 1;
        }
        let s: String = if dir == Dir::Rtl {
            shaped[start..end].iter().rev().map(|&c| mirror(c)).collect()
        } else {
            shaped[start..end].iter().collect()
        };
        runs.push((dir, s));
        start = end;
    }

    if base_rtl {
        runs.reverse();
    }

    let mut visual = String::with_capacity(text.len());
    for (_, run) in runs {
        visual.push_str(&run);
    }
    Cow::Owned(visual)
}

fn face_for<'a>(primary: &'a Font, ch: char) -> (&'a Font, bool) {
    if primary.lookup_glyph_index(ch) != 0 {
        return (primary, false);
    }
    let semibold = inter(true).is_some_and(|b| std::ptr::eq(primary, b));
    if is_rtl_char(ch) {
        if let Some(fb) = arabic_fallback() {
            if fb.lookup_glyph_index(ch) != 0 {
                return (fb, true);
            }
        }
        if let Some(fb) = cjk_fallback(semibold) {
            if fb.lookup_glyph_index(ch) != 0 {
                return (fb, true);
            }
        }
    } else {
        if let Some(fb) = cjk_fallback(semibold) {
            if fb.lookup_glyph_index(ch) != 0 {
                return (fb, true);
            }
        }
        if let Some(fb) = arabic_fallback() {
            if fb.lookup_glyph_index(ch) != 0 {
                return (fb, true);
            }
        }
    }
    (primary, false)
}

pub fn advance(width: f32, size: f32) -> f32 {
    (width + size * TRACKING).max(0.)
}

pub fn char_advance(primary: &Font, ch: char, px: f32) -> f32 {
    let (face, fallback) = face_for(primary, ch);
    let w = face.metrics(ch, px).advance_width;
    if fallback || is_rtl_char(ch) {
        w.max(0.)
    } else {
        advance(w, px)
    }
}

pub fn measure_text(text: &str, px: f32, font: Option<&Font>) -> f32 {
    let shaped = shape_visual(text);
    let Some(f) = font else {
        return shaped.chars().count() as f32 * px * 0.55;
    };
    shaped.chars().map(|c| char_advance(f, c, px)).sum()
}

pub fn fit(text: &str, px: f32, font: Option<&Font>, limit: f32) -> String {
    let text = text.trim();
    if measure_text(text, px, font) <= limit {
        return text.into();
    }
    let ellipsis = measure_text("…", px, font);
    let mut last_fit = 0;
    for (i, ch) in text.char_indices() {
        let next = i + ch.len_utf8();
        if measure_text(&text[..next], px, font) + ellipsis > limit {
            return format!("{}…", text[..last_fit].trim_end());
        }
        last_fit = next;
    }
    text.into()
}

pub fn draw_text(
    pixmap: &mut Pixmap,
    font: &Font,
    text: &str,
    px: f32,
    start_x: i32,
    baseline_y: i32,
    rgb: (u8, u8, u8),
) {
    let w = pixmap.width() as i32;
    let h = pixmap.height() as i32;
    let data = pixmap.data_mut();
    let mut pen_x = start_x as f32;
    let visual = shape_visual(text);

    for ch in visual.chars() {
        let (face, fallback) = face_for(font, ch);
        let (metrics, bitmap) = face.rasterize(ch, px);
        let gx0 = pen_x.round() as i32 + metrics.xmin;
        let gy0 = baseline_y - metrics.height as i32 - metrics.ymin;

        for row in 0..metrics.height {
            let dy = gy0 + row as i32;
            if dy < 0 || dy >= h {
                continue;
            }
            for col in 0..metrics.width {
                let dx = gx0 + col as i32;
                if dx < 0 || dx >= w {
                    continue;
                }
                let cov = bitmap[row * metrics.width + col];
                if cov == 0 {
                    continue;
                }
                let idx = ((dy * w + dx) * 4) as usize;
                let sa = cov as f32 / 255.0;
                let inv = 1.0 - sa;
                data[idx] = (rgb.0 as f32 * sa + data[idx] as f32 * inv).min(255.0) as u8;
                data[idx + 1] = (rgb.1 as f32 * sa + data[idx + 1] as f32 * inv).min(255.0) as u8;
                data[idx + 2] = (rgb.2 as f32 * sa + data[idx + 2] as f32 * inv).min(255.0) as u8;
                data[idx + 3] = (sa * 255.0 + data[idx + 3] as f32 * inv).min(255.0) as u8;
            }
        }
        pen_x += if fallback || is_rtl_char(ch) {
            metrics.advance_width.max(0.)
        } else {
            advance(metrics.advance_width, px)
        };
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn bundled_faces_and_tracked_truncation() {
        for bold in [false, true] {
            let font = inter(bold).unwrap();
            let line = fit("Résumé — detailed project notes.pdf", 14., Some(font), 110.);
            assert!(line.ends_with('…'));
            assert!(measure_text(&line, 14., Some(font)) <= 110.);
            assert_eq!(advance(10., 20.), 8.8);
        }
    }

    #[test]
    fn shapes_arabic_ligatures_and_preserves_inline_english() {
        assert!(matches!(shape_visual("Open GitHub"), Cow::Borrowed(_)));
        // "لا" joins into Lam-Alef isolated ligature U+FEFB
        assert_eq!(shape_visual("لا").as_ref(), "\u{FEFB}");
        // Mixed Arabic + English keeps English run intact left-to-right
        let mixed = shape_visual("افتح GitHub الآن");
        assert!(mixed.contains("GitHub"), "expected intact LTR run in {mixed:?}");
        assert!(mixed.chars().any(is_arabic_presentation));
        // On macOS/Windows system fallback font resolves Arabic glyphs instead of .notdef
        if let Some(fb) = arabic_fallback() {
            assert_ne!(fb.lookup_glyph_index('\u{FEFB}'), 0);
        }
    }

    #[cfg(any(target_os = "macos", windows))]
    #[test]
    fn renders_korean_hangul_via_system_fallback() {
        for bold in [false, true] {
            let primary = inter(bold).unwrap();
            let (face, used_fb) = face_for(primary, '한');
            assert!(used_fb, "Korean should resolve via system CJK fallback font");
            assert_ne!(face.lookup_glyph_index('한'), 0);
            let (metrics, bitmap) = face.rasterize('한', 24.0);
            assert!(metrics.width > 0 && metrics.height > 0);
            assert!(bitmap.iter().any(|&b| b > 128));
        }
        let mut pixmap = Pixmap::new(500, 60).unwrap();
        draw_text(
            &mut pixmap,
            inter(false).unwrap(),
            "계산기를 열어주세요. Open Calculator.",
            20.0,
            12,
            38,
            (240, 240, 245),
        );
        assert!(pixmap.pixels().iter().any(|p| p.alpha() > 200));
    }
}

/// Text for any background: a contrasting outline keeps it readable without a box behind it.
/// Position and size are in points.
#[cfg(unix)]
#[allow(clippy::too_many_arguments)]
pub(crate) fn draw_outlined(pixmap: &mut Pixmap, font: &Font, text: &str, px: f32, scale: f32, x: f32, baseline: f32, face: (u8, u8, u8), edge: (u8, u8, u8)) {
    let (x, y) = ((x * scale) as i32, (baseline * scale) as i32);
    let radius = (1.6 * scale).round() as i32;
    for dy in -radius..=radius {
        for dx in -radius..=radius {
            if (dx, dy) != (0, 0) && dx * dx + dy * dy <= radius * radius + 1 {
                draw_text(pixmap, font, text, px * scale, x + dx, y + dy, edge);
            }
        }
    }
    draw_text(pixmap, font, text, px * scale, x, y, face);
}

#[cfg(unix)]
#[test]
fn outlined_text_has_a_light_face_and_dark_edge_but_no_box() {
    let mut pixmap = Pixmap::new(200, 60).unwrap();
    draw_outlined(&mut pixmap, inter(true).unwrap(), "Save", 15., 2., 10., 20., (255, 255, 255), (14, 14, 16));
    let pixels = pixmap.pixels();
    assert!(pixels.iter().any(|p| p.alpha() == 255 && p.red() > 240));
    assert!(pixels.iter().any(|p| p.alpha() == 255 && p.red() < 30));
    let clear = pixels.iter().filter(|p| p.alpha() == 0).count();
    assert!(clear * 2 > pixels.len(), "only the letters should be drawn");
}
