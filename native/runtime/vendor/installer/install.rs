//! Per-user, pinned model & runtime installer (Hugging Face parallel byte-range + SHA-256 verify).
//!
//! Inspired by `webcamtotext/lipreader/assets.py`:
//! - Probes HTTP `Range: bytes=0-0` to resolve the final CDN URL and confirm `206 Partial Content`.
//! - Downloads large files (`>= 8 MiB`) across 6 parallel byte-range slices with per-slice 3x retry
//!   and linear backoff, writing lock-free at exact offsets into a pre-allocated `.part` file.
//! - Falls back cleanly to single-stream download with 3x retry when Range isn't supported.
//! - Verifies full SHA-256 digest before atomic replace and skips already-verified files on disk.
use anyhow::{Context, Result, anyhow, ensure};
use glide_core::{SpeechModel, VoiceConfig, paths::{ONNX_LIB, TRANSCRIBE_LIB}};
use sha2::{Digest, Sha256};
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::{
    Arc,
    atomic::{AtomicU64, Ordering},
};
use tokio::io::AsyncWriteExt;

const RANGE_WORKERS: usize = 6;
const RANGE_THRESHOLD: u64 = 8 * 1024 * 1024;
const SLICE_MAX_ATTEMPTS: usize = 3;
const USER_AGENT: &str = concat!("GLIDE/", env!("CARGO_PKG_VERSION"));

type PinnedFile = (&'static str, &'static str, u64, &'static str);
#[cfg(windows)]
const SPEECH: PinnedFile = ("speech.whl", "https://files.pythonhosted.org/packages/c1/f5/ec28c26e2b922bf108620beff7526b222820f6ed9608ab3216de38f7cb8f/transcribe_cpp_native-0.6.0-py3-none-win_amd64.whl", 18283895, "962831b15077339d2b2fbf3a70d8ade163e67941577f5ffbee3797e5a7d20d4f");
#[cfg(windows)]
const ONNX: PinnedFile = ("runtime.whl", "https://files.pythonhosted.org/packages/a9/3e/27039badc39a1b01628b6b40b1ff1bf4a886e6dfb2f311c483606b7c86f7/onnxruntime-1.32.0-cp312-cp312-win_amd64.whl", 16698767, "efe7456952c243a05a53d5b8732953625144642c2f3989094277f6217f0c0c40");
#[cfg(target_os = "macos")]
const SPEECH: PinnedFile = ("speech.whl", "https://files.pythonhosted.org/packages/83/61/045b4540cae41707f09c71b584cf2dfcca9662b874f48fe8ce8a082fba6d/transcribe_cpp_native-0.6.0-py3-none-macosx_11_0_arm64.whl", 2838179, "cd55e62b8f164acb44d2a097c1b45ae919d37d819f2b6d86150b08bef44595f8");
#[cfg(target_os = "macos")]
const ONNX: PinnedFile = ("runtime.whl", "https://files.pythonhosted.org/packages/6f/a4/480cd367bc135dd9951c89d461cc6af6be9302cd2ce91e231f6cb0e7ee1b/onnxruntime-1.32.0-cp312-cp312-macosx_14_0_arm64.whl", 22519308, "d52510bbbcc880c13b826f7d75cdf33ac5cf0bb864d960000fc29ce73f0cb83e");
#[cfg(all(target_os="linux",not(any(target_arch="x86_64",target_arch="aarch64"))))]
const RUNTIME: [PinnedFile; 0] = [];
#[cfg(any(
    not(target_os = "linux"),
    target_arch = "x86_64",
    target_arch = "aarch64"
))]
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
        SpeechModel::WhisperUrdu => (model.file_name(), "https://huggingface.co/handy-computer/whisper-small-gguf/resolve/4afdc7942ecf1997f359deae48a63506b062eac4/whisper-small-Q5_K_M.gguf", 193749056, "326cd00c3e7217c751667c7c1600eaf7e0de174e186ca2c16b4bf590251c3c3b"),
        SpeechModel::Qwen3Asr => (model.file_name(), "https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf/resolve/7e7c69a577fa2725dfedbe34b5e999336e30a19b/Qwen3-ASR-0.6B-Q4_K_M.gguf", 589560480, "5b58f32a58ffa2c8783e0b0963485623e286e6272d953dfc9e28bc3447dee0c0"),
        SpeechModel::ParakeetUltra => (model.file_name(), "https://huggingface.co/handy-computer/parakeet-ultra-gguf/resolve/a1539be1b849ea7463b88343e5277b373d0c4ea9/parakeet-ultra-Q4_K_M.gguf", 486280096, "c69b7a5f9071a7afd8a1818ef7ae542c386c4b01ed0cac380c19a99947646bf9"),
    }
}

