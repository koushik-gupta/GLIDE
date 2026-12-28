//! Per-user, pinned voice pack. Download to staging and verify before publishing.
use anyhow::{Context, Result, ensure};
use buadive_core::{SpeechModel, VoiceConfig, paths::{ONNX_LIB, TRANSCRIBE_LIB}};
use sha2::{Digest, Sha256};
use std::path::{Path, PathBuf};
use tokio::io::AsyncWriteExt;

type PinnedFile = (&'static str, &'static str, u64, &'static str);
#[cfg(windows)]
const SPEECH: PinnedFile = ("speech.whl", "https://files.pythonhosted.org/packages/c1/f5/ec28c26e2b922bf108620beff7526b222820f6ed9608ab3216de38f7cb8f/transcribe_cpp_native-0.6.0-py3-none-win_amd64.whl", 18283895, "962831b15077339d2b2fbf3a70d8ade163e67941577f5ffbee3797e5a7d20d4f");
#[cfg(windows)]
const ONNX: PinnedFile = ("runtime.whl", "https://files.pythonhosted.org/packages/a9/3e/27039badc39a1b01628b6b40b1ff1bf4a886e6dfb2f311c483606b7c86f7/onnxruntime-1.32.0-cp312-cp312-win_amd64.whl", 16698767, "efe7456952c243a05a53d5b8732953625144642c2f3989094277f6217f0c0c40");
#[cfg(target_os = "macos")]
const SPEECH: PinnedFile = ("speech.whl", "https://files.pythonhosted.org/packages/83/61/045b4540cae41707f09c71b584cf2dfcca9662b874f48fe8ce8a082fba6d/transcribe_cpp_native-0.6.0-py3-none-macosx_11_0_arm64.whl", 2838179, "cd55e62b8f164acb44d2a097c1b45ae919d37d819f2b6d86150b08bef44595f8");
#[cfg(target_os = "macos")]
const ONNX: PinnedFile = ("runtime.whl", "https://files.pythonhosted.org/packages/6f/a4/480cd367bc135dd9951c89d461cc6af6be9302cd2ce91e231f6cb0e7ee1b/onnxruntime-1.32.0-cp312-cp312-macosx_14_0_arm64.whl", 22519308, "d52510bbbcc880c13b826f7d75cdf33ac5cf0bb864d960000fc29ce73f0cb83e");
const RUNTIME: [PinnedFile; 3] = [
    SPEECH,
    ONNX,
    ("silero_vad.onnx", "https://raw.githubusercontent.com/snakers4/silero-vad/v6.3/src/silero_vad/data/silero_vad.onnx", 2204103, "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"),
];

fn model_file(model: SpeechModel) -> PinnedFile {
    match model {
        SpeechModel::Cohere2Nano => (
            model.file_name(),
            "https://huggingface.co/handy-computer/cohere-transcribe-2.0-nano-gguf/resolve/e964315c3683c5c767418452ccce0819f455ac11/cohere-transcribe-2.0-nano-Q4_K_M.gguf",
            334728224,
            "96685bb54510d43e6cd7c729d02931a232466721cc4de3cec5d5d4f3438bcf81",
        ),
        SpeechModel::Moonshine => (model.file_name(), "https://huggingface.co/handy-computer/moonshine-streaming-medium-gguf/resolve/56302cde2ae162d1357a833d91775bcd06e91e1b/moonshine-streaming-medium-Q8_0.gguf", 295793568, "f7c9564249b508f6012927ec4f9e536087da53a7047f858ca9975bea5f75299e"),
        SpeechModel::GigaAm => (model.file_name(), "https://huggingface.co/handy-computer/gigaam-v4-e2e-rnnt-gguf/resolve/442d9ac7b0e71f6db48ad8021600a51bf48509c8/gigaam-v4-e2e-rnnt-Q8_0.gguf", 255076352, "debd6179b9948beba5c60c0944285e577f732610dd50dee1233884e4b46e3e29"),
        SpeechModel::Qwen3Asr => (model.file_name(), "https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf/resolve/7e7c69a577fa2725dfedbe34b5e999336e30a19b/Qwen3-ASR-0.6B-Q4_K_M.gguf", 589560480, "5b58f32a58ffa2c8783e0b0963485623e286e6272d953dfc9e28bc3447dee0c0"),
    }
}

/// Download size in MiB, with or without the speech runtime.
pub fn download_mb(model: SpeechModel, runtime_ready: bool) -> u64 {
    let runtime = if runtime_ready { 0 } else { RUNTIME.iter().map(|f| f.2).sum() };
    (model_file(model).2 + runtime) >> 20
}

#[cfg(windows)]
const REQUIRED: [&str; 4] = [TRANSCRIBE_LIB, ONNX_LIB, "ggml.dll", "ggml-cpu-x64.dll"];
#[cfg(target_os = "macos")]
const REQUIRED: [&str; 6] = [TRANSCRIBE_LIB, ONNX_LIB, "libggml.dylib", "libggml-base.dylib", "libggml-cpu.dylib", "libggml-metal.dylib"];

pub fn folder() -> Result<PathBuf> {
    Ok(buadive_core::paths::local_data_root().context("Missing local application folder")?
        .join("BUADive-Computer").join("voice-0.6"))
}

pub fn models_folder() -> Result<PathBuf> {
    Ok(buadive_core::paths::local_data_root().context("Missing local application folder")?
        .join("BUADive-Computer").join("models"))
}

pub fn configure(cfg: &mut VoiceConfig, dir: &Path, model: SpeechModel) {
    cfg.enabled = true;
    cfg.transcribe_dll_path = dir.join(TRANSCRIBE_LIB).to_string_lossy().into_owned();
    cfg.stt_model_path = dir.join(model.file_name()).to_string_lossy().into_owned();
    cfg.vad_model_path = dir.join("silero_vad.onnx").to_string_lossy().into_owned();
}

/// Fast one-click download of just the pinned speech model
/// when transcribe.cpp and Silero VAD are already available on this machine.
pub async fn download_model(model: SpeechModel, mut progress: impl FnMut(u8)) -> Result<PathBuf> {
    let dir = models_folder()?;
    tokio::fs::create_dir_all(&dir).await?;
    let (name, url, size, hash) = model_file(model);
    let stage = dir.join(format!("{name}.part"));
    let dest = dir.join(name);

    let client = reqwest::Client::builder()
        .https_only(true)
        .connect_timeout(std::time::Duration::from_secs(15))
        .read_timeout(std::time::Duration::from_secs(45))
        .build()?;
    let mut response = client.get(url).send().await?.error_for_status()?;
    let mut file = tokio::fs::File::create(&stage).await?;
    let mut digest = Sha256::new();
    let mut count = 0u64;
    let mut percent = 0u8;
    while let Some(bytes) = response.chunk().await? {
        count += bytes.len() as u64;
        ensure!(count <= size, "Unexpected size for {name}");
        digest.update(&bytes);
        file.write_all(&bytes).await?;
        let current = ((count * 100) / size) as u8;
        if current != percent {
            progress(current);
            percent = current;
        }
    }
    file.flush().await?;
    drop(file);
    ensure!(
        count == size && format!("{:x}", digest.finalize()) == hash,
        "Could not verify {name}. Retry the download."
    );
    tokio::fs::rename(stage, &dest).await?;
    Ok(dest)
}

#[cfg(windows)]
fn library_name(name: &str) -> Option<&str> {
    (name == ONNX_LIB || name == TRANSCRIBE_LIB
        || (name.starts_with("ggml") && name.ends_with(".dll"))).then_some(name)
}

/// The ONNX Runtime wheel puts its version in the file name.
#[cfg(target_os = "macos")]
fn library_name(name: &str) -> Option<&str> {
    if name.starts_with("libonnxruntime.") && name.ends_with(".dylib") { return Some(ONNX_LIB); }
    (name == TRANSCRIBE_LIB || (name.starts_with("libggml") && name.ends_with(".dylib"))).then_some(name)
}

fn unpack(archive: &Path, root: &Path) -> Result<()> {
    let mut zip = zip::ZipArchive::new(std::fs::File::open(archive)?)?;
    for i in 0..zip.len() {
        let mut file = zip.by_index(i)?;
        let Some(path) = file.enclosed_name() else { continue };
        let Some(name) = path.file_name().and_then(|n| n.to_str()) else { continue };
        if let Some(name) = library_name(name) {
            std::io::copy(&mut file, &mut std::fs::File::create(root.join(name))?)?;
        }
    }
    Ok(())
}

pub async fn download(dir: &Path, model: SpeechModel, mut progress: impl FnMut(u8)) -> Result<()> {
    let client = reqwest::Client::builder().https_only(true)
        .connect_timeout(std::time::Duration::from_secs(15))
        .read_timeout(std::time::Duration::from_secs(45)).build()?;
    tokio::fs::create_dir_all(dir).await?;
    let files: Vec<PinnedFile> = RUNTIME.into_iter().chain([model_file(model)]).collect();
    let total = files.iter().map(|f| f.2).sum::<u64>();
    let mut received = 0;
    let mut percent = 0;
    for (name, url, size, hash) in files {
        let stage = dir.join(format!("{name}.part"));
        let dest = dir.join(name);
        let mut response = client.get(url).send().await?.error_for_status()?;
        let mut file = tokio::fs::File::create(&stage).await?;
        let mut digest = Sha256::new();
        let mut count = 0;
        while let Some(bytes) = response.chunk().await? {
            count += bytes.len() as u64;
            ensure!(count <= size, "Unexpected size for {name}");
            digest.update(&bytes);
            file.write_all(&bytes).await?;
            let current = ((received + count) * 100 / total) as u8;
            if current != percent { progress(current); percent = current; }
        }
        file.flush().await?;
        drop(file);
        ensure!(count == size && format!("{:x}", digest.finalize()) == hash,
            "Could not verify {name}. Retry the download.");
        if name.ends_with(".whl") {
            let (source, root) = (stage.clone(), dir.to_owned());
            tokio::task::spawn_blocking(move || unpack(&source, &root)).await??;
            tokio::fs::remove_file(stage).await?;
        } else {
            tokio::fs::rename(stage, dest).await?;
        }
        received += size;
    }
    for name in REQUIRED {
        ensure!(dir.join(name).is_file(), "Missing {name} in voice pack");
    }
    Ok(())
}

#[tokio::test]
#[ignore = "Downloads the pinned voice pack (333 MB)"]
async fn verify_voice_pack() -> Result<()> {
    let path = std::env::temp_dir().join(format!("buadive-voice-test-{}", std::process::id()));
    std::fs::create_dir(&path)?;
    download(&path, SpeechModel::Moonshine, |p| if p % 10 == 0 { println!("{p}%"); }).await?;
    check_pack(&path, SpeechModel::Moonshine)
}

#[cfg(test)]
fn check_pack(path: &Path, model: SpeechModel) -> Result<()> {
    let mut cfg = VoiceConfig::default();
    configure(&mut cfg, path, model);
    let engine = buadive_voice::TranscribeEngine::load(Path::new(&cfg.transcribe_dll_path),
        Path::new(&cfg.stt_model_path), 2, false)?;
    println!("Loaded transcribe {}", engine.version());
    drop(engine);
    let vad = buadive_voice::VadEngine::load_or_fallback(Path::new(&cfg.vad_model_path), 512, 32);
    assert_eq!(vad.label(), "Silero Neural VAD");
    Ok(())
}


#[test]
#[ignore = "Requires a local BUA_DIVE_TEST_PACK directory"]
fn verify_existing_pack() -> Result<()> {
    let path = PathBuf::from(std::env::var("BUA_DIVE_TEST_PACK")?);
    let model = SpeechModel::ALL.into_iter().find(|m| path.join(m.file_name()).is_file())
        .context("No speech model in BUA_DIVE_TEST_PACK")?;
    check_pack(&path, model)
}

#[test]
fn every_speech_model_has_a_pinned_download() {
    for model in SpeechModel::ALL {
        let (name, url, size, hash) = model_file(model);
        assert!(url.starts_with("https://huggingface.co/") && url.ends_with(name) && !url.contains("/main/"));
        assert!(size > 100 << 20 && hash.len() == 64);
        assert_eq!(SpeechModel::from_path(name), model);
    }
    assert_eq!(download_mb(SpeechModel::Moonshine, true), 282);
    assert_eq!(download_mb(SpeechModel::GigaAm, true), 243);
    assert_eq!(download_mb(SpeechModel::Qwen3Asr, true), 562);
}
