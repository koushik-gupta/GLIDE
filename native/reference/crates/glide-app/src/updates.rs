//! Stable public GitHub releases only.
//!
//! Security model:
//! - GitHub's asset digest alone is NOT sufficient because a compromised GitHub account can
//!   upload both a malicious installer and its matching SHA-256 digest.
//! - Auto-updates therefore REQUIRE a detached Ed25519 signature asset (`GLIDE-Setup.exe.sig`)
//!   signed with the maintainer's **off-GitHub** private key over a canonical domain-separated
//!   manifest binding `(tag, asset, size, sha256)`.
//! - Builds without a pinned signing public key (`RELEASE_SIGNING_PUBKEY_HEX` or compile-time
//!   `GLIDE_RELEASE_PUBKEY`) fail **closed** and ask the user to update manually rather than
//!   silently trusting unsigned GitHub hashes.

use crate::package::{self, ASSET};
use anyhow::{anyhow, ensure, Context, Result};
use base64::Engine;
use ring::rand::SystemRandom;
use ring::signature::{Ed25519KeyPair, KeyPair, UnparsedPublicKey, ED25519};
use semver::Version;
use serde::Deserialize;
use sha2::{Digest, Sha256};
use std::{
    path::{Path, PathBuf},
    sync::atomic::{AtomicBool, Ordering},
    time::Duration,
};
use tokio::io::AsyncWriteExt;

const REPO: &str = "disabled/disabled";
const LIMIT: u64 = 128 * 1024 * 1024;
const SIG_LIMIT: u64 = 4096;
#[cfg(windows)]
const SIG_ASSET: &str = "GLIDE-Setup.exe.sig";
#[cfg(target_os = "macos")]
const SIG_ASSET: &str = "GLIDE-macOS-arm64.zip.sig";

/// Compile-time pinned Ed25519 public key (64 hex chars = 32 raw bytes) whose private key
/// is kept strictly **off GitHub** (generated via `glide release-keygen`).
/// Can also be injected at release build time via `GLIDE_RELEASE_PUBKEY=<64-hex>`.
const PINNED_RELEASE_PUBKEY_HEX: &str = "";

pub fn pinned_release_pubkey() -> Result<Option<[u8; 32]>> {
    let raw = option_env!("GLIDE_RELEASE_PUBKEY")
        .filter(|s| !s.trim().is_empty())
        .unwrap_or(PINNED_RELEASE_PUBKEY_HEX)
        .trim();
    if raw.is_empty() {
        return Ok(None);
    }
    let bytes = decode_hex(raw).context("Invalid pinned Ed25519 release public key hex")?;
    let key: [u8; 32] = bytes
        .try_into()
        .map_err(|_| anyhow!("Pinned Ed25519 public key must be 32 bytes (64 hex chars)"))?;
    Ok(Some(key))
}

/// Canonical domain-separated signing payload preventing rollback, relabeling, and substitution.
pub fn canonical_release_payload(tag: &str, asset: &str, size: u64, sha256_hex: &str) -> Vec<u8> {
    format!(
        "glide-release-v1\ntag={}\nasset={}\nsize={}\nsha256={}\n",
        tag.trim(),
        asset.trim(),
        size,
        sha256_hex.trim().to_ascii_lowercase()
    )
    .into_bytes()
}

/// Parses a detached `.sig` file (accepts either 128 hex chars or base64 for the 64-byte Ed25519
/// signature, ignoring blank lines and `#` comment lines).
pub fn parse_signature_bytes(raw: &str) -> Result<[u8; 64]> {
    let token = raw
        .lines()
        .map(str::trim)
        .find(|line| !line.is_empty() && !line.starts_with('#'))
        .context("Release signature file is empty")?;
    let bytes = if token.len() == 128 && token.bytes().all(|b| b.is_ascii_hexdigit()) {
        decode_hex(token)?
    } else {
        base64::engine::general_purpose::STANDARD
            .decode(token)
            .context("Release signature is neither valid hex nor base64")?
    };
    bytes
        .try_into()
        .map_err(|_| anyhow!("Ed25519 signature must be exactly 64 bytes"))
}

