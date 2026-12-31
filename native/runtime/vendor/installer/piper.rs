//! Verified Piper x64 runtime and en_US-lessac-low (16 kHz, one speaker).
use super::{download_pinned_set, models_folder, PinnedFile};
use anyhow::{ensure, Result};
use std::path::{Path, PathBuf};

pub const MODEL: &str = "en_US-lessac-low.onnx";
const FILES: [PinnedFile; 4] = [
    ("runtime.zip", "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/piper_windows_amd64.zip",
        22477236, "f3c58906402b24f3a96d92145f58acba6d86c9b5db896d207f78dc80811efcea"),
    (MODEL, "https://huggingface.co/rhasspy/piper-voices/resolve/b35e8d70c72a6e090b48d2886a80bce91d8a9593/en/en_US/lessac/low/en_US-lessac-low.onnx",
        63201294, "f7d01dde371555732c4c314111ac79672b1a5ce2fc19266ab42178fd8df7f375"),
    ("en_US-lessac-low.onnx.json", "https://huggingface.co/rhasspy/piper-voices/resolve/b35e8d70c72a6e090b48d2886a80bce91d8a9593/en/en_US/lessac/low/en_US-lessac-low.onnx.json",
        4882, "45754dfdebb3b8661c3fc564713772deec6e064feeb5b4e9594857dc7305193a"),
    ("MODEL_CARD", "https://huggingface.co/rhasspy/piper-voices/resolve/b35e8d70c72a6e090b48d2886a80bce91d8a9593/en/en_US/lessac/low/MODEL_CARD",
        345, "f4f5b5ab354ab71dd2c71b571bcd0879b259ddfabaa5169b968a60427d0b73f3"),
];

pub fn directory() -> Result<PathBuf> {
    Ok(models_folder()?.join("piper-lessac-2023.11.14-2"))
}

pub fn ready(dir: &Path) -> bool {
    dir.join("installed").is_file() && complete(dir)
}

fn complete(dir: &Path) -> bool {
    [
        "piper/piper.exe",
        "piper/onnxruntime.dll",
        "piper/piper_phonemize.dll",
        "piper/espeak-ng.dll",
        "piper/espeak-ng-data/en_dict",
    ]
    .iter()
    .all(|file| dir.join(file).is_file())
        && FILES[1..].iter().all(|(name, _, size, _)| {
            dir.join(name)
                .metadata()
                .is_ok_and(|meta| meta.len() == *size)
        })
}

pub async fn install(dir: PathBuf, mut progress: impl FnMut(u8) + Send) -> Result<()> {
    download_pinned_set(&dir, &FILES, |p| progress(p.min(98))).await?;
    tokio::task::spawn_blocking(move || -> Result<()> {
        let mut archive = zip::ZipArchive::new(std::fs::File::open(dir.join("runtime.zip"))?)?;
        archive.extract(&dir)?;
        ensure!(
            complete(&dir),
            "Incomplete Piper voice. Please retry the download."
        );
        std::fs::write(dir.join("installed"), FILES[0].3)?;
        Ok(())
    })
    .await??;
    progress(100);
    Ok(())
}
