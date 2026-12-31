//! Optional local speech for replies and macOS action acknowledgments.
#[cfg(windows)]
use crate::install::piper;
use anyhow::{Result, anyhow, ensure};
use glide_voice::{SpeechFeedbackGuard, VoiceEngine};
#[cfg(windows)]
use std::path::Path;
use std::{process::Stdio, time::Duration};
#[cfg(windows)]
use tokio::{io::AsyncReadExt, sync::mpsc};
use tokio::{io::AsyncWriteExt, sync::watch};

#[cfg(target_os = "macos")]
mod action_voice;

#[cfg(all(test, target_os = "macos"))]
mod echo_probe;

/// A single consumer owns the speaker. A new request supersedes the previous answer.
#[derive(Clone)]
pub struct Speaker {
    pending: watch::Sender<Option<String>>,
    #[cfg(target_os = "macos")]
    actions: watch::Sender<Option<String>>,
    guard: SpeechFeedbackGuard,
}

impl Speaker {
    pub fn start(
        rt: &tokio::runtime::Handle,
        voice: VoiceEngine,
        #[cfg(target_os = "macos")] always_listening: bool,
    ) -> Self {
        let (pending, mut requests) = watch::channel::<Option<String>>(None);
        #[cfg(target_os = "macos")]
        let (actions, mut action_requests) = watch::channel::<Option<String>>(None);
        let guard = voice.speech_guard().clone();
        #[cfg(target_os = "macos")]
        warm_action_voice(rt.handle(), &voice, always_listening);
        rt.spawn(async move {
            loop {
                #[cfg(target_os = "macos")]
                let (selected, action) = tokio::select! {
                    biased;
                    result = action_requests.changed() => (result.map(|_| &mut action_requests), true),
                    result = requests.changed() => (result.map(|_| &mut requests), false),
                };
                #[cfg(windows)]
                let selected = requests.changed().await.map(|_| &mut requests);
                let Ok(selected) = selected else { break };
                let Some(text) = selected.borrow_and_update().clone() else {
                    continue;
                };
                let guard = voice.speech_guard();
                #[cfg(windows)]
                let Ok(dir) = piper::directory() else {
                    continue;
                };
                #[cfg(windows)]
                if !piper::ready(&dir) {
                    continue;
                }
                let Some(spoken) = guard.begin_utterance(&text, 0) else {
                    continue;
                };
                // A new task may have replaced the reply during the disk checks.
                if selected.has_changed().unwrap_or(true) {
                    guard.cancel_on_barge_in();
                    continue;
                }
                voice.monitor_feedback();
                println!("GLIDE\tspeech\ttrue");
                #[cfg(target_os = "macos")]
                {
                    let cancel = interrupted(guard);
                    let result = if action {
                        action_voice::speak(&spoken, cancel).await
                    } else {
                        speak_on_mac(&spoken, cancel).await
                    };
                    if let Err(e) = result {
                        tracing::warn!("Local speech playback failed: {e:#}");
                    }
                }
                #[cfg(windows)]
                play_piper(&dir, &spoken, guard).await;
                guard.finish_utterance();
                println!("GLIDE\tspeech\tfalse");
            }
        });
        Self {
            pending,
            #[cfg(target_os = "macos")]
            actions,
            guard,
        }
    }

    pub fn stop(&self) {
        self.pending.send_replace(None);
        #[cfg(target_os = "macos")]
        self.actions.send_replace(None);
        self.guard.cancel_on_barge_in();
    }

    #[cfg(target_os = "macos")]
    pub fn announce(&self, action: &str) {
        if self.guard.mode() != glide_core::VoiceFeedbackMode::Silent {
            tracing::trace!(target: "glide_echo_probe", %action, "action queued for speech");
            self.actions.send_replace(Some(action.to_owned()));
        }
    }

    pub fn read(&self, answer: &str) {
        if self.guard.mode() != glide_core::VoiceFeedbackMode::Silent && !answer.trim().is_empty()
        {
            self.pending.send_replace(Some(answer.to_owned()));
        }
    }
}

#[cfg(target_os = "macos")]
pub(crate) fn warm_action_voice(
    rt: &tokio::runtime::Handle,
    voice: &VoiceEngine,
    always_listening: bool,
) {
    if voice.speech_guard().mode() == glide_core::VoiceFeedbackMode::Silent {
        return;
    }
    let voice = voice.clone();
    rt.spawn(async move {
        // Starting the microphone and playing silent warm-up audio can contend for CoreAudio.
        // Wait for actual capture, not the flag set when capture has only been requested.
        if always_listening {
            let ready = async {
                while !voice.ui_state().listening {
                    tokio::time::sleep(Duration::from_millis(50)).await;
                }
            };
            if tokio::time::timeout(Duration::from_secs(120), ready).await.is_err() {
                return;
            }
        }
        if voice.speech_guard().mode() != glide_core::VoiceFeedbackMode::Silent {
            action_voice::warm();
        }
    });
}

#[cfg(windows)]
async fn play_piper(dir: &Path, spoken: &str, guard: &SpeechFeedbackGuard) {
    let (tx, rx) = mpsc::channel(6);
    let active = guard.clone();
    let device = tokio::task::spawn_blocking(move || glide_voice::play_speech(rx, active));
    let result = tokio::select! {
        result = synthesize(dir, spoken, tx) => result,
        _ = interrupted(guard) => Ok(()),
    };
    if let Err(e) = result {
        tracing::warn!("Local speech synthesis failed: {e:#}");
    }
    if let Ok(Err(e)) = device.await {
        tracing::warn!("Local speech playback failed: {e:#}");
    }
}