/// Verifies an Ed25519 release signature against the canonical payload.
pub fn verify_release_signature(
    pubkey: &[u8; 32],
    tag: &str,
    asset: &str,
    size: u64,
    sha256_hex: &str,
    signature: &[u8; 64],
) -> Result<()> {
    let payload = canonical_release_payload(tag, asset, size, sha256_hex);
    let verifier = UnparsedPublicKey::new(&ED25519, pubkey);
    verifier
        .verify(&payload, signature)
        .map_err(|_| anyhow!("Release Ed25519 signature verification failed"))
}

/// Generates a new off-GitHub Ed25519 signing keypair and writes the PKCS#8 private key to `out`.
/// Returns the 64-char hex public key to embed in `PINNED_RELEASE_PUBKEY_HEX` or `GLIDE_RELEASE_PUBKEY`.
pub fn generate_signing_keypair(out: &Path) -> Result<String> {
    let rng = SystemRandom::new();
    let pkcs8 = Ed25519KeyPair::generate_pkcs8(&rng)
        .map_err(|_| anyhow!("Failed to generate Ed25519 signing keypair"))?;
    let kp = Ed25519KeyPair::from_pkcs8(pkcs8.as_ref())
        .map_err(|_| anyhow!("Generated Ed25519 PKCS#8 keypair failed validation"))?;
    let pub_hex = encode_hex(kp.public_key().as_ref());
    if let Some(parent) = out.parent().filter(|p| !p.as_os_str().is_empty()) {
        std::fs::create_dir_all(parent)?;
    }
    let encoded_priv = format!(
        "# GLIDE offline Ed25519 release signing private key (KEEP OFF GITHUB!)\n# pubkey={pub_hex}\n{}\n",
        base64::engine::general_purpose::STANDARD.encode(pkcs8.as_ref())
    );
    std::fs::write(out, encoded_priv)
        .with_context(|| format!("Failed to write private key to {}", out.display()))?;
    Ok(pub_hex)
}

/// Signs a built installer offline using a PKCS#8 private key file created by `generate_signing_keypair`,
/// writing `<installer>.sig` right beside it (or to `sig_out`).
pub fn sign_release_file(
    key_path: &Path,
    tag: &str,
    installer_path: &Path,
    sig_out: Option<&Path>,
) -> Result<(PathBuf, String)> {
    let raw_key = std::fs::read_to_string(key_path)
        .with_context(|| format!("Could not read signing key {}", key_path.display()))?;
    let b64 = raw_key
        .lines()
        .map(str::trim)
        .find(|l| !l.is_empty() && !l.starts_with('#'))
        .context("Signing key file is empty")?;
    let pkcs8 = base64::engine::general_purpose::STANDARD
        .decode(b64)
        .context("Signing key file is not valid base64 PKCS#8")?;
    let kp = Ed25519KeyPair::from_pkcs8(&pkcs8)
        .map_err(|_| anyhow!("Invalid Ed25519 PKCS#8 private key"))?;

    let meta = std::fs::metadata(installer_path)
        .with_context(|| format!("Could not stat installer {}", installer_path.display()))?;
    let size = meta.len();
    let asset = installer_path
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or(ASSET);
    let mut file = std::fs::File::open(installer_path)?;
    let mut hasher = Sha256::new();
    std::io::copy(&mut file, &mut hasher)?;
    let sha256_hex = format!("{:x}", hasher.finalize());

    let payload = canonical_release_payload(tag, asset, size, &sha256_hex);
    let sig = kp.sign(&payload);
    let sig_hex = encode_hex(sig.as_ref());

    let dest = sig_out
        .map(Path::to_path_buf)
        .unwrap_or_else(|| PathBuf::from(format!("{}.sig", installer_path.display())));
    let content = format!(
        "# glide-release-v1 tag={tag} asset={asset} size={size} sha256={sha256_hex}\n{sig_hex}\n"
    );
    std::fs::write(&dest, content)
        .with_context(|| format!("Could not write signature to {}", dest.display()))?;
    Ok((dest, sha256_hex))
}

fn encode_hex(bytes: &[u8]) -> String {
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        use std::fmt::Write;
        let _ = write!(&mut s, "{b:02x}");
    }
    s
}

