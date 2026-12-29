//! Spoken or typed commands that control GLIDE itself, in English, Indonesian and Romanian.
//!
//! Only an utterance made up entirely of known commands and polite filler matches, so "stop
//! listening to music" and "hide the notch and open YouTube" still go to the model.
use std::sync::LazyLock;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum AppCommand {
    StopListening,
    HideNotch,
    ShowNotch,
    OpenWindow,
}
use AppCommand::*;

impl AppCommand {
    /// Name used by the model's `app_control` tool.
    pub fn from_id(id: &str) -> Option<Self> {
        match id {
            "stop_listening" => Some(StopListening),
            "hide_notch" => Some(HideNotch),
            "show_notch" => Some(ShowNotch),
            "open_window" => Some(OpenWindow),
            _ => None,
        }
    }
}

static PHRASES: LazyLock<Vec<(String, AppCommand)>> = LazyLock::new(|| {
    let mut out = Vec::new();
    let mut add = |command, verbs: &[&str], objects: &[&str], after: &str| {
        for verb in verbs {
            for object in objects {
                out.push((format!("{verb} {object}{after}"), command));
            }
        }
    };

    // "my mic" is left out because it usually means the one in a call.
    let mic = ["mic", "the mic", "your mic", "microphone", "the microphone", "your microphone"];
    let hush = ["stop", "quit", "pause", "no more", "dont", "do not"];
    add(StopListening, &hush[..4], &["listening", "listening to me"], "");
    add(StopListening, &hush[4..], &["listen", "listen to me"], "");
    add(StopListening, &["mute", "turn off", "switch off", "disable"], &mic, "");
    add(StopListening, &["turn", "switch"], &mic, " off");
    add(StopListening, &["mute"], &["yourself"], "");
    add(StopListening, &["turn off", "stop", "exit"], &["voice mode"], "");
    add(StopListening,
        &["berhenti", "stop", "jangan"],
        &["mendengarkan", "mendengar", "dengarkan", "dengerin", "dengar",
          "mendengarkan saya", "mendengarkan aku", "dengarkan saya", "dengarkan aku", "dengerin aku"], "");
    add(StopListening, &["matikan", "matiin", "nonaktifkan"],
        &["mic", "mik", "mikrofon", "microphone", "micnya", "miknya", "mikrofonnya", "mic nya", "mode suara"], "");

    // Spellings the speech models really produce for "notch".
    let notch: Vec<String> = ["notch", "noch", "nutch", "knotch"].iter()
        .flat_map(|n| ["", "the ", "your ", "this ", "that "].map(|the| format!("{the}{n}"))).collect();
    let notch: Vec<&str> = notch.iter().map(String::as_str).collect();
    add(HideNotch, &["hide", "close", "dismiss", "remove", "get rid of", "put away", "turn off"], &notch, "");
    add(HideNotch, &["put", "take"], &notch, " away");
    add(HideNotch, &["turn"], &notch, " off");
    add(HideNotch, &["hide"], &["yourself"], "");
    add(ShowNotch, &["show", "show me", "unhide", "bring back", "restore", "display", "open", "turn on"], &notch, "");
    add(ShowNotch, &["bring"], &notch, " back");
    add(ShowNotch, &["turn"], &notch, " on");

    // Qwen3-ASR writes "note" or "not" for an Indonesian "notch". "Tutup note" and "buka note"
    // are real requests, so those verbs need the exact word.
    let suffixed = |names: &[&str]| -> Vec<String> {
        names.iter().flat_map(|n| ["", "nya", " nya", " ini", " itu"].map(|s| format!("{n}{s}"))).collect()
    };
    let exact = suffixed(&["notch", "noch", "noc"]);
    let heard = suffixed(&["notch", "noch", "noc", "note", "not"]);
    let exact: Vec<&str> = exact.iter().map(String::as_str).collect();
    let heard: Vec<&str> = heard.iter().map(String::as_str).collect();
    add(HideNotch, &["sembunyikan", "sembunyiin", "umpetin", "hilangkan", "hilangin"], &heard, "");
    add(HideNotch, &["tutup", "matikan", "matiin"], &exact, "");
    add(ShowNotch, &["tampilkan", "tampilin", "munculkan", "munculin", "perlihatkan"], &heard, "");
    add(ShowNotch, &["buka"], &exact, "");

    add(OpenWindow, &["open", "show", "show me"],
        &["glide", "glide", "your window", "your settings", "the app window", "glide settings"], "");
    add(OpenWindow, &["buka", "tampilkan"],
        &["glide", "glide", "aplikasi glide", "jendela glide", "jendela aplikasi", "pengaturan glide"], "");

    // Romanian, without diacritics. "notch-ul" arrives here as "notch ul".
    let notch_ro: Vec<String> = ["notch", "noch", "nutch"].iter()
        .flat_map(|n| ["", "ul", " ul", " ul asta"].map(|s| format!("{n}{s}"))).collect();
    let notch_ro: Vec<&str> = notch_ro.iter().map(String::as_str).collect();
    add(StopListening, &["nu mai", "nu ma mai"], &["asculta"], "");
    add(StopListening, &["opreste", "opreste te din"], &["ascultarea", "ascultat"], "");
    add(StopListening, &["opreste", "inchide", "dezactiveaza"], &["microfonul", "microfon", "modul vocal"], "");
    add(HideNotch, &["ascunde", "inchide"], &notch_ro, "");
    add(ShowNotch, &["arata", "arata mi", "afiseaza"], &notch_ro, "");
    add(OpenWindow, &["deschide", "arata"],
        &["glide", "glide", "aplicatia glide", "fereastra glide", "setarile glide"], "");
    out
});

