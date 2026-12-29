// The installer and Rust dependencies are part of the checked-in GLIDE tree.
#[path = "../vendor/app/confirm.rs"]
mod confirm;
#[allow(dead_code)]
#[path = "../vendor/app/mcp.rs"]
mod mcp;
#[path = "../vendor/app/voice_route.rs"]
mod voice_route;
mod agent;
mod autonomous;
mod desktop;
mod execution;
#[allow(dead_code)]
#[path = "../vendor/installer/install.rs"]
mod install;
mod planner;

use anyhow::{Context, Result, ensure};
use glide_core::SpeechModel;
use glide_voice::{ContextSpeechCorrector, IncrementalWordSteerer, TranscribeEngine};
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
    let apps = glide_cursor::AppCatalog::new_indexed();
    corrector.set_installed_apps(apps.search(None, 200).into_iter().map(|a| a.name).collect());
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
        let corrected = corrector.correct_with(&raw, done).corrected;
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
        // Only a completed utterance can request status. The controller has
        // no desktop executor here. GLIDE owns authorization and dispatch.
        let status = done && matches!(
            glide_agent::controller::decide(
                &glide_core::SteerEvent::voice_final(text.clone(), text.split_whitespace().count()),
                None, None),
            glide_agent::controller::ControllerDecision::AnswerStatus
        );
        send(json!({"id":id,"text":text,"final":done,"status":status}))?;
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
    #[cfg(windows)]
    if args.get(1).is_some_and(|x| x == "resolve") {
        send(json!({"ready":1}))?;
        let mut input = io::stdin().lock();
        if let Some(q) = receive(&mut input)? {
            let name = q["name"].as_str().context("name")?;
            ensure!(name.len() <= 64, "name too long");
            let site = glide_agent::known_site_url(name);
            let mut ids = Vec::new();
            if q["store"] == true {
                let apps = glide_cursor::AppCatalog::store_index();
                for app in apps.search(Some(name), 10) {
                    if app.name.eq_ignore_ascii_case(name) {
                        if let Some(id) = app.launch_target.strip_prefix(r"shell:appsFolder\") {
                            if id.contains('!') && id.len() <= 180 {
                                ids.push(id.to_owned());
                            }
                        }
                    }
                }
            }
            send(json!({"ids":ids,"site":site}))?;
        }
        return Ok(());
    }
    if args.get(1).is_some_and(|x| x == "mcp") {
        ensure!(args.len() == 2, "Only local MCP stdio is supported");
        return mcp::run_stdio_server().await;
    }
    if args.get(1).is_some_and(|x| x == "install-vision") {
        return install::download_ultra_fast_packs(|p| eprintln!("Local pack {p}%")).await;
    }
    if args.get(1).is_some_and(|x| x == "autonomous") {
        return autonomous::run().await.map_err(|_| anyhow::anyhow!("Desktop session stopped"));
    }
    if args.get(1).is_some_and(|x| x == "agent") {
        return agent::run().await;
    }
    if args.get(1).is_some_and(|x| x == "execution") {
        return execution::run();
    }
    if args.get(1).is_some_and(|x| x == "planner") {
        return planner::run();
    }
    if args.get(1).is_some_and(|x| x == "microphone") {
        let mut out = io::stdout().lock();
        return glide_voice::capture::glide_microphone(|packet| {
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