fn decode_hex(s: &str) -> Result<Vec<u8>> {
    ensure!(s.len() % 2 == 0, "Hex string must have even length");
    let mut out = Vec::with_capacity(s.len() / 2);
    for chunk in s.as_bytes().chunks_exact(2) {
        let hex = std::str::from_utf8(chunk)?;
        out.push(u8::from_str_radix(hex, 16)?);
    }
    Ok(out)
}

#[derive(Deserialize)]
struct Release {
    tag_name: String,
    draft: bool,
    prerelease: bool,
    assets: Vec<Asset>,
}
#[derive(Deserialize)]
struct Asset {
    name: String,
    size: u64,
    digest: Option<String>,
}

struct Candidate {
    tag_name: String,
    version: Version,
    url: String,
    sig_url: String,
    size: u64,
    sig_size: u64,
    hash: String,
}

fn candidate(rel: Release) -> Result<Option<Candidate>> {
    if rel.draft || rel.prerelease {
        return Ok(None);
    }
    let version = Version::parse(rel.tag_name.strip_prefix('v').unwrap_or(&rel.tag_name))?;
    if !version.pre.is_empty()
        || !version.build.is_empty()
        || version <= Version::parse(env!("CARGO_PKG_VERSION"))?
    {
        return Ok(None);
    }
    let asset = rel
        .assets
        .iter()
        .find(|a| a.name == ASSET)
        .context("Release has no installer for this computer")?;
    ensure!(
        (1..=LIMIT).contains(&asset.size),
        "Unexpected installer size"
    );
    let sig_asset = rel
        .assets
        .iter()
        .find(|a| a.name == SIG_ASSET)
        .context("Release is missing detached Ed25519 signature (GLIDE-Setup.exe.sig)")?;
    ensure!(
        (1..=SIG_LIMIT).contains(&sig_asset.size),
        "Unexpected signature size"
    );
    let hash = asset
        .digest
        .as_deref()
        .and_then(|d| d.strip_prefix("sha256:"))
        .context("No GitHub SHA-256 digest")?;
    ensure!(
        hash.len() == 64 && hash.bytes().all(|b| b.is_ascii_hexdigit()),
        "Invalid installer digest"
    );
    Ok(Some(Candidate {
        tag_name: rel.tag_name.clone(),
        version,
        url: format!(
            "https://github.com/{REPO}/releases/download/{}/{ASSET}",
            rel.tag_name
        ),
        sig_url: format!(
            "https://github.com/{REPO}/releases/download/{}/{SIG_ASSET}",
            rel.tag_name
        ),
        size: asset.size,
        sig_size: sig_asset.size,
        hash: hash.to_ascii_lowercase(),
    }))
}

struct Pending {
    file: PathBuf,
    hash: String,
    version: Version,
}
static PENDING: parking_lot::Mutex<Option<Pending>> = parking_lot::Mutex::new(None);
static RESTART: AtomicBool = AtomicBool::new(false);

