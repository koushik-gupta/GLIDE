// The installer and Rust dependencies are part of the checked-in GLIDE tree.
mod desktop;
#[allow(dead_code)]
#[path = "../vendor/installer/install.rs"]
mod install;
mod planner;

use anyhow::{Context, Result, ensure};
use buadive_core::SpeechModel;
use buadive_voice::{ContextSpeechCorrector, IncrementalWordSteerer, TranscribeEngine};
use serde_json::{Value, json};
use std::{
    io::{self, BufRead, Read, Write},
    path::PathBuf,
};

fn send(data: Value) -> Result<()> {
    let mut out = io::stdout().lock();
    writeln!(out, "{data}")?;
    out.flush()?;
    Ok(())
}

fn receive(input: &mut impl BufRead) -> Result<Option<Value>> {
    let mut line = String::new();
    if input.take(8193).read_line(&mut line)? == 0 {
        return Ok(None);
    }
    ensure!(line.len() <= 8192 && line.ends_with('\n'), "bad request");
    Ok(Some(serde_json::from_str(&line)?))
}

fn voice(model: SpeechModel, vulkan: bool) -> Result<()> {
    let root = pack(model)?;
    let mut engine = TranscribeEngine::load(
        &root.join("transcribe.dll"),
        &root.join(model.file_name()),
        3,
        vulkan,
    )?;
    let mut steering = IncrementalWordSteerer::new(3);
    let corrector = ContextSpeechCorrector::new();
    let mut input = io::stdin().lock();
    let mut active = None;
    let mut total = 0;
    send(json!({"ready":1,"model":engine.model_label()}))?;
    while let Some(req) = receive(&mut input)? {
        if req["reset"] == true {
            engine.reset();
            steering.reset();
            active = None;
            total = 0;
            send(json!({"cleared":true}))?;
            continue;
        }
        let id = req["id"].as_u64().context("missing turn")?;
        let n = req["samples"].as_u64().context("missing sample count")?;
        let done = req["final"].as_bool().context("missing boundary")?;
        if active != Some(id) {
            engine.reset();
            steering.reset();
            active = Some(id);
            total = 0;
        }
        ensure!(n <= 272000 && total + n <= 272000, "oversize audio");
        total += n;
        let mut bytes = vec![0u8; n as usize * 4];
        input.read_exact(&mut bytes)?;
        let pcm: Vec<f32> = bytes
            .chunks_exact(4)
            .map(|s| f32::from_le_bytes(s.try_into().unwrap()))
            .collect();
        ensure!(pcm.iter().all(|x| x.is_finite()), "invalid audio");
        let partial = engine.feed(&pcm)?;
        let raw = if done { engine.finalize()? } else { partial };
        let corrected = if ["open ", "launch ", "focus ", "switch to "]
            .iter()
            .any(|prefix| raw.to_ascii_lowercase().starts_with(prefix))
            && raw.split_whitespace().count() <= 5
        {
            corrector.correct_with(&raw, false).corrected
        } else {
            raw
        };
        let text = if done {
            active = None;
            steering
                .finalize_utterance(&corrected)
                .map(|s| s.full)
                .unwrap_or_default()
        } else {
            steering.on_partial_adaptive(&corrected, false);
            [steering.stable_prefix(), steering.provisional_tail()]
                .join(" ")
                .trim()
                .to_string()
        };
        send(json!({"id":id,"text":text,"final":done}))?;
    }
    Ok(())
}

fn pack(model: SpeechModel) -> Result<PathBuf> {
    let local = PathBuf::from(std::env::var_os("LOCALAPPDATA").context("LOCALAPPDATA")?)
        .join("GLIDE")
        .join("voice-0.6");
    if local.join(model.file_name()).is_file() {
        return Ok(local);
    }
    install::folder()
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    if args.get(1).is_some_and(|x| x == "planner") {
        return planner::run();
    }
    if args.get(1).is_some_and(|x| x == "microphone") {
        let mut out = io::stdout().lock();
        return buadive_voice::capture::glide_microphone(|packet| {
            let mut bytes = Vec::with_capacity(packet.len() * 4);
            for sample in packet {
                bytes.extend_from_slice(&sample.to_le_bytes());
            }
            out.write_all(&bytes)?;
            out.flush()?;
            Ok(())
        });
    }
    if args.get(1).is_some_and(|x| x == "desktop") {
        return desktop::run().await;
    }
    let model = match args.get(2).map(String::as_str) {
        Some("cohere") => SpeechModel::Cohere2Nano,
        Some("moonshine") => SpeechModel::Moonshine,
        _ => anyhow::bail!("choose cohere or moonshine"),
    };
    match args[1].as_str() {
        "install" => {
            let dir = PathBuf::from(std::env::var_os("LOCALAPPDATA").context("LOCALAPPDATA")?)
                .join("GLIDE")
                .join("voice-0.6");
            install::download(&dir, model, |p| {
                if p % 10 == 0 {
                    eprintln!("Voice pack {p}%")
                }
            })
            .await
        }
        "voice" => voice(model, args.get(3).is_some_and(|x| x == "vulkan")),
        _ => anyhow::bail!("unknown mode"),
    }
}
