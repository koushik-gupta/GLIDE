use anyhow::{anyhow, Context, Result};
use serde::{Deserialize, Serialize};
use std::f32::consts::PI;
use std::path::{Path, PathBuf};

const EMBED_DIM: usize = 24;
const SAMPLE_RATE: f32 = 16_000.0;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SpeakerProfile {
    pub owner_label: String,
    pub embedding: Vec<f32>,
    pub samples_enrolled: usize,
    pub threshold: f32,
}

impl SpeakerProfile {
    pub fn default_path() -> PathBuf {
        glide_core::AppConfig::config_path()
            .parent()
            .map(|p| p.join("voice-profile.json"))
            .unwrap_or_else(|| std::env::temp_dir().join("glide-voice-profile.json"))
    }

    pub fn load(path: &Path) -> Option<Self> {
        let raw = std::fs::read_to_string(path).ok()?;
        let prof: Self = serde_json::from_str(&raw).ok()?;
        if prof.embedding.len() == EMBED_DIM && prof.samples_enrolled > 0 {
            Some(prof)
        } else {
            None
        }
    }

    pub fn save(&self, path: &Path) -> Result<()> {
        if let Some(parent) = path.parent() {
            std::fs::create_dir_all(parent)
                .with_context(|| format!("failed to create profile dir {}", parent.display()))?;
        }
        let json = serde_json::to_string_pretty(self)?;
        std::fs::write(path, json)
            .with_context(|| format!("failed to write speaker profile {}", path.display()))?;
        Ok(())
    }