pub async fn check() -> Result<String> {
    static LOCK: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());
    let _guard = LOCK.lock().await;
    if let Some(p) = PENDING.lock().as_ref() {
        return Ok(format!("Version {} ready", p.version));
    }
    // Fail CLOSED when no off-GitHub Ed25519 public key is pinned in this build!
    let Some(pubkey) = pinned_release_pubkey()? else {
        return Ok(
            "Signed auto-updates require an off-GitHub signing key in this build. Check GitHub Releases manually."
                .into(),
        );
    };
    let client = reqwest::Client::builder()
        .https_only(true)
        .user_agent(concat!("GLIDE/", env!("CARGO_PKG_VERSION")))
        .timeout(Duration::from_secs(120))
        .build()?;
    let response = client
        .get(format!(
            "https://api.github.com/repos/{REPO}/releases/latest"
        ))
        .timeout(Duration::from_secs(15))
        .send()
        .await?;
    if response.status() == 404 {
        return Ok("No public release yet".into());
    }
    let Some(next) = candidate(response.error_for_status()?.json().await?)? else {
        return Ok("Up to date".into());
    };
    // 1. Download and verify the detached off-GitHub Ed25519 signature BEFORE downloading the installer!
    let sig_bytes_raw = client
        .get(&next.sig_url)
        .timeout(Duration::from_secs(15))
        .send()
        .await?
        .error_for_status()?
        .bytes()
        .await?;
    ensure!(
        sig_bytes_raw.len() as u64 == next.sig_size && sig_bytes_raw.len() as u64 <= SIG_LIMIT,
        "Unexpected signature file size"
    );
    let sig_text = std::str::from_utf8(&sig_bytes_raw).context("Signature file is not UTF-8")?;
    let signature = parse_signature_bytes(sig_text)?;
    verify_release_signature(&pubkey, &next.tag_name, ASSET, next.size, &next.hash, &signature)?;

    // 2. Download installer and verify exact byte size + SHA-256 matching the signed manifest!
    let dir = package::updates_dir()?;
    tokio::fs::create_dir_all(&dir).await?;
    let file = dir.join(format!("{}.download", std::process::id()));
    let mut response = client.get(next.url).send().await?.error_for_status()?;
    let mut out = tokio::fs::File::create(&file).await?;
    let mut sha = Sha256::new();
    let mut size = 0;
    while let Some(chunk) = response.chunk().await? {
        size += chunk.len() as u64;
        ensure!(size <= next.size, "Unexpected response size");
        sha.update(&chunk);
        out.write_all(&chunk).await?;
    }
    out.flush().await?;
    drop(out);
    let computed_hash = format!("{:x}", sha.finalize());
    ensure!(
        size == next.size && computed_hash == next.hash,
        "Update hash verification failed"
    );
    // Re-verify Ed25519 signature against the actually computed local digest before staging!
    verify_release_signature(&pubkey, &next.tag_name, ASSET, size, &computed_hash, &signature)?;

    let label = format!("Version {} ready (verified signature)", next.version);
    *PENDING.lock() = Some(Pending {
        file,
        hash: next.hash,
        version: next.version,
    });
    Ok(label)
}

pub fn ready() -> bool {
    PENDING.lock().is_some()
}
pub fn restart() {
    RESTART.store(true, Ordering::Release);
}
pub fn finish() -> Result<()> {
    let Some(next) = PENDING.lock().take() else {
        return Ok(());
    };
    install(next, RESTART.load(Ordering::Acquire))
}

#[cfg(target_os = "macos")]
fn install(next: Pending, restart: bool) -> Result<()> {
    let result = match package::installed_path() {
        Err(err) if restart => Err(err),
        Err(_) => Ok(()),
        Ok(target) => verify_file(&next.file, &next.hash)
            .and_then(|_| package::replace_bundle(&target, &next.file))
            .and_then(|_| if restart { package::launch(&target) } else { Ok(()) }),
    };
    let _ = std::fs::remove_file(next.file);
    result
}

#[cfg(windows)]
fn install(next: Pending, restart: bool) -> Result<()> {
    let target = package::installed_path()?;
    let installed = std::env::current_exe()? == target;
    if !installed && !restart {
        let _ = std::fs::remove_file(next.file);
        return Ok(());
    }
    if !installed {
        verify_file(&next.file, &next.hash)?;
        package::setup(&next.file, true)?;
        let _ = std::fs::remove_file(next.file);
        return Ok(());
    }
    replace_image(&target, &next.file, &next.hash, restart)
}

#[cfg(windows)]
fn replace_image(
    target: &Path,
    staged: &Path,
    hash: &str,
    restart: bool,
) -> Result<()> {
    verify_file(staged, hash)?;
    // Rename our own image on exit. Never overwrite another running application.
    let backup = target.with_extension("previous.exe");
    std::fs::rename(target, &backup)?;
    if let Err(err) = std::fs::rename(staged, target) {
        std::fs::rename(&backup, target)?;
        return Err(err.into());
    }
    if restart {
        if let Err(err) = package::launch_app(target) {
            std::fs::rename(&backup, target)?;
            return Err(err.into());
        }
    }
    Ok(())
}