const LEADING: &[&str] = &[
    "hey", "ok", "okay", "oh", "alright", "so", "now", "please", "just", "also", "and", "then",
    "can you", "could you", "would you", "will you", "you can", "you could", "go ahead and",
    "i want you to", "i need you to", "id like you to", "i would like you to", "i want the app to",
    "ask the app to", "tell the app to", "have the app", "make the app", "glide", "glide",
    "oke", "eh", "tolong", "ayo", "coba", "dan", "lalu", "terus", "kemudian", "sekalian", "sekarang",
    "bisa", "bisakah", "kamu", "bisa kamu", "bisakah kamu", "kamu bisa", "saya mau kamu", "aku mau kamu",
    "minta aplikasinya", "suruh aplikasinya", "minta aplikasi", "suruh aplikasi",
    "te rog", "va rog", "poti sa", "hai", "si", "apoi", "acum",
];
const TRAILING: &[&str] = &[
    "please", "now", "right now", "for now", "for me", "for a while", "for a bit", "anymore",
    "any more", "again", "too", "as well", "thanks", "thank you", "ok", "okay", "oke",
    "dong", "deh", "ya", "dulu", "sekarang", "lagi", "sebentar", "saja", "aja", "juga", "tolong",
    "makasih", "terima kasih",
    "te rog", "va rog", "acum", "un pic", "putin", "din nou", "mersi", "multumesc",
];

struct Scan {
    commands: Vec<AppCommand>,
    /// Whatever is left once the known words are used up.
    rest: String,
    /// Ends in "and" or similar, so more is probably coming.
    dangling: bool,
}

/// Longest entry that `text` starts with, up to a word boundary.
fn longest<'a>(text: &str, entries: impl Iterator<Item = &'a str>) -> Option<usize> {
    entries
        .filter(|e| text.strip_prefix(*e).is_some_and(|rest| rest.is_empty() || rest.starts_with(' ')))
        .map(str::len)
        .max()
}

fn scan(raw: &str) -> Scan {
    let text = crate::romanian::fold(raw).replace(['\'', '’'], "");
    let words: Vec<&str> = text.split(|c: char| !c.is_alphanumeric()).filter(|w| !w.is_empty()).collect();
    let mut rest = words.join(" ");
    let mut commands = Vec::new();
    let mut after_command = false;
    let mut dangling = false;
    loop {
        // On its own this can be a real note. After another app command it is a misheard notch.
        if after_command && longest(&rest, ["hide the note"].into_iter()).is_some() {
            rest = rest.replacen("note", "notch", 1);
        }
        let phrase = longest(&rest, PHRASES.iter().map(|(p, _)| p.as_str()));
        let used = if let Some(len) = phrase {
            commands.extend(PHRASES.iter().find(|(p, _)| p == &rest[..len]).map(|(_, c)| *c));
            dangling = false;
            len
        } else {
            let trailing = if after_command { TRAILING } else { &[] };
            match longest(&rest, trailing.iter().chain(LEADING).copied()) {
                Some(len) => {
                    dangling = !trailing.contains(&&rest[..len]);
                    len
                }
                None => return Scan { commands, rest, dangling },
            }
        };
        after_command |= phrase.is_some();
        rest = rest[used..].trim_start().to_string();
    }
}

/// The app commands in a complete utterance, in order, or `None` if it asks for anything else.
pub fn parse(raw: &str) -> Option<Vec<AppCommand>> {
    let scan = scan(raw);
    (scan.rest.is_empty() && !scan.dangling && !scan.commands.is_empty()).then_some(scan.commands)
}