/// Pinned immutable Hugging Face files for `Dive-Reflex-0.6B` (domain-imatrix GGUF Q4_K_M + GBNF, 378 MB).
const REFLEX_FILES: [PinnedFile; 2] = [
    (
        "dive-reflex-0.6b-Q4_K_M.gguf",
        "https://huggingface.co/alisharjeell/dive-reflex-0.6b-gguf/resolve/96c731cf7c293beb2a19d89d8ac44c5e2aeb7e77/dive-reflex-0.6b-Q4_K_M.gguf",
        396_710_688,
        "d9dd88d35ca1f8e4cfe5508b11ac233b6abfa2a21590388d606010ba2359e829",
    ),
    (
        "dive_ril.gbnf",
        "https://huggingface.co/alisharjeell/dive-reflex-0.6b-gguf/resolve/96c731cf7c293beb2a19d89d8ac44c5e2aeb7e77/dive_ril.gbnf",
        1_290,
        "0fb3b192c0987cfadc65eb20ac0b751868715851646701ab8f415a84070104b4",
    ),
];

/// Download size of the pinned `Dive-Reflex-0.6B` Q4_K_M CPU pack in MiB (~378 MiB).
pub fn reflex_download_mb() -> u64 {
    REFLEX_FILES.iter().map(|f| f.2).sum::<u64>() >> 20
}

/// Pinned immutable Hugging Face files for `OmniJev/OneJev-0.8B` (GGUF Q4_K_M + mmproj-Q8_0, 751 MB total).
const ONEJEV_FILES: [PinnedFile; 2] = [
    (
        glide_providers::onejev::ONEJEV_MODEL_FILE,
        "https://huggingface.co/mradermacher/OneJev-0.8B-GGUF/resolve/428e979708430abab4317e86575cbafad0e9bec4/OneJev-0.8B.Q4_K_M.gguf",
        672_330_176,
        "7d944c726877d369bd131f9e8d74861cd2580a116799c128085a1f2e08d1509b",
    ),
    (
        glide_providers::onejev::ONEJEV_MMPROJ_FILE,
        "https://huggingface.co/mradermacher/OneJev-0.8B-GGUF/resolve/428e979708430abab4317e86575cbafad0e9bec4/OneJev-0.8B.mmproj-Q8_0.gguf",
        115_923_712,
        "bef1d4970ec7ac0c4bb5cfb96e73472c61fbfa7915a1d7cfe9dd2a497f97a360",
    ),
];

/// Pinned immutable Hugging Face files for unified 4-mode `Dive-Vision-0.8B`
/// (domain-imatrix Q4_K_M + mmproj-Q8_0 + RIL GBNF, 620 MiB total — replaces both Reflex & OneJev).
const DIVE_VISION_FILES: [PinnedFile; 3] = [
    (
        glide_providers::onejev::DIVE_VISION_MODEL_FILE,
        "https://huggingface.co/alisharjeell/dive-vision-0.8b-gguf/resolve/0356c51e59634c91aa792ef7d08908efd0d90226/dive-vision-0.8b-Q4_K_M.gguf",
        534_707_392,
        "611a2180fdbaa3159064e646dae84a4fd08340d4d6acc02d22dea663e78769f7",
    ),
    (
        glide_providers::onejev::DIVE_VISION_MMPROJ_FILE,
        "https://huggingface.co/alisharjeell/dive-vision-0.8b-gguf/resolve/0356c51e59634c91aa792ef7d08908efd0d90226/dive-vision-0.8b.mmproj-Q8_0.gguf",
        115_923_136,
        "f1d6ceca3b686467071107762003623c2df972adce71f37953eb8f93126006f5",
    ),
    (
        "dive_vision_ril.gbnf",
        "https://huggingface.co/alisharjeell/dive-vision-0.8b-gguf/resolve/0356c51e59634c91aa792ef7d08908efd0d90226/dive_vision_ril.gbnf",
        1_336,
        "01a4677b990a95a840b891a2aaed4a3476f0e0f471175ed41f62880ef9cad5c3",
    ),
];