fn verify_file(file: &Path, expected: &str) -> Result<()> {
    let mut input = std::fs::File::open(file)?;
    let mut hash = Sha256::new();
    std::io::copy(&mut input, &mut hash)?;
    ensure!(
        format!("{:x}", hash.finalize()) == expected,
        "Update changed after download"
    );
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn stable_upgrades_require_matching_asset_digest_and_signature_asset() -> Result<()> {
        let release = |tag: &str| Release {
            tag_name: tag.into(),
            draft: false,
            prerelease: false,
            assets: vec![
                Asset {
                    name: ASSET.into(),
                    size: 5,
                    digest: Some(format!("sha256:{}", "a".repeat(64))),
                },
                Asset {
                    name: SIG_ASSET.into(),
                    size: 160,
                    digest: None,
                },
            ],
        };
        assert!(candidate(release("v0.0.1"))?.is_none());
        assert!(candidate(release("v99.0.0-beta.1"))?.is_none());
        assert!(candidate(release(env!("CARGO_PKG_VERSION")))?.is_none());
        let ok = candidate(release("v99.0.0"))?.unwrap();
        assert!(ok.url.ends_with(&format!("/v99.0.0/{ASSET}")));
        assert!(ok.sig_url.ends_with(&format!("/v99.0.0/{SIG_ASSET}")));

        let mut no_digest = release("v99.0.0");
        no_digest.assets[0].digest = None;
        assert!(candidate(no_digest).is_err());

        // Missing detached Ed25519 signature asset MUST be rejected!
        let mut no_sig = release("v99.0.0");
        no_sig.assets.pop();
        assert!(candidate(no_sig).is_err());

        assert!(candidate(release("../other")).is_err());
        Ok(())
    }

    #[test]
    fn ed25519_release_signing_rejects_tampered_binary_wrong_tag_and_forged_key() -> Result<()> {
        let dir = std::env::temp_dir().join(format!("glide-ed25519-{}", std::process::id()));
        std::fs::create_dir_all(&dir)?;
        let key_path = dir.join("release.key");
        let other_key_path = dir.join("attacker.key");
        let installer = dir.join(ASSET);
        std::fs::write(&installer, b"legitimate-installer-bytes")?;

        let pub_hex = generate_signing_keypair(&key_path)?;
        let other_pub_hex = generate_signing_keypair(&other_key_path)?;
        let pubkey: [u8; 32] = decode_hex(&pub_hex)?.try_into().unwrap();
        let other_pubkey: [u8; 32] = decode_hex(&other_pub_hex)?.try_into().unwrap();

        let (sig_path, sha_hex) = sign_release_file(&key_path, "v3.0.0", &installer, None)?;
        let sig = parse_signature_bytes(&std::fs::read_to_string(&sig_path)?)?;
        let size = std::fs::metadata(&installer)?.len();

        // 1. Valid signature passes
        verify_release_signature(&pubkey, "v3.0.0", ASSET, size, &sha_hex, &sig)?;
        // 2. Compromised GitHub account substituting malicious bytes + matching SHA-256 fails!
        let evil_hash = format!("{:x}", Sha256::digest(b"malware-bytes"));
        assert!(verify_release_signature(&pubkey, "v3.0.0", ASSET, 13, &evil_hash, &sig).is_err());
        // 3. Version rollback / tag relabeling fails!
        assert!(verify_release_signature(&pubkey, "v3.0.1", ASSET, size, &sha_hex, &sig).is_err());
        // 4. Signature verified against wrong public key fails!
        assert!(verify_release_signature(&other_pubkey, "v3.0.0", ASSET, size, &sha_hex, &sig).is_err());

        std::fs::remove_dir_all(dir)?;
        Ok(())
    }

    #[cfg(windows)]
    #[test]
    fn update_rejects_tampering_and_restores_unlaunchable_replacements() -> Result<()> {
        let root = std::env::temp_dir().join(format!("glide-swap-{}", std::process::id()));
        std::fs::create_dir(&root)?;
        let current = root.join("glide.exe");
        let staged = root.join("release.download");
        let hash = format!("{:x}", Sha256::digest(b"next"));
        std::fs::write(&current, b"original")?;
        std::fs::write(&staged, b"corrupt")?;
        assert!(replace_image(&current, &staged, &hash, false).is_err());
        assert_eq!(std::fs::read(&current)?, b"original");
        std::fs::write(&staged, b"next")?;
        assert!(replace_image(&current, &staged, &hash, true).is_err());
        assert_eq!(std::fs::read(&current)?, b"original");
        std::fs::write(&staged, b"next")?;
        replace_image(&current, &staged, &hash, false)?;
        assert_eq!(std::fs::read(&current)?, b"next");
        std::fs::remove_dir_all(root)?;
        Ok(())
    }
}