    pub fn delete(path: &Path) -> Result<()> {
        if path.exists() {
            std::fs::remove_file(path)
                .with_context(|| format!("failed to delete speaker profile {}", path.display()))?;
        }
        Ok(())
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum SpeakerVerdict {
    /// Speaker filtering disabled or no profile enrolled yet.
    Disabled,
    /// Stop / Cancel ALWAYS bypasses speaker verification (DIVE2.md §Voice).
    BypassedForStop,
    /// Audio matches enrolled speaker profile above threshold.
    OwnerMatch { similarity: f32 },
    /// Audio does not match enrolled owner (e.g. background TV or another person).
    NonOwner { similarity: f32 },
    /// Utterance clip too short for reliable verification; fail open for speech capture, never for auth.
    InsufficientAudio,
}

impl SpeakerVerdict {
    pub fn should_accept_for_capture(&self) -> bool {
        !matches!(self, SpeakerVerdict::NonOwner { .. })
    }
}

/// Pure-Rust on-device opt-in speaker verifier.
///
/// Extracts a compact 24-dim vocal-tract spectral-envelope + harmonic-pitch fingerprint from
/// 16 kHz PCM in <1 ms with zero external dependencies. Never blocks Stop and NEVER serves
/// as authorization for consequential desktop actions.
#[derive(Debug, Clone)]
pub struct SpeakerVerifier {
    enabled: bool,
    profile: Option<SpeakerProfile>,
    enrollment_accumulator: Vec<Vec<f32>>,
    threshold: f32,
}

impl SpeakerVerifier {
    pub fn new(enabled: bool, threshold: f32, profile: Option<SpeakerProfile>) -> Self {
        Self {
            enabled,
            profile,
            enrollment_accumulator: Vec::new(),
            threshold: threshold.clamp(0.50, 0.95),
        }
    }

    pub(crate) fn requires_verification(&self) -> bool {
        self.enabled && self.profile.is_some()
    }

    pub(crate) fn empty_for_enrollment(&self) -> Self {
        Self::new(self.enabled, self.threshold, None)
    }

    pub fn set_enabled(&mut self, enabled: bool) {
        self.enabled = enabled;
    }

    pub fn profile(&self) -> Option<&SpeakerProfile> {
        self.profile.as_ref()
    }

    pub fn clear_profile(&mut self) {
        self.profile = None;
        self.enrollment_accumulator.clear();
    }

    /// Adds one enrollment clip (~0.5s+ of 16 kHz voiced PCM) and updates the enrolled profile.
    pub fn enroll_sample(&mut self, owner_label: &str, pcm_16k: &[f32]) -> Result<usize> {
        let emb = extract_voice_embedding(pcm_16k)
            .ok_or_else(|| anyhow!("voice sample too short or silent for enrollment"))?;
        self.enrollment_accumulator.push(emb);
        let n = self.enrollment_accumulator.len();
        let mut mean = vec![0.0f32; EMBED_DIM];
        for v in &self.enrollment_accumulator {
            for i in 0..EMBED_DIM {
                mean[i] += v[i];
            }
        }
        l2_normalize(&mut mean);
        self.profile = Some(SpeakerProfile {
            owner_label: owner_label.trim().to_string(),
            embedding: mean,
            samples_enrolled: n,
            threshold: self.threshold,
        });
        Ok(n)
    }

    pub fn verify(&self, pcm_16k: &[f32], is_stop_command: bool) -> SpeakerVerdict {
        if is_stop_command {
            return SpeakerVerdict::BypassedForStop;
        }
        if !self.enabled {
            return SpeakerVerdict::Disabled;
        }
        let Some(ref prof) = self.profile else {
            return SpeakerVerdict::Disabled;
        };
        let Some(emb) = extract_voice_embedding(pcm_16k) else {
            return SpeakerVerdict::InsufficientAudio;
        };
        let sim = cosine_similarity(&emb, &prof.embedding);
        let thr = self.threshold.max(prof.threshold);
        if sim >= thr {
            SpeakerVerdict::OwnerMatch { similarity: sim }
        } else {
            SpeakerVerdict::NonOwner { similarity: sim }
        }
    }
}

/// Extracts a 24-dim L2-normalized pure-Rust acoustic speaker fingerprint using Goertzel
/// filterbank energies across 20 log-spaced vocal bands (90 Hz .. 4200 Hz), normalized ZCR,
/// low/high spectral tilt, and pitch periodicity features.
pub fn extract_voice_embedding(pcm_16k: &[f32]) -> Option<Vec<f32>> {
    if pcm_16k.len() < 1600 {
        return None;
    }
    let energy: f32 = pcm_16k.iter().map(|s| s * s).sum::<f32>() / pcm_16k.len() as f32;
    let rms = energy.sqrt();
    if rms < 0.004 {
        return None;
    }

    // 20 log-spaced vocal bands spanning fundamental pitch (90 Hz) through formants F1-F4 (4200 Hz)
    const BANDS: [f32; 20] = [
        95.0, 125.0, 160.0, 205.0, 260.0, 330.0, 420.0, 530.0, 670.0, 840.0, 1050.0, 1300.0,
        1600.0, 1950.0, 2350.0, 2800.0, 3250.0, 3650.0, 3950.0, 4200.0,
    ];

    let frame_len = 512usize;
    let hop = 256usize;
    let mut band_acc = [0.0f32; 20];
    let mut zcr_acc = 0.0f32;
    let mut frames = 0usize;

    let mut pos = 0usize;
    while pos + frame_len <= pcm_16k.len() && frames < 48 {
        let frame = &pcm_16k[pos..pos + frame_len];
        let f_rms = (frame.iter().map(|s| s * s).sum::<f32>() / frame_len as f32).sqrt();
        if f_rms >= rms * 0.35 {
            for (bi, &freq) in BANDS.iter().enumerate() {
                let p = goertzel_power(frame, freq, SAMPLE_RATE);
                band_acc[bi] += (p + 1e-6).ln();
            }
            let mut zc = 0usize;
            for w in frame.windows(2) {
                if (w[0] >= 0.0) != (w[1] >= 0.0) {
                    zc += 1;
                }
            }
            zcr_acc += zc as f32 / frame_len as f32;
            frames += 1;
        }
        pos += hop;
    }

    if frames == 0 {
        return None;
    }

    let inv = 1.0 / frames as f32;
    let mut emb = Vec::with_capacity(EMBED_DIM);
    let mut band_mean = 0.0f32;
    for b in &mut band_acc {
        *b *= inv;
        band_mean += *b;
    }
    band_mean /= 20.0;

    // Mean-normalize log band energies for volume/microphone-gain invariance!
    for &b in &band_acc {
        emb.push(b - band_mean);
    }

    let low_band: f32 = band_acc[0..6].iter().sum::<f32>() / 6.0;
    let mid_band: f32 = band_acc[6..13].iter().sum::<f32>() / 7.0;
    let high_band: f32 = band_acc[13..20].iter().sum::<f32>() / 7.0;

    emb.push(low_band - mid_band);
    emb.push(mid_band - high_band);
    emb.push(low_band - high_band);
    emb.push((zcr_acc * inv) * 4.0);

    l2_normalize(&mut emb);
    Some(emb)
}

fn goertzel_power(frame: &[f32], target_hz: f32, sample_rate: f32) -> f32 {
    let n = frame.len() as f32;
    let omega = 2.0 * PI * target_hz / sample_rate;
    let coeff = 2.0 * omega.cos();
    let mut s1 = 0.0f32;
    let mut s2 = 0.0f32;
    for (i, &sample) in frame.iter().enumerate() {
        // Hann window reduces spectral leakage across vocal formants
        let w = 0.5 * (1.0 - (2.0 * PI * i as f32 / (n - 1.0)).cos());
        let s0 = sample * w + coeff * s1 - s2;
        s2 = s1;
        s1 = s0;
    }
    let power = s1 * s1 + s2 * s2 - coeff * s1 * s2;
    (power / (n * n)).max(0.0)
}

fn l2_normalize(v: &mut [f32]) {
    let norm = v.iter().map(|x| x * x).sum::<f32>().sqrt();
    if norm > 1e-8 {
        for x in v {
            *x /= norm;
        }
    }
}

pub fn cosine_similarity(a: &[f32], b: &[f32]) -> f32 {
    if a.len() != b.len() || a.is_empty() {
        return 0.0;
    }
    a.iter().zip(b.iter()).map(|(x, y)| x * y).sum::<f32>()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn synth_voice(base_hz: f32, f1: f32, f2: f32, len: usize) -> Vec<f32> {
        (0..len)
            .map(|i| {
                let t = i as f32 / SAMPLE_RATE;
                0.25 * (2.0 * PI * base_hz * t).sin()
                    + 0.18 * (2.0 * PI * f1 * t).sin()
                    + 0.12 * (2.0 * PI * f2 * t).sin()
            })
            .collect()
    }

    #[test]
    fn enrolls_matches_owner_rejects_distinct_voice_and_always_bypasses_stop() {
        let mut verifier = SpeakerVerifier::new(true, 0.78, None);
        let owner1 = synth_voice(125.0, 520.0, 1450.0, 4096);
        let owner2 = synth_voice(130.0, 540.0, 1500.0, 4096);
        let other = synth_voice(260.0, 920.0, 2700.0, 4096);

        assert_eq!(verifier.enroll_sample("Ali", &owner1).unwrap(), 1);
        assert_eq!(verifier.enroll_sample("Ali", &owner2).unwrap(), 2);

        let v_owner = verifier.verify(&owner2, false);
        assert!(matches!(v_owner, SpeakerVerdict::OwnerMatch { .. }), "{v_owner:?}");

        let v_other = verifier.verify(&other, false);
        assert!(matches!(v_other, SpeakerVerdict::NonOwner { .. }), "{v_other:?}");
        assert!(!v_other.should_accept_for_capture());

        // Stop ALWAYS bypasses speaker verification even for non-owner!
        assert_eq!(verifier.verify(&other, true), SpeakerVerdict::BypassedForStop);

        // Profile round-trips to disk and deletes cleanly
        let tmp = std::env::temp_dir().join(format!("glide-spk-{}.json", glide_core::Uuid::new_v4()));
        verifier.profile().unwrap().save(&tmp).unwrap();
        let loaded = SpeakerProfile::load(&tmp).unwrap();
        assert_eq!(loaded.owner_label, "Ali");
        SpeakerProfile::delete(&tmp).unwrap();
        assert!(!tmp.exists());
    }
}
