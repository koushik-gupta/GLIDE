//! Local, session-scoped speech diagnostics. No screen snapshots or provider requests.
use glide_voice::capture::SpeechObserver;
use serde_json::{Value, json};
use std::{
    collections::VecDeque,
    fs::{self, File},
    io::{self, Write},
    path::Path,
    sync::mpsc,
    thread,
    time::{Instant, SystemTime, UNIX_EPOCH},
};

use glide_core::trace::VoiceStage;
use std::sync::Arc;

#[derive(Default)]
struct Stages {
    endpoint: Option<u64>,
    final_ms: Option<u64>,
    route_ms: Option<u64>,
    blocked: Option<&'static str>,
    screen_capture: Option<std::time::Duration>,
    uia: Option<std::time::Duration>,
    reflex: Option<std::time::Duration>,
    vision: Option<std::time::Duration>,
    provider_ready: Option<std::time::Duration>,
    verification: Option<std::time::Duration>,
    request: Option<Instant>,
    warm: Option<bool>,
    ttft: Option<u64>,
    first_action: Option<u64>,
    execution: std::time::Duration,
}

pub struct Turn {
    start: Instant,
    stt: Option<u64>,
    stages: Arc<parking_lot::Mutex<Stages>>,
}

impl Turn {
    pub fn new(stt: Option<u64>) -> Self {
        Self { start: Instant::now(), stt, stages: Default::default() }
    }

    pub fn route(&self, duration: std::time::Duration, endpoint: Option<u64>) {
        let mut s = self.stages.lock();
        s.route_ms = Some(duration.as_millis() as u64);
        s.endpoint = endpoint;
    }

    pub fn observer(&self) -> Arc<dyn Fn(VoiceStage) + Send + Sync> {
        let stages = self.stages.clone();
        let start = self.start;
        Arc::new(move |stage| {
            let now = Instant::now();
            let mut s = stages.lock();
            match stage {
                VoiceStage::SpeechFinal(stt, endpoint) => {
                    s.final_ms = stt;
                    s.endpoint = endpoint;
                }
                VoiceStage::Blocked(reason) => s.blocked = Some(reason),
                VoiceStage::ScreenCapture(d) => *s.screen_capture.get_or_insert_default() += d,
                VoiceStage::Uia(d) => *s.uia.get_or_insert_default() += d,
                VoiceStage::Reflex(d) => *s.reflex.get_or_insert_default() += d,
                VoiceStage::Vision(d) => *s.vision.get_or_insert_default() += d,
                VoiceStage::ProviderReady(d) => *s.provider_ready.get_or_insert_default() += d,
                VoiceStage::Verification(d) => *s.verification.get_or_insert_default() += d,
                VoiceStage::Request(warm) if s.ttft.is_none() => {
                    s.request = Some(now);
                    s.warm = Some(warm);
                }
                VoiceStage::Delta if s.ttft.is_none() => {
                    s.ttft = s.request.map(|at| now.duration_since(at).as_millis() as u64);
                }
                VoiceStage::Dispatch if s.first_action.is_none() => {
                    s.first_action = Some(now.duration_since(start).as_millis() as u64);
                }
                VoiceStage::Execution(d) => s.execution += d,
                _ => {}
            }
        })
    }
}

enum Event {
    Speech(u64, String, String, Vec<f32>),
    Checking(u64),
    Begin(u64, String, String),
    Reply(Value),
    Abort(&'static str, mpsc::Sender<()>),
    Close,
}

pub struct Conversation {
    start: Instant,
    tx: mpsc::Sender<(u64, Event)>,
    writer: Option<thread::JoinHandle<()>>,
}

impl Conversation {
    pub fn open(key: &str, vision: &str) -> Option<Self> {
        if std::env::var("GLIDE_CONVERSATION_LOG").as_deref() == Ok("0") {
            return None;
        }
        let root = std::env::var_os("LOCALAPPDATA")?;
        Self::create(&Path::new(&root).join("GLIDE/Conversations"), key, vision)
            .map_err(|e| eprintln!("GLIDE conversation logging unavailable: {e}"))
            .ok()
    }

