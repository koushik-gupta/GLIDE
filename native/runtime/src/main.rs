// The installer and Rust dependencies are part of the checked-in GLIDE tree.
#[cfg(windows)]
#[path = "../vendor/app/tts.rs"]
mod tts;
mod autonomous;
mod conversation;
#[path = "../vendor/app/confirm.rs"]
mod confirm;
#[allow(dead_code)]
#[path = "../vendor/installer/install.rs"]
mod install;
#[path = "../vendor/app/mcp.rs"]
pub mod mcp;
#[cfg(test)]
#[path = "../vendor/app/voice_route.rs"]
mod voice_route;

use anyhow::{Context, Result, ensure};
use glide_core::SpeechModel;
use glide_voice::TranscribeEngine;
use serde_json::Value;
#[cfg(windows)]
use serde_json::json;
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

fn pack(model: SpeechModel) -> Result<PathBuf> {
    let local = PathBuf::from(std::env::var_os("LOCALAPPDATA").context("LOCALAPPDATA")?)
        .join("GLIDE")
        .join("voice-0.6");
    if local.join(model.file_name()).is_file() {
        return Ok(local);
    }
    install::folder()
}

fn main() -> Result<()> {
    let key = std::env::var("GLIDE_PROVIDER_KEY").unwrap_or_default();
    let vision_key = std::env::var("GLIDE_VISION_API_KEY").unwrap_or_default();
    // SAFETY: entry point, before starting Tokio or any worker threads. Never
    // propagate the provider credential to applications launched by the agent.
    unsafe {
        std::env::remove_var("GLIDE_PROVIDER_KEY");
        std::env::remove_var("GLIDE_VISION_API_KEY");
        std::env::remove_var("GROQ_API_KEY");
        std::env::remove_var("GEMINI_API_KEY");
    }
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?
        .block_on(start(key, vision_key))
}

async fn start(key: String, vision_key: String) -> Result<()> {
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
        return mcp::run_stdio_server(autonomous::config()).await;
    }
    #[cfg(windows)]
    if args.get(1).is_some_and(|x| x == "install-tts") {
        return install::piper::install(install::piper::directory()?, |p| eprintln!("Speech output {p}%")).await;
    }
    if args.get(1).is_some_and(|x| x == "install-vision") {
        return install::download_ultra_fast_packs(|p| eprintln!("Local pack {p}%")).await;
    }
    if args.get(1).is_some_and(|x| x == "check") {
        let hub = glide_core::SteeringHub::new();
        let mut rx = hub.subscribe();
        hub.set_paused(true);
        ensure!(hub.is_paused());
        hub.set_paused(false);
        ensure!(!hub.is_paused());
        hub.send(glide_core::SteerEvent::voice_final("revision", 1));
        ensure!(rx.try_recv()?.text == "revision");
        hub.request_cancel();
        ensure!(hub.is_cancelled() && rx.try_recv()?.signal == glide_core::SteerSignal::Stop);
        return Ok(());
    }
    if args.get(1).is_some_and(|x| x == "check-mic") {
        for _ in 0..2 {
            println!("{}", glide_voice::probe_microphone(1500)?);
        }
        return Ok(());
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
            .await?;
            #[cfg(windows)]
            install::piper::install(install::piper::directory()?, |p| eprintln!("Speech output {p}%")).await?;
            Ok(())
        }
        "resident" => autonomous::run(model, args.get(3).is_some_and(|x| x == "vulkan"), key, vision_key).await,
        "check-voice" => {
            let root = pack(model)?;
            let mut engine = TranscribeEngine::load(
                &root.join("transcribe.dll"),
                &root.join(model.file_name()),
                3,
                args.get(3).is_some_and(|x| x == "vulkan"),
            )?;
            for _ in 0..2 {
                engine.feed(&[0.; 8192])?;
                engine.feed(&[0.; 8192])?;
                engine.finalize()?;
                engine.reset();
            }
            Ok(())
        }
        _ => anyhow::bail!("unknown mode"),
    }
}