async fn interrupted(guard: &SpeechFeedbackGuard) {
    while guard.is_speaking() {
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
}

#[cfg(target_os = "macos")]
async fn speak_on_mac(text: &str, cancel: impl std::future::Future<Output = ()>) -> Result<()> {
    let mut child = tokio::process::Command::new("/usr/bin/say")
        .args(["-f", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .kill_on_drop(true)
        .spawn()?;
    let mut input = child
        .stdin
        .take()
        .ok_or_else(|| anyhow!("Missing system voice input"))?;
    // The system synthesizer interprets double brackets as embedded speech commands.
    let text = text.replace("[[", "[ [");
    tokio::select! {
        result = async {
            tracing::trace!(target: "glide_echo_probe", "system voice starting");
            input.write_all(text.as_bytes()).await?;
            drop(input);
            child.wait().await
        } => {
            ensure!(result?.success(), "System voice playback failed");
            tracing::trace!(target: "glide_echo_probe", "system voice finished");
        }
        _ = cancel => {
            child.kill().await?;
            tracing::trace!(target: "glide_echo_probe", "system voice interrupted");
        }
    }
    Ok(())
}

#[cfg(windows)]
/// Feed bounded lines for low time to first audio. Never split UTF-8 inside a code point.
fn phrases(text: &str) -> String {
    let mut out = String::new();
    let mut len = 0;
    for word in text.split_whitespace() {
        if len > 0 {
            if len >= 180 || (len >= 65 && out.ends_with(['.', '?', '!'])) {
                out.push('\n');
                len = 0;
            } else {
                out.push(' ');
            }
        }
        for c in word.chars() {
            if len == 300 {
                out.push('\n');
                len = 0;
            }
            out.push(c);
            len += 1;
        }
    }
    out.push('\n');
    out
}

#[cfg(windows)]
async fn synthesize(dir: &Path, text: &str, audio: mpsc::Sender<Vec<i16>>) -> Result<()> {
    let mut child = tokio::process::Command::new(dir.join("piper/piper.exe"))
        .current_dir(dir)
        .args(["--model", piper::MODEL, "--output_raw"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .creation_flags(0x08000000)
        .kill_on_drop(true)
        .spawn()?;
    let mut stdin = child
        .stdin
        .take()
        .ok_or_else(|| anyhow!("Missing Piper input"))?;
    let mut stdout = child
        .stdout
        .take()
        .ok_or_else(|| anyhow!("Missing Piper audio"))?;
    let write = async move {
        stdin.write_all(phrases(text).as_bytes()).await?;
        drop(stdin);
        Ok::<_, anyhow::Error>(())
    };
    let read = async move {
        let mut buf = [0u8; 4096];
        let mut spare = 0;
        let mut received = false;
        loop {
            let n = tokio::time::timeout(Duration::from_secs(30), stdout.read(&mut buf[spare..]))
                .await??;
            if n == 0 {
                break;
            }
            let used = spare + n;
            let pcm = buf[..used]
                .chunks_exact(2)
                .map(|s| i16::from_le_bytes([s[0], s[1]]))
                .collect();
            spare = used % 2;
            if spare != 0 {
                buf[0] = buf[used - 1];
            }
            if used >= 2 {
                audio
                    .send(pcm)
                    .await
                    .map_err(|_| anyhow!("Playback closed"))?;
                received = true;
            }
        }
        ensure!(
            received && spare == 0,
            "Missing or incomplete speech samples"
        );
        Ok::<_, anyhow::Error>(())
    };
    tokio::try_join!(write, read)?;
    ensure!(child.wait().await?.success(), "Piper exited with an error");
    Ok(())
}

#[cfg(windows)]
#[test]
fn long_replies_keep_all_words_and_bound_the_first_chunk() {
    let text = format!("{}{}", "A short sentence. ".repeat(42), "語".repeat(601));
    let split = phrases(&text);
    assert!(split.lines().count() > 4);
    assert!(split.lines().all(|line| line.chars().count() <= 340));
    assert_eq!(
        text.split_whitespace().collect::<String>(),
        split.split_whitespace().collect::<String>()
    );
}

#[cfg(windows)]
#[tokio::test]
#[ignore = "Downloads pinned Windows Piper voice into a test folder and synthesizes without playing audio"]
async fn verify_local_voice() -> Result<()> {
    let dir = std::env::var_os("GLIDE_PIPER_TEST_DIR")
        .map(std::path::PathBuf::from)
        .unwrap_or_else(|| {
            std::env::temp_dir().join(format!("glide-piper-{}", std::process::id()))
        });
    piper::install(dir.clone(), |_| {}).await?;
    ensure!(piper::ready(&dir));
    let (tx, mut rx) = mpsc::channel(6);
    let consume = async {
        let mut samples: Vec<i16> = Vec::new();
        while let Some(block) = rx.recv().await {
            samples.extend(block);
        }
        ensure!(samples.len() > 8000 && samples.iter().any(|s| s.unsigned_abs() > 500));
        println!("Received {} real 16 kHz samples", samples.len());
        Ok::<_, anyhow::Error>(())
    };
    tokio::try_join!(
        synthesize(&dir, "Hello, this is a local voice test.", tx),
        consume
    )?;
    Ok(())
}
