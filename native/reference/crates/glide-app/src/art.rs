//! Original, cached Rune artwork. Only the reveal and layout animate.
use rune::{El, Pixels, el};
use std::sync::OnceLock;
use tiny_skia::{Color, Paint, PathBuilder, Pixmap, Stroke, Transform, GradientStop, Point, LinearGradient, SpreadMode};

fn pixels(canvas: Pixmap) -> Pixels {
    let rgba = canvas.pixels().iter().flat_map(|p| {
        let c = p.demultiply();
        [c.red(), c.green(), c.blue(), c.alpha()]
    }).collect();
    Pixels::from_rgba(canvas.width(), canvas.height(), rgba)
}

pub fn light(width: f32, reveal: f32) -> El {
    static LIGHT: OnceLock<Pixels> = OnceLock::new();
    let picture = LIGHT.get_or_init(|| {
        let mut frame = Pixmap::new(1400, 400).unwrap();
        let mut pen = Paint::default();
        for i in 0..56 {
            let u = i as f32 / 55.;
            let mut path = PathBuilder::new();
            path.move_to(0., 220.);
            path.cubic_to(280., 130. + 175.*u, 415., 490. - 510.*u, 667., 224. - 45.*u);
            path.cubic_to(970., -105. + 478.*u, 1050., 337. - 144.*u, 1400., 182.);
            let alpha = (35. + 132. * (u * std::f32::consts::PI).sin().powi(3)) as u8;
            let stops = [(0., 201, 127, 253, 0), (0.23, 169, 115, 251, alpha),
                (0.44, 255, 157, 197, alpha), (0.54, 255, 205, 146, alpha),
                (0.68, 241, 140, 193, alpha), (0.83, 120, 231, 206, alpha), (1., 120, 234, 212, 0)];
            pen.shader = LinearGradient::new(Point::from_xy(0., 0.), Point::from_xy(1400., 0.),
                stops.map(|(t,r,g,b,a)| GradientStop::new(t,Color::from_rgba8(r,g,b,a))).to_vec(),
                SpreadMode::Pad, Transform::identity()).unwrap();
            let path = path.finish().unwrap();
            frame.stroke_path(&path, &pen, &Stroke {width: 1.35, ..Stroke::default()}, Transform::identity(), None);
        }
        // Place the supplied cursor on a soft dark core in the ribbon.
        for radius in (35..165).rev().step_by(3) {
            pen.set_color(Color::from_rgba8(10,10,11,20));
            frame.fill_path(&PathBuilder::from_circle(700.,200.,radius as f32).unwrap(), &pen,
                tiny_skia::FillRule::Winding, Transform::identity(),None);
        }
        let mark = Pixmap::decode_png(include_bytes!("../../../assets/cursor.png")).unwrap();
        frame.draw_pixmap(0,0,mark.as_ref(),&tiny_skia::PixmapPaint {
            quality: tiny_skia::FilterQuality::Bicubic,..Default::default()
        },Transform::from_row(1.6,0.,0.,1.6,640.,132.),None);
        pixels(frame)
    });
    el().size(width * (0.6 + 0.4 * reveal), width / 3.5).pixels(picture).opacity(reveal)
}

pub fn signature(t: f32) -> El {
    static LETTERS: OnceLock<Pixels> = OnceLock::new();
    let letters = LETTERS.get_or_init(|| {
        let font = glide_cursor::typography::inter(false);
        let mut canvas = Pixmap::new(960, 192).unwrap();
        if let Some(font) = font {
            let word = "Welcome to";
            let size = 129.;
            let width: f32 = glide_cursor::typography::measure_text(word, size, Some(font));
            glide_cursor::typography::draw_text(&mut canvas, font, word, size, ((960. - width) / 2.) as i32, 134, (246,243,249));
        }
        pixels(canvas)
    });
    el().size(320.,64.).child(el().size(320.*t,64.).clip_rounded(0.1)
        .child(el().size(320.,64.).min_w(320.).pixels(letters)))
}