    fn create(root: &Path, key: &str, vision: &str) -> io::Result<Self> {
        fs::create_dir_all(root)?;
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis();
        let name = format!("glide_debug_{stamp}_{}", std::process::id());
        let path = root.join(format!("{name}.jsonl"));
        let mut file = File::create_new(&path)?;
        let clips = root.join(&name);
        let keys = [key.to_owned(), vision.to_owned()];
        let (tx, rx) = mpsc::channel();
        let start = Instant::now();
        let writer = thread::Builder::new().name("conversation-log".into()).spawn(move || {
            let mut pending = VecDeque::new();
            let mut turn = None;
            let mut checking = None;
            let mut accepted: u64 = 0;
            while let Ok((ms, event)) = rx.recv() {
                let mut pcm = None;
                let mut ack = None;
                let mut item = match event {
                    Event::Speech(id, source, text, samples) => {
                        if turn.is_none() && source == "voice" {
                            // Wait for wake, audience and foreground privacy checks before persisting.
                            if pending.len() == 4 { pending.pop_front(); }
                            pending.push_back((id, samples));
                            continue;
                        }
                        if turn.is_none() { continue; }
                        pcm = Some((id, samples));
                        json!({"event":"user","source":source,"text":text,"utterance_id":id})
                    }
                    Event::Checking(id) => {
                        checking = Some(id);
                        accepted = ms;
                        continue;
                    }
                    Event::Begin(id, text, goal) => {
                        checking = None;
                        turn = Some(id);
                        accepted = ms;
                        pcm = pending.iter().position(|(n,_)| *n == id).and_then(|i| pending.remove(i));
                        json!({"event":"user","source":"voice","text":text,"goal":goal,"utterance_id":id})
                    }
                    Event::Abort(reason, done) => {
                        if turn.is_none() { turn = checking.take(); }
                        if turn.is_none() {
                            let _ = done.send(());
                            continue;
                        }
                        ack = Some(done);
                        json!({"event":"assistant","source":"native","text":reason,"blocked_reason":reason,"success":false,
                               "total_ms":ms.saturating_sub(accepted)})
                    }
                    Event::Reply(value) => value,
                    Event::Close => json!({"event":"end"}),
                };
                item["ms"] = json!(ms);
                item["turn_id"] = json!(turn);
                for key in &keys {
                    if key.is_empty() || key == "local" { continue; }
                    for field in ["text", "goal"] {
                        if let Some(text) = item[field].as_str().filter(|t| t.contains(key.as_str())) {
                            item[field] = json!(text.replace(key.as_str(), "[redacted]"));
                            pcm = None;
                        }
                    }
                }
                if let Some((id, samples)) = pcm {
                    match save_wav(&clips, id, &samples) {
                        Ok(()) => {
                            item["audio"] = json!(format!("{name}/{id}.wav"));
                            item["duration_ms"] = json!(samples.len()/16);
                        }
                        Err(e) => eprintln!("GLIDE voice clip unavailable: {e}"),
                    }
                }
                if let Err(e) = writeln!(file, "{item}") {
                    eprintln!("GLIDE conversation log write failed: {e}");
                    break;
                }
                if item["event"] == "assistant" { turn = None; }
                if let Some(done) = ack {
                    let _ = file.flush();
                    let _ = done.send(());
                }
                if item["event"] == "end" { break; }
            }
        })?;
        eprintln!(
            "GLIDE recording speech clips and conversation text locally at {} (--no-conversation-log to disable)",
            path.display()
        );
        let log = Self {
            start,
            tx,
            writer: Some(writer),
        };
        log.send(Event::Reply(
            json!({"event":"start","full":true,"unix_ms":stamp}),
        ));
        Ok(log)
    }

    fn send(&self, event: Event) {
        let _ = self
            .tx
            .send((self.start.elapsed().as_millis() as u64, event));
    }

    pub fn checking(&self, id: u64) {
        self.send(Event::Checking(id));
    }

    pub fn abort(&self, reason: &'static str) {
        let (done, written) = mpsc::channel();
        self.send(Event::Abort(reason, done));
        let _ = written.recv_timeout(std::time::Duration::from_millis(250));
    }

    pub fn observer(&self) -> SpeechObserver {
        let (tx, start) = (self.tx.clone(), self.start);
        Box::new(move |id, source, text, pcm| {
            let _ = tx.send((
                start.elapsed().as_millis() as u64,
                Event::Speech(id, source.into(), text.into(), pcm),
            ));
        })
    }

    pub fn begin(&self, id: u64, text: &str, goal: &str) {
        self.send(Event::Begin(id, text.into(), goal.into()));
    }