/// Download size of the pinned unified `Dive-Vision-0.8B` pack in MiB (~620 MiB).
pub fn vision_download_mb() -> u64 {
    DIVE_VISION_FILES.iter().map(|f| f.2).sum::<u64>() >> 20
}

/// Download size of the pinned `OneJev-0.8B` Vision + Text GGUF pack in MiB (~751 MiB).
pub fn onejev_download_mb() -> u64 {
    ONEJEV_FILES.iter().map(|f| f.2).sum::<u64>() >> 20
}

/// Total missing download size in MiB for Ultra-Fast local models.
/// Satisfied by either the unified `Dive-Vision-0.8B` pack (620 MiB) or both legacy packs.
pub fn ultra_fast_missing_mb() -> u64 {
    if glide_providers::discover_dive_vision().is_installed() {
        return 0;
    }
    if glide_providers::discover_local_reflex().model_path.is_some()
        && glide_providers::discover_onejev().is_installed()
    {
        return 0;
    }
    vision_download_mb()
}

fn build_download_client(https_only: bool) -> Result<reqwest::Client> {
    Ok(reqwest::Client::builder()
        .https_only(https_only)
        .user_agent(USER_AGENT)
        .connect_timeout(std::time::Duration::from_secs(20))
        .read_timeout(std::time::Duration::from_secs(90))
        .build()?)
}