/// Whether unfinished speech could still turn out to be only app commands. Until that is settled
/// it must not start a task, and "stop listening" must not act before "... to music" is heard.
pub fn may_become(raw: &str) -> bool {
    let scan = scan(raw);
    if scan.rest.is_empty() {
        return raw.chars().any(char::is_alphanumeric);
    }
    let trailing = if scan.commands.is_empty() { &[] } else { TRAILING };
    PHRASES.iter().map(|(p, _)| p.as_str())
        .chain(LEADING.iter().chain(trailing).copied())
        .any(|entry| entry.starts_with(&scan.rest))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn natural_variations_map_to_app_commands() {
        for (text, want) in [
            ("Stop listening.", vec![StopListening]),
            ("You can stop listening now.", vec![StopListening]),
            ("Don't listen any more.", vec![StopListening]),
            ("Turn the mic off, please", vec![StopListening]),
            ("Mute yourself", vec![StopListening]),
            ("Hide the notch.", vec![HideNotch]),
            ("Can you please hide the notch for now?", vec![HideNotch]),
            ("Please get rid of the notch.", vec![HideNotch]),
            ("Unhide the nutch.", vec![ShowNotch]),
            ("Bring the notch back", vec![ShowNotch]),
            ("Show the notch again.", vec![ShowNotch]),
            ("Open GLIDE.", vec![OpenWindow]),
            ("Could you ask the app to stop listening and hide the notch?", vec![StopListening, HideNotch]),
            ("Stop listening and hide the note.", vec![StopListening, HideNotch]),
            ("Hide the notch, then stop listening", vec![HideNotch, StopListening]),
            ("Berhenti mendengarkan.", vec![StopListening]),
            ("Bisa tolong berhenti mendengarkan sekarang.", vec![StopListening]),
            ("Jangan dengarkan lagi.", vec![StopListening]),
            ("Matiin mic dulu ya", vec![StopListening]),
            ("Tolong sembunyikan notchnya ya", vec![HideNotch]),
            ("tolong sembunyikan note dulu", vec![HideNotch]),
            ("Berhenti dengerin dan sembunyikan note", vec![StopListening, HideNotch]),
            ("Munculkan notnya lagi.", vec![ShowNotch]),
            ("Buka jendela aplikasi.", vec![OpenWindow]),
            ("Nu mai asculta.", vec![StopListening]),
            ("Te rog oprește microfonul", vec![StopListening]),
            ("Ascunde notch-ul, te rog.", vec![HideNotch]),
            ("Nu mai asculta și ascunde notch-ul", vec![StopListening, HideNotch]),
            ("Arată notch-ul din nou", vec![ShowNotch]),
            ("Deschide GLIDE", vec![OpenWindow]),
        ] {
            assert_eq!(parse(text), Some(want), "{text}");
            assert!(may_become(text), "{text}");
        }
    }

    #[test]
    fn requests_about_anything_else_are_left_to_the_model() {
        for text in [
            "",
            "Okay",
            "Can you",
            "Stop",
            "Berhenti",
            "Stop listening to music",
            "Berhenti mendengarkan musik",
            "Don't stop listening",
            "Jangan berhenti mendengarkan",
            "Don't hide the notch",
            "How do I hide the notch",
            "Mute my mic",
            "Mute the video",
            "Hide the note",
            "Stop listening and hide the notes",
            "Hide the taskbar",
            "Tutup note",
            "Nu mai asculta muzica",
            "Oprește",
            "Ascunde bara de activități",
            "Ascunde notch-ul și deschide YouTube",
            "Open settings",
            "Hide the notch and open YouTube",
            "Stop listening and",
        ] {
            assert_eq!(parse(text), None, "{text}");
        }
    }

    #[test]
    fn unfinished_app_commands_are_recognised_without_holding_back_other_requests() {
        for text in ["Hide", "Hide the no", "Could you ask the app", "Stop listening and hide the", "Hide the notch for", "Berhenti dengerin dan"] {
            assert!(may_become(text), "{text}");
        }
        for text in ["", "Open YouTube", "Open calculator", "Close the tab", "Scroll down", "Show me the weather",
            "Stop listening to music", "Hide the notch and open YouTube", "Buka YouTube", "Can you find",
            "Deschide YouTube", "Oprește muzica", "Arată-mi vremea"] {
            assert!(!may_become(text), "{text}");
        }
    }

    #[test]
    fn tool_names_are_known() {
        assert_eq!(AppCommand::from_id("hide_notch"), Some(HideNotch));
        assert_eq!(AppCommand::from_id("start_listening"), None, "the model must not turn the mic on");
    }
}