    pub fn reply(&self, text: &str, success: bool, turn: &Turn) {
        let total = turn.start.elapsed().as_millis() as u64;
        let s = turn.stages.lock();
        self.send(Event::Reply(
            json!({"event":"assistant","source":"native","text":text,"success":success,
                "stt_final_ms":turn.stt.or(s.final_ms),
                "speech_endpoint_ms":s.endpoint, "voice_route_ms":s.route_ms,
                "blocked_reason":if success || s.first_action.is_some() { None }
                    else { Some(s.blocked.unwrap_or("failed_before_dispatch")) },
                "screen_capture_ms":s.screen_capture.map(|d| d.as_millis() as u64),
                "uia_ms":s.uia.map(|d| d.as_millis() as u64),
                "reflex_ms":s.reflex.map(|d| d.as_millis() as u64),
                "vision_ms":s.vision.map(|d| d.as_millis() as u64),
                "provider_ready_ms":s.provider_ready.map(|d| d.as_millis() as u64),
                "verification_ms":s.verification.map(|d| d.as_millis() as u64), "session_warm":s.warm, "model_ttft_ms":s.ttft,
                "first_action_ms":s.first_action, "exec_ms":s.execution.as_millis() as u64, "total_ms":total}),
        ));
    }
}

impl Drop for Conversation {
    fn drop(&mut self) {
        self.send(Event::Close);
        if let Some(writer) = self.writer.take() {
            let _ = writer.join();
        }
    }
}

fn save_wav(folder: &Path, id: u64, samples: &[f32]) -> io::Result<()> {
    fs::create_dir_all(folder)?;
    let mut file = File::create_new(folder.join(format!("{id}.wav")))?;
    let bytes = (samples.len() * 2) as u32;
    file.write_all(b"RIFF")?;
    file.write_all(&(36 + bytes).to_le_bytes())?;
    file.write_all(b"WAVEfmt ")?;
    // PCM, mono, 16 kHz, signed 16-bit little endian.
    for value in [16u32, 0x00010001, 16000, 32000, 0x00100002] {
        file.write_all(&value.to_le_bytes())?;
    }
    file.write_all(b"data")?;
    file.write_all(&bytes.to_le_bytes())?;
    let pcm: Vec<u8> = samples
        .iter()
        .flat_map(|s| ((s.clamp(-1., 1.) * 32767.) as i16).to_le_bytes())
        .collect();
    file.write_all(&pcm)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn timeout_closes_one_turn_even_when_foreground_check_stalls() {
        let root = std::env::temp_dir().join(format!("glide-deadline-{}-{}",
            std::process::id(), SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()));
        {
            let log = Conversation::create(&root, "", "").unwrap();
            log.checking(18);
            log.abort("Cannot inspect foreground window");
            log.checking(19);
            log.begin(19, "draw", "draw");
            log.abort("Task timed out");
            log.abort("Stopped");
            log.begin(20, "open", "open");
            log.reply("Opened the editor", true, &Turn::new(None));
        }
        let path = fs::read_dir(&root).unwrap().map(|p| p.unwrap().path())
            .find(|p| p.is_file()).unwrap();
        let replies: Vec<Value> = fs::read_to_string(path).unwrap().lines()
            .map(|line| serde_json::from_str::<Value>(line).unwrap())
            .filter(|row| row["event"] == "assistant").collect();
        assert_eq!(replies.len(), 3);
        assert_eq!(replies[0]["turn_id"], 18);
        assert_eq!(replies[1]["turn_id"], 19);
        assert_eq!(replies[1]["success"], false);
        assert_eq!(replies[1]["text"], "Task timed out");
        assert_eq!(replies[2]["turn_id"], 20);
        assert_eq!(replies[2]["text"], "Opened the editor");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn records_only_admitted_turns_and_drains_clips_on_close() {
        let root = std::env::temp_dir().join(format!(
            "glide-log-{}-{}",
            std::process::id(),
            SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        {
            let log = Conversation::create(&root, "example-secret", "").unwrap();
            let observe = log.observer();
            observe(1, "voice", "background speech", vec![0.; 32]);
            observe(2, "voice", "Hey GLIDE, search cats", vec![0.5; 64000]);
            log.begin(2, "Hey GLIDE, search cats", "search cats");
            observe(3, "voice", "actually dogs", vec![0.; 16000]);
            observe(4, "confirmation", "yes", vec![0.; 1600]);
            log.reply("Found dogs\nহ্যাঁ", true, &Turn::new(None));
            observe(5, "voice", "private window", vec![0.; 32]);
            log.begin(6, "Hey GLIDE, try again", "try again");
            log.reply("Error example-secret", false, &Turn::new(None));
        }
        let path = fs::read_dir(&root)
            .unwrap()
            .map(|p| p.unwrap().path())
            .find(|p| p.is_file())
            .unwrap();
        let raw = fs::read_to_string(path).unwrap();
        assert!(
            !raw.contains("example-secret")
                && !raw.contains("private window")
                && !raw.contains("background speech")
        );
        let rows: Vec<Value> = raw
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(rows[0]["event"], "start");
        assert_eq!(rows[1]["text"], "Hey GLIDE, search cats");
        assert_eq!(rows[2]["text"], "actually dogs");
        assert_eq!(rows[3]["source"], "confirmation");
        assert!(rows[1..5].iter().all(|r| r["turn_id"] == 2));
        assert_eq!(rows[4]["text"], "Found dogs\nহ্যাঁ");
        assert_eq!(rows[6]["success"], false);
        assert_eq!(rows[6]["text"], "Error [redacted]");
        assert_eq!(rows[7]["event"], "end");
        let audio = fs::read(root.join(rows[1]["audio"].as_str().unwrap())).unwrap();
        assert_eq!(&audio[..4], b"RIFF");
        assert_eq!(&audio[8..16], b"WAVEfmt ");
        assert_eq!(&audio[24..28], &16000u32.to_le_bytes());
        assert_eq!(audio.len(), 44 + 64000 * 2);
        assert_eq!(rows[1]["duration_ms"], 4000);
        assert_eq!(
            fs::read_dir(
                root.join(rows[1]["audio"].as_str().unwrap())
                    .parent()
                    .unwrap()
            )
            .unwrap()
            .count(),
            3
        );
        fs::remove_dir_all(root).unwrap();
    }
}