fn verify_file_sha256_sync(path: &Path, expected_size: u64, expected_hash: &str) -> Result<bool> {
    let meta = match std::fs::metadata(path) {
        Ok(m) if m.is_file() => m,
        _ => return Ok(false),
    };
    if meta.len() != expected_size {
        return Ok(false);
    }
    let mut file = std::fs::File::open(path)?;
    let mut hasher = Sha256::new();
    let mut buf = vec![0u8; 256 * 1024];
    loop {
        let n = file.read(&mut buf)?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(format!("{:x}", hasher.finalize()).eq_ignore_ascii_case(expected_hash))
}

async fn verify_file_sha256(path: PathBuf, expected_size: u64, expected_hash: &'static str) -> Result<bool> {
    tokio::task::spawn_blocking(move || verify_file_sha256_sync(&path, expected_size, expected_hash))
        .await?
}

fn write_all_at(file: &std::fs::File, mut offset: u64, mut data: &[u8]) -> std::io::Result<()> {
    #[cfg(windows)]
    use std::os::windows::fs::FileExt;
    #[cfg(unix)]
    use std::os::unix::fs::FileExt;

    while !data.is_empty() {
        #[cfg(windows)]
        let n = file.seek_write(data, offset)?;
        #[cfg(unix)]
        let n = file.write_at(data, offset)?;
        if n == 0 {
            return Err(std::io::Error::new(
                std::io::ErrorKind::WriteZero,
                "short positioned write",
            ));
        }
        offset += n as u64;
        data = &data[n..];
    }
    Ok(())
}

/// Probes whether `url` supports HTTP byte ranges (`206 Partial Content`) and returns
/// `(resolved_final_url, remote_total_size)` so parallel range slices hit the CDN directly.
async fn probe_range(client: &reqwest::Client, url: &str) -> Option<(String, u64)> {
    let resp = client
        .get(url)
        .header(reqwest::header::RANGE, "bytes=0-0")
        .send()
        .await
        .ok()?;
    if resp.status() != reqwest::StatusCode::PARTIAL_CONTENT {
        return None;
    }
    let content_range = resp
        .headers()
        .get(reqwest::header::CONTENT_RANGE)?
        .to_str()
        .ok()?;
    let total = content_range.rsplit('/').next()?.trim().parse::<u64>().ok()?;
    let final_url = resp.url().to_string();
    Some((final_url, total))
}

/// Downloads a large file across `workers` parallel HTTP byte-range slices with per-slice retry,
/// mirroring `webcamtotext/lipreader/assets.py`.
async fn download_ranged_to_stage(
    client: &reqwest::Client,
    resolved_url: &str,
    stage: &Path,
    size: u64,
    workers: usize,
    done_before: u64,
    grand_total: u64,
    progress: &mut (dyn FnMut(u8) + Send),
) -> Result<()> {
    let file = std::fs::OpenOptions::new()
        .create(true)
        .write(true)
        .read(true)
        .truncate(true)
        .open(stage)
        .with_context(|| format!("create staging file {}", stage.display()))?;
    file.set_len(size)
        .with_context(|| format!("pre-allocate {size} bytes for {}", stage.display()))?;
    let file = Arc::new(file);

    let worker_count = workers.max(1) as u64;
    let part_size = size.div_ceil(worker_count);
    let mut ranges = Vec::new();
    let mut start = 0u64;
    while start < size {
        let end = (start + part_size - 1).min(size - 1);
        ranges.push((start, end));
        start = end + 1;
    }

    let downloaded = Arc::new(AtomicU64::new(0));
    let last_pct = Arc::new(AtomicU64::new(u64::MAX));
    let (pct_tx, mut pct_rx) = tokio::sync::mpsc::unbounded_channel::<u8>();
    let mut handles = Vec::with_capacity(ranges.len());

    for (slice_start, slice_end) in ranges {
        let client = client.clone();
        let url = resolved_url.to_string();
        let file = Arc::clone(&file);
        let downloaded = Arc::clone(&downloaded);
        let last_pct = Arc::clone(&last_pct);
        let pct_tx = pct_tx.clone();

        handles.push(tokio::spawn(async move {
            let mut last_err: Option<anyhow::Error> = None;
            for attempt in 0..SLICE_MAX_ATTEMPTS {
                let mut cursor = slice_start;
                let res: Result<()> = async {
                    let mut resp = client
                        .get(&url)
                        .header(reqwest::header::RANGE, format!("bytes={cursor}-{slice_end}"))
                        .send()
                        .await?
                        .error_for_status()?;
                    ensure!(
                        resp.status() == reqwest::StatusCode::PARTIAL_CONTENT
                            || (slice_start == 0 && resp.status() == reqwest::StatusCode::OK),
                        "unexpected HTTP {} for range {slice_start}-{slice_end}",
                        resp.status()
                    );
                    while let Some(chunk) = resp.chunk().await? {
                        let remaining = (slice_end + 1).saturating_sub(cursor) as usize;
                        if remaining == 0 {
                            break;
                        }
                        let take = chunk.len().min(remaining);
                        let bytes = chunk.slice(..take);
                        let write_off = cursor;
                        let f = Arc::clone(&file);
                        tokio::task::spawn_blocking(move || write_all_at(&f, write_off, &bytes))
                            .await??;
                        cursor += take as u64;
                        let total_dl = downloaded.fetch_add(take as u64, Ordering::Relaxed) + take as u64;
                        let pct = ((done_before + total_dl) * 100 / grand_total.max(1)).min(99);
                        if last_pct.swap(pct, Ordering::Relaxed) != pct {
                            let _ = pct_tx.send(pct as u8);
                        }
                    }
                    ensure!(
                        cursor > slice_end,
                        "incomplete range {slice_start}-{slice_end} (stopped at {cursor})"
                    );
                    Ok(())
                }
                .await;

                match res {
                    Ok(()) => return Ok(()),
                    Err(e) => {
                        let written_this_try = cursor - slice_start;
                        if written_this_try > 0 {
                            downloaded.fetch_sub(written_this_try, Ordering::Relaxed);
                        }
                        last_err = Some(e);
                        tokio::time::sleep(std::time::Duration::from_millis(
                            400 * (attempt as u64 + 1),
                        ))
                        .await;
                    }
                }
            }
            Err(last_err.unwrap_or_else(|| anyhow!("range slice {slice_start}-{slice_end} failed")))
        }));
    }
    drop(pct_tx);

    while let Some(p) = pct_rx.recv().await {
        progress(p);
    }
    for h in handles {
        h.await??;
    }
    file.sync_data()?;
    Ok(())
}

/// Downloads a single pinned file to `stage` (6-way parallel byte-range for `>= range_threshold`,
/// resilient single-stream with 3x retry otherwise) and verifies exact byte count + SHA-256!
async fn download_one_verified(
    client: &reqwest::Client,
    name: &str,
    url: &str,
    size: u64,
    hash: &'static str,
    stage: &Path,
    done_before: u64,
    grand_total: u64,
    range_threshold: u64,
    progress: &mut (dyn FnMut(u8) + Send),
) -> Result<()> {
    let probed = if size >= range_threshold {
        probe_range(client, url).await.filter(|(_, remote_sz)| *remote_sz == size)
    } else {
        None
    };

    let result: Result<()> = if let Some((resolved_url, _)) = probed {
        download_ranged_to_stage(
            client,
            &resolved_url,
            stage,
            size,
            RANGE_WORKERS,
            done_before,
            grand_total,
            progress,
        )
        .await
    } else {
        let mut last_err = None;
        let mut ok = false;
        for attempt in 0..SLICE_MAX_ATTEMPTS {
            let attempt_res: Result<()> = async {
                let mut response = client.get(url).send().await?.error_for_status()?;
                let mut file = tokio::fs::File::create(stage).await?;
                let mut count = 0u64;
                let mut last_pct = u8::MAX;
                while let Some(bytes) = response.chunk().await? {
                    count += bytes.len() as u64;
                    ensure!(count <= size, "Unexpected size for {name}");
                    file.write_all(&bytes).await?;
                    let current = (((done_before + count) * 100) / grand_total.max(1)).min(99) as u8;
                    if current != last_pct {
                        progress(current);
                        last_pct = current;
                    }
                }
                file.flush().await?;
                ensure!(count == size, "Incomplete download for {name} ({count}/{size} bytes)");
                Ok(())
            }
            .await;
            match attempt_res {
                Ok(()) => {
                    ok = true;
                    break;
                }
                Err(e) => {
                    last_err = Some(e);
                    tokio::time::sleep(std::time::Duration::from_millis(
                        400 * (attempt as u64 + 1),
                    ))
                    .await;
                }
            }
        }
        if ok {
            Ok(())
        } else {
            Err(last_err.unwrap_or_else(|| anyhow!("failed to download {name}")))
        }
    };

    if let Err(e) = result {
        let _ = tokio::fs::remove_file(stage).await;
        return Err(e);
    }

    let valid = verify_file_sha256(stage.to_path_buf(), size, hash).await?;
    if !valid {
        let _ = tokio::fs::remove_file(stage).await;
        anyhow::bail!("Could not verify SHA-256 for {name}. Retry the download.");
    }
    Ok(())
}

async fn atomic_replace(stage: &Path, dest: &Path) -> Result<()> {
    #[cfg(windows)]
    if dest.exists() {
        let _ = tokio::fs::remove_file(dest).await;
    }
    tokio::fs::rename(stage, dest).await?;
    Ok(())
}

async fn download_pinned_set(
    dir: &Path,
    files: &[PinnedFile],
    progress: impl FnMut(u8) + Send,
) -> Result<()> {
    download_pinned_set_with_client(&build_download_client(true)?, dir, files, RANGE_THRESHOLD, progress).await
}

async fn download_pinned_set_with_client(
    client: &reqwest::Client,
    dir: &Path,
    files: &[PinnedFile],
    range_threshold: u64,
    mut progress: impl FnMut(u8) + Send,
) -> Result<()> {
    tokio::fs::create_dir_all(dir).await?;

    let total: u64 = files.iter().map(|f| f.2).sum::<u64>().max(1);
    let mut received = 0u64;

    for &(name, url, size, hash) in files {
        let dest = dir.join(name);
        if verify_file_sha256(dest.clone(), size, hash).await.unwrap_or(false) {
            received += size;
            let pct = ((received * 100) / total).min(100) as u8;
            progress(pct);
            continue;
        }
        let stage = dir.join(format!("{name}.part"));
        download_one_verified(
            client,
            name,
            url,
            size,
            hash,
            &stage,
            received,
            total,
            range_threshold,
            &mut progress,
        )
        .await?;
        atomic_replace(&stage, &dest).await?;
        received += size;
        let pct = ((received * 100) / total).min(100) as u8;
        progress(pct);
    }
    progress(100);
    Ok(())
}

/// One-click SHA-256-verified installer for `Dive-Reflex-0.6B` (`Q4_K_M` + `dive_ril.gbnf`).
pub async fn download_reflex(progress: impl FnMut(u8) + Send) -> Result<PathBuf> {
    let dir = glide_providers::reflex_pack_dir()
        .context("Missing local application folder for reflex-pack")?;
    download_pinned_set(&dir, &REFLEX_FILES, progress).await?;
    Ok(dir)
}

/// One-click SHA-256-verified installer for `OmniJev/OneJev-0.8B` (GGUF Q4_K_M + vision mmproj)
/// into `%LOCALAPPDATA%\GLIDE\onejev-pack\`. Skips files already on disk with matching hash.
pub async fn download_onejev(progress: impl FnMut(u8) + Send) -> Result<PathBuf> {
    let dir = glide_providers::onejev_pack_dir()
        .context("Missing local application folder for onejev-pack")?;
    download_pinned_set(&dir, &ONEJEV_FILES, progress).await?;
    Ok(dir)
}

/// One-click SHA-256-verified installer for unified `Dive-Vision-0.8B` (GGUF Q4_K_M + mmproj + GBNF)
/// into `%LOCALAPPDATA%\GLIDE\vision-pack\`.
pub async fn download_dive_vision(progress: impl FnMut(u8) + Send) -> Result<PathBuf> {
    let dir = glide_providers::vision_pack_dir()
        .context("Missing local application folder for vision-pack")?;
    download_pinned_set(&dir, &DIVE_VISION_FILES, progress).await?;
    Ok(dir)
}

/// Downloads the unified `Dive-Vision-0.8B` Ultra-Fast local pack (620 MiB) with SHA-256 verification.
pub async fn download_ultra_fast_packs(progress: impl FnMut(u8) + Send) -> Result<()> {
    if ultra_fast_missing_mb() == 0 {
        return Ok(());
    }
    download_dive_vision(progress).await?;
    Ok(())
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
    Ok(glide_core::paths::local_data_root().context("Missing local application folder")?
        .join("GLIDE").join("voice-0.6"))
}

pub fn models_folder() -> Result<PathBuf> {
    Ok(glide_core::paths::local_data_root().context("Missing local application folder")?
        .join("GLIDE").join("models"))
}

pub fn configure(cfg: &mut VoiceConfig, dir: &Path, model: SpeechModel) {
    cfg.enabled = true;
    cfg.transcribe_dll_path = dir.join(TRANSCRIBE_LIB).to_string_lossy().into_owned();
    cfg.stt_model_path = dir.join(model.file_name()).to_string_lossy().into_owned();
    cfg.vad_model_path = dir.join("silero_vad.onnx").to_string_lossy().into_owned();
}

/// Fast one-click download of just the pinned speech model (6-way parallel ranged + SHA-256)
/// when transcribe.cpp and Silero VAD are already available on this machine.
pub async fn download_model(
    model: SpeechModel,
    progress: impl FnMut(u8) + Send,
) -> Result<PathBuf> {
    let dir = models_folder()?;
    let pinned = model_file(model);
    let dest = dir.join(pinned.0);
    download_pinned_set(&dir, &[pinned], progress).await?;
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

pub async fn download(
    dir: &Path,
    model: SpeechModel,
    mut progress: impl FnMut(u8) + Send,
) -> Result<()> {
    let client = build_download_client(true)?;
    tokio::fs::create_dir_all(dir).await?;
    #[cfg(target_os = "linux")]
    ensure!(
        !RUNTIME.is_empty(),
        "This CPU needs a locally built speech runtime"
    );
    let files: Vec<PinnedFile> = RUNTIME.into_iter().chain([model_file(model)]).collect();
    let total = files.iter().map(|f| f.2).sum::<u64>().max(1);
    let mut received = 0u64;
    for (name, url, size, hash) in files {
        let stage = dir.join(format!("{name}.part"));
        let dest = dir.join(name);
        if !name.ends_with(".whl")
            && verify_file_sha256(dest.clone(), size, hash).await.unwrap_or(false)
        {
            received += size;
            let pct = ((received * 100) / total).min(100) as u8;
            progress(pct);
            continue;
        }
        download_one_verified(
            &client,
            name,
            url,
            size,
            hash,
            &stage,
            received,
            total,
            RANGE_THRESHOLD,
            &mut progress,
        )
        .await?;
        if name.ends_with(".whl") {
            let (source, root) = (stage.clone(), dir.to_owned());
            tokio::task::spawn_blocking(move || unpack(&source, &root)).await??;
            tokio::fs::remove_file(stage).await?;
        } else {
            atomic_replace(&stage, &dest).await?;
        }
        received += size;
        let pct = ((received * 100) / total).min(100) as u8;
        progress(pct);
    }
    for name in REQUIRED {
        ensure!(dir.join(name).is_file(), "Missing {name} in voice pack");
    }
    progress(100);
    Ok(())
}

#[tokio::test]
#[ignore = "Downloads the pinned voice pack (333 MB)"]
async fn verify_voice_pack() -> Result<()> {
    let path = std::env::temp_dir().join(format!("glide-voice-test-{}", std::process::id()));
    std::fs::create_dir(&path)?;
    download(&path, SpeechModel::Moonshine, |p| if p % 10 == 0 { println!("{p}%"); }).await?;
    check_pack(&path, SpeechModel::Moonshine)
}

#[cfg(test)]
fn check_pack(path: &Path, model: SpeechModel) -> Result<()> {
    let mut cfg = VoiceConfig::default();
    configure(&mut cfg, path, model);
    let engine = glide_voice::TranscribeEngine::load(Path::new(&cfg.transcribe_dll_path),
        Path::new(&cfg.stt_model_path), 2, false)?;
    println!("Loaded transcribe {}", engine.version());
    drop(engine);
    let vad = glide_voice::VadEngine::load_or_fallback(Path::new(&cfg.vad_model_path), 512, 32);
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
    assert_eq!(download_mb(SpeechModel::ParakeetUltra, true), 463);
    assert_eq!(onejev_download_mb(), 751);
    assert_eq!(reflex_download_mb(), 378);
    assert_eq!(vision_download_mb(), 620);
    for (name, url, size, hash) in ONEJEV_FILES.into_iter().chain(REFLEX_FILES).chain(DIVE_VISION_FILES) {
        assert!(url.starts_with("https://huggingface.co/") && url.ends_with(name) && !url.contains("/main/"));
        assert!(size > 0 && hash.len() == 64);
    }
}

#[tokio::test]
async fn parallel_ranged_downloader_assembles_verifies_retries_and_skips_existing() {
    use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
    use tokio::net::TcpListener;

    // Synthetic 96 KiB payload with deterministic bytes + exact SHA-256
    let payload: Vec<u8> = (0..98_304usize).map(|i| ((i * 31 + 17) % 251) as u8).collect();
    let expected_hash: &'static str = Box::leak(format!("{:x}", Sha256::digest(&payload)).into_boxed_str());
    let payload_arc = Arc::new(payload.clone());
    let fail_once = Arc::new(std::sync::atomic::AtomicBool::new(true));
    let req_count = Arc::new(AtomicU64::new(0));

    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let p_srv = Arc::clone(&payload_arc);
    let fail_srv = Arc::clone(&fail_once);
    let cnt_srv = Arc::clone(&req_count);

    let srv = tokio::spawn(async move {
        loop {
            let Ok((sock, _)) = listener.accept().await else { break };
            let data = Arc::clone(&p_srv);
            let fail = Arc::clone(&fail_srv);
            let cnt = Arc::clone(&cnt_srv);
            tokio::spawn(async move {
                let mut reader = BufReader::new(sock);
                let mut range_hdr = None;
                loop {
                    let mut line = String::new();
                    if reader.read_line(&mut line).await.unwrap_or(0) == 0 || line.trim().is_empty() {
                        break;
                    }
                    if let Some((k, v)) = line.split_once(':') {
                        if k.trim().eq_ignore_ascii_case("range") {
                            range_hdr = Some(v.trim().to_string());
                        }
                    }
                }
                let n = cnt.fetch_add(1, Ordering::SeqCst);
                let mut sock = reader.into_inner();
                // Inject one transient 503 on the 3rd request to verify per-slice retry!
                if n == 2 && fail.swap(false, Ordering::SeqCst) {
                    let _ = sock.write_all(b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").await;
                    return;
                }
                if let Some(r) = range_hdr.and_then(|s| s.strip_prefix("bytes=").map(str::to_string)) {
                    let (a, b) = r.split_once('-').unwrap();
                    let start: usize = a.parse().unwrap();
                    let end: usize = b.parse::<usize>().unwrap().min(data.len() - 1);
                    let slice = &data[start..=end];
                    let hdr = format!(
                        "HTTP/1.1 206 Partial Content\r\nContent-Range: bytes {start}-{end}/{}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        data.len(),
                        slice.len()
                    );
                    let _ = sock.write_all(hdr.as_bytes()).await;
                    let _ = sock.write_all(slice).await;
                } else {
                    let hdr = format!(
                        "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
                        data.len()
                    );
                    let _ = sock.write_all(hdr.as_bytes()).await;
                    let _ = sock.write_all(&data).await;
                }
            });
        }
    });

    let dir = std::env::temp_dir().join(format!("glide-ranged-dl-{}", glide_core::Uuid::new_v4()));
    let url: &'static str = Box::leak(format!("http://{addr}/model.gguf").into_boxed_str());
    let client = build_download_client(false).unwrap();
    let seen_100 = Arc::new(std::sync::atomic::AtomicBool::new(false));
    let seen_cb = Arc::clone(&seen_100);
    let files = [("model.gguf", url, payload.len() as u64, expected_hash)];

    // Threshold = 16 KiB forces 6-way parallel ranged download on our 96 KiB payload + retry!
    download_pinned_set_with_client(&client, &dir, &files, 16 * 1024, move |p| {
        if p == 100 {
            seen_cb.store(true, Ordering::Relaxed);
        }
    })
    .await
    .unwrap();
    assert!(seen_100.load(Ordering::Relaxed));
    assert_eq!(std::fs::read(dir.join("model.gguf")).unwrap(), payload);
    assert!(!dir.join("model.gguf.part").exists());
    let count_after_first = req_count.load(Ordering::SeqCst);
    assert!(count_after_first >= 8, "expected probe + 6 slices + 1 retry, got {count_after_first}");

    // Second run MUST verify existing SHA-256 and issue 0 HTTP requests!
    download_pinned_set_with_client(&client, &dir, &files, 16 * 1024, |_| {}).await.unwrap();
    assert_eq!(req_count.load(Ordering::SeqCst), count_after_first);

    // Bad hash MUST fail cleanly and remove .part without corrupting destination
    let bad = [("bad.gguf", url, payload.len() as u64, "0000000000000000000000000000000000000000000000000000000000000000")];
    assert!(download_pinned_set_with_client(&client, &dir, &bad, 16 * 1024, |_| {}).await.is_err());
    assert!(!dir.join("bad.gguf").exists());
    assert!(!dir.join("bad.gguf.part").exists());

    srv.abort();
    let _ = std::fs::remove_dir_all(&dir);
}

#[cfg(all(target_os = "linux", target_arch = "x86_64"))]
const SPEECH: PinnedFile = (
    "speech.whl",
    "https://files.pythonhosted.org/packages/dd/91/ef1aaf3a0c59aab00cee9c0c7fc86491684b0d2a8f290a9a9fb9b34eed43/transcribe_cpp_native-0.6.0-py3-none-manylinux_2_27_x86_64.manylinux_2_28_x86_64.whl",
    22884839,
    "3e3bad2ba39de3ba6ebd3e9bee2a7a8bc50cf90e016394ba5be4d9703af90fbb",
);
#[cfg(all(target_os = "linux", target_arch = "x86_64"))]
const ONNX: PinnedFile = (
    "runtime.whl",
    "https://files.pythonhosted.org/packages/a3/81/55845186c20cba59f614991f4065dea148e48eeb9749893768c85ce64327/onnxruntime-1.32.0-cp312-cp312-manylinux_2_28_x86_64.whl",
    27780211,
    "99e1074c4b2197accd5073052a465361be17b89c093b8ffb6e6bd8f986c52df8",
);
#[cfg(all(target_os = "linux", target_arch = "aarch64"))]
const SPEECH: PinnedFile = (
    "speech.whl",
    "https://files.pythonhosted.org/packages/17/b6/905482118cf5a6ea1a26fd59ef6aa3aa80f12b9d0e30ca9e08ab2aa04557/transcribe_cpp_native-0.6.0-py3-none-manylinux_2_27_aarch64.manylinux_2_28_aarch64.whl",
    18510152,
    "31e6657b3d9f10c2feb9a2b5988f08dda54ffd6c055c583bce774ab9ebc5f789",
);
#[cfg(all(target_os = "linux", target_arch = "aarch64"))]
const ONNX: PinnedFile = (
    "runtime.whl",
    "https://files.pythonhosted.org/packages/4a/8f/1e43fb994513c7c7a9c6965272ef89d963c1bd4080993a6267bf913701d1/onnxruntime-1.32.0-cp312-cp312-manylinux_2_28_aarch64.whl",
    23196724,
    "e36c187006e7a7c8b8d6d57f1a209dd63f52430dca6c282b177718ad6b841054",
);
#[cfg(target_os = "linux")]
const REQUIRED: [&str; 4] = [TRANSCRIBE_LIB, ONNX_LIB, "libggml.so", "libggml-base.so"];
#[cfg(target_os = "linux")]
fn library_name(name: &str) -> Option<&str> {
    if name.starts_with("libonnxruntime.so.") {
        return Some(ONNX_LIB);
    }
    (name == TRANSCRIBE_LIB || name.starts_with("libggml") && name.ends_with(".so")).then_some(name)
}

#[cfg(windows)]
#[path = "piper.rs"]
pub mod piper;
