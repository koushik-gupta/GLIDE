# 05 — Cross-Device Transfer Architecture
## Peer Discovery, Pairing, File Transfer Protocol, Security, and Mobile PWA

> **Document class: future-phase design baseline.** Discovery, pairing, transfer and PWA content below are specifications, not current product capabilities. Consult the [audit report](./GESTUREFLOW_FULL_AUDIT_REPORT.md) for current evidence. Phase 0 documentation review was closed on 2026-10-28.

**Status:** 📋 PLANNED (Phase 15–18)  
**Last updated:** 2026-10-30  
**Audience:** Backend / Networking Engineers, Security Reviewers  
**Related docs:** [02_SYSTEM_ARCHITECTURE](./02_SYSTEM_ARCHITECTURE.md) · [10_RISK_AND_DECISIONS](./10_RISK_AND_DECISIONS.md)

> **Do not start this work before Phase 7 (State Machine) is stable.**  
> The transfer trigger depends on a functioning gesture state machine.

---

## 1. The Grab-Carry-Release Metaphor

The interaction model for file transfer mirrors physical object handling:

```
1. USER sees a file they want to send
2. USER makes a FIST gesture while cursor is over the file
   → System: cursor changes to "holding" indicator; file is "grabbed"
3. USER moves hand toward the target device
   → System: file visually "carries" with the cursor
4. USER opens palm (OPEN_PALM) when the cursor is over the target device
   → System: initiates file transfer to the selected device
5. Target device shows "Accept / Decline" prompt
6. On acceptance: file transfers over TLS
```

---

## 2. System State Machine: Transfer Layer

The transfer state machine runs in parallel with the gesture interaction state machine.

```
[TRANSFER_IDLE]
    ↓ FIST gesture detected while cursor is over a file/folder
[HOLDING]
    ↓ Cursor moves to device icon / device area
[CARRYING_FILE]
    meta: { filename, local_path, size, sha256 }
    ↓ OPEN_PALM gesture detected
[AIMING_AT_TARGET]
    ↓ User confirms target device (explicit UI confirmation)
[AWAITING_ACCEPT]
    — Remote device shows Accept/Decline prompt —
    ↓ Remote accepts
[TRANSFERRING]
    progress: { bytes_sent, total_bytes, percentage }
    ↓ Transfer complete + SHA-256 verified
[TRANSFER_COMPLETE]
    ↓ (auto-return after 3 seconds or user dismiss)
[TRANSFER_IDLE]

Alternative paths:
    [HOLDING] → NONE gesture (hand lost) → [TRANSFER_IDLE] (drop file)
    [CARRYING_FILE] → ESC key or FIST again → [TRANSFER_IDLE] (cancel)
    [AWAITING_ACCEPT] → timeout (30s) → [TRANSFER_IDLE]
    [AWAITING_ACCEPT] → Remote declines → [TRANSFER_IDLE]
    [TRANSFERRING] → network failure → [TRANSFER_ERROR]
    [TRANSFER_ERROR] → retry → [TRANSFERRING] | → give up → [TRANSFER_IDLE]
```

---

## 3. Peer Discovery: mDNS

### 3.1 Service Advertisement

Each GestureFlow instance (desktop or mobile PWA) advertises itself via mDNS when the transfer feature is enabled:

```
Service type: _gestureflow._tcp.local
Service name: GestureFlow-{device_name}
Port:         9878
TXT records:
  version=1.0
  device_id={uuid}             ← persistent UUID, generated on first run
  device_name=Koushik-Laptop   ← hostname or user-set name
  platform=windows             ← or "ios", "android", "pwa"
```

### 3.2 Discovery Implementation

```python
# Sender side (Python, using zeroconf library)
from zeroconf import ServiceBrowser, Zeroconf

class DeviceDiscovery:
    def __init__(self):
        self._zeroconf = Zeroconf()
        self._browser = ServiceBrowser(self._zeroconf, "_gestureflow._tcp.local.", self)
        self._discovered: dict[str, DeviceInfo] = {}

    def add_service(self, zeroconf, type_, name):
        info = zeroconf.get_service_info(type_, name)
        if info:
            device = DeviceInfo(
                name=info.properties.get(b"device_name", b"Unknown").decode(),
                uuid=info.properties.get(b"device_id", b"").decode(),
                host=str(info.parsed_addresses()[0]),
                port=info.port,
                platform=info.properties.get(b"platform", b"unknown").decode()
            )
            self._discovered[device.uuid] = device

    def remove_service(self, zeroconf, type_, name):
        # Remove from discovered list
        pass

    def devices(self) -> list[DeviceInfo]:
        return list(self._discovered.values())
```

### 3.3 Security Constraint on mDNS

mDNS has no built-in authentication. Anyone on the same LAN can see the service. Mitigations:
- mDNS advertisement is **OFF by default** — user must explicitly enable file sharing in settings
- Advertisement is active only while the transfer feature is in use, not 24/7
- Device selection requires explicit user confirmation (PIN pairing)

---

## 4. Device Pairing and Identity

### 4.1 Persistent Device Identity

Each GestureFlow installation generates a UUID on first run:

```rust
// In Rust daemon (daemon/src/identity.rs)
use uuid::Uuid;
use std::path::PathBuf;

pub fn get_or_create_device_id(data_dir: &PathBuf) -> String {
    let id_file = data_dir.join("device_id.txt");
    if id_file.exists() {
        std::fs::read_to_string(&id_file).unwrap().trim().to_string()
    } else {
        let id = Uuid::new_v4().to_string();
        std::fs::write(&id_file, &id).unwrap();
        id
    }
}
```

### 4.2 Device Name

Default: system hostname. User can override in settings. Name is included in mDNS TXT record and displayed on the receiver during transfer acceptance prompt.

### 4.3 Pairing: 6-Digit PIN

First-time connection between two devices requires PIN confirmation:

```
SENDER selects target device from discovered list
  → UI: "Waiting for PIN from [Target Device Name]..."

TARGET shows 6-digit PIN on screen
  → UI: "[Source Device Name] wants to connect. PIN: 847 291"

SENDER enters PIN
  → If PIN matches: devices are paired, session key derived via ECDH
  → If PIN wrong: reject, log attempt, rate limit (3 attempts max)

After pairing: devices stored in trusted list (UUID + ECDH public key)
Future transfers between trusted devices: no PIN required (but always Accept/Decline prompt)
```

### 4.4 ECDH Key Exchange

```
SENDER generates ephemeral ECDH key pair (X25519)
RECEIVER generates ephemeral ECDH key pair (X25519)
SENDER sends its public key to RECEIVER
RECEIVER sends its public key to SENDER
Both compute shared_secret = ECDH(their_private, other_public)
session_key = HKDF(shared_secret, salt=PIN + device_ids, length=32)
```

The session key is used for TLS session authentication. Forward secrecy is guaranteed by ephemeral keys.

---

## 5. File Transfer Protocol

### 5.1 Transport Stack

```
Application layer:  GestureFlow Transfer Protocol v1
Transport layer:    TLS 1.3 (mandatory — no plaintext fallback)
Network layer:      TCP (reliable, ordered delivery)
Physical layer:     Wi-Fi / Ethernet (LAN only)
```

### 5.2 Message Framing

All messages are length-prefixed: 4-byte big-endian uint32 (message length) followed by the message body (JSON or binary).

### 5.3 Transfer Sequence

```
1. SENDER opens TLS connection to RECEIVER at {host}:{port=9878}

2. SENDER sends TRANSFER_REQUEST:
   {
     "type": "TRANSFER_REQUEST",
     "sender_device_id": "...",
     "sender_device_name": "Koushik-Laptop",
     "filename": "report.pdf",
     "size_bytes": 2048576,
     "sha256": "abc123...",
     "mime_type": "application/pdf",
     "protocol_version": "1.0"
   }

3. RECEIVER shows Accept/Decline prompt to user:
   "[Koushik-Laptop] wants to send report.pdf (2.0 MB)"

4. RECEIVER sends TRANSFER_RESPONSE:
   {"type": "TRANSFER_RESPONSE", "accepted": true}
   or
   {"type": "TRANSFER_RESPONSE", "accepted": false, "reason": "user_declined"}

5. If accepted:
   a. RECEIVER sends READY
   b. SENDER streams file in 64KB chunks
   c. After all bytes sent, SENDER sends TRANSFER_DONE
   d. RECEIVER computes SHA-256 of received bytes
   e. RECEIVER sends INTEGRITY_CHECK:
      {"type": "INTEGRITY_CHECK", "sha256_match": true/false}
   f. If sha256_match=false: RECEIVER deletes file, error state

6. SENDER closes connection
```

### 5.4 Quarantine Directory

All received files are written to:
```
%USERPROFILE%\Downloads\GestureFlow_Received\
```

On mobile PWA, the browser's default download location is used.

- Files are NOT auto-opened after receipt
- User must explicitly navigate to the directory to access them
- Executable MIME types are blocked entirely (see Security Section 7)

---

## 6. Progress Reporting

During transfer, the sender UI must display:

```
Sending report.pdf to Koushik-Phone
████████████░░░░░░░░ 60% (1.2 MB / 2.0 MB)
Estimated time remaining: 8 seconds
[Cancel Transfer]
```

The receiver UI (desktop or PWA) must display:

```
Receiving report.pdf from Koushik-Laptop
████████████░░░░░░░░ 60% (1.2 MB / 2.0 MB)
[Cancel]
```

Progress is computed from bytes transferred / total bytes, updated every 0.5 seconds.

---

## 7. Security Architecture

### 7.1 Threat Model

| Threat | Probability | Impact | Mitigation |
|---|---|---|---|
| LAN eavesdropping of file bytes | Medium | High | TLS 1.3 mandatory — all bytes encrypted |
| MitM attack on first connection | Medium | High | PIN out-of-band verification |
| Malicious peer impersonating a trusted device | Low | High | ECDH public key stored per device; key mismatch → reject |
| Path traversal in filename | Medium | High | Sanitise filename — strip all directory components, allow only safe chars |
| Oversized file (storage exhaustion) | Low | Medium | Configurable size limit, default 500MB |
| Executable delivered as PDF (MIME spoofing) | Low | Very High | Block dangerous MIME types regardless of extension |
| Rate-limited DoS from malicious peer | Medium | Low | Max 3 transfer requests per 60 seconds per peer |

### 7.2 Non-Negotiable Security Requirements

Before the file transfer feature can be considered production-ready:

- [ ] TLS 1.3 mandatory — NO plaintext fallback at any point
- [ ] PIN pairing mandatory for first-time connections
- [ ] SHA-256 integrity check mandatory — delete file on mismatch
- [ ] Quarantine directory mandatory — files never auto-opened
- [ ] Executable MIME types blocked: `application/x-msdownload`, `application/octet-stream` (inferred .exe), `.dll`, `.bat`, `.ps1`, `.vbs`, `.scr`
- [ ] File size limit enforced before accepting transfer
- [ ] Path traversal: RECEIVER must sanitise the filename to basename only (`os.path.basename()`)
- [ ] Rate limiting per peer: 3 requests per 60 seconds

### 7.3 TLS Configuration

```rust
// In Rust daemon (using rustls)
// Self-signed certificate generated on first run
// TOFU: Trust On First Use — fingerprint stored per device
use rustls::{ClientConfig, ServerConfig};
// TLS 1.3 is the default in rustls — TLS 1.2 disabled explicitly
let server_config = ServerConfig::builder()
    .with_safe_default_cipher_suites()
    .with_safe_default_kx_groups()
    .with_protocol_versions(&[&rustls::version::TLS13])  // TLS 1.3 ONLY
    .unwrap()
    .with_no_client_auth()
    .with_single_cert(certs, key)
    .unwrap();
```

### 7.4 Filename Sanitisation

```python
import os, re

DANGEROUS_EXTENSIONS = {'.exe', '.dll', '.bat', '.ps1', '.vbs', '.scr', '.com', '.msi', '.cmd'}
SAFE_CHARS = re.compile(r'[^a-zA-Z0-9_\-\. ]')

def sanitise_filename(filename: str) -> str | None:
    # Strip directory components
    basename = os.path.basename(filename)
    # Check extension
    _, ext = os.path.splitext(basename)
    if ext.lower() in DANGEROUS_EXTENSIONS:
        return None  # Reject — signal security refusal to UI
    # Sanitise remaining characters
    safe = SAFE_CHARS.sub('_', basename)
    return safe if safe else 'received_file'
```

---

## 8. mDNS Firewall Notes

mDNS uses UDP port 5353 on multicast address 224.0.0.251. It may be:
- **Blocked by enterprise/university firewalls** — common in managed networks
- **Blocked by Windows Firewall** — if the GestureFlow installer doesn't add a firewall rule

**Fallback:** Provide a manual IP entry field in the device selection UI. User can enter the target device's local IP address directly.

---

## 9. Mobile Companion: Progressive Web App (PWA)

### 9.1 Architecture

The Rust daemon serves the mobile PWA over HTTPS on port 9878 (same port as file transfer, different path):

```
GET https://{laptop_ip}:9878/receive  → PWA HTML/JS/CSS
POST https://{laptop_ip}:9878/api/transfer  → File transfer API
WebSocket wss://{laptop_ip}:9878/ws/status  → Real-time transfer progress
```

The user connects to the PWA by:
1. Scanning a QR code displayed in the GestureFlow UI (contains the HTTPS URL)
2. Accepting the self-signed certificate warning (one-time)
3. The PWA is cached by the service worker for future visits

### 9.2 PWA Required Pages

| Route | Purpose |
|---|---|
| `/receive` | Main screen — "Waiting for incoming file..." status |
| `/receive/incoming` | Shows incoming file details + Accept/Decline buttons |
| `/receive/progress` | Shows transfer progress bar |
| `/receive/complete` | Shows "File received: filename.pdf" + download link |
| `/receive/error` | Shows error + retry option |

### 9.3 Service Worker

The PWA service worker caches the shell (HTML, CSS, JS, icons) so the UI displays even without network. Transfer requests are NOT cached — they always go to the network.

### 9.4 Browser Compatibility

| Browser | Support |
|---|---|
| Android Chrome | ✅ Full PWA support |
| iOS Safari | ✅ PWA support (limited install, but functional receive) |
| Android Firefox | ✅ Functional (no PWA install) |
| Desktop Chrome | ✅ Useful for desktop-to-desktop transfer |

---

## 10. Physical Spatial Targeting (Research Only — Phase 19)

**Current status:** DO NOT IMPLEMENT in V1 or V2 without formal validation.

Physical spatial targeting means: the user physically points their hand at a phone in the real world, and the system detects which device they are pointing at.

**Why it's hard:**
- A standard webcam is monocular — it cannot reliably estimate depth without additional hardware
- Monocular depth estimation (MiDAS, ZoeDepth) provides relative depth but not absolute coordinates with centimetre-level accuracy
- The phone's screen position is unknown to the laptop unless the phone advertises it

**ArUco Approach (Phase 19 experiment):**
- Phone displays an ArUco marker on its screen
- Laptop camera detects the marker
- OpenCV `solvePnP()` computes the marker's 3D position relative to the camera
- Expected accuracy: <10cm at 1m distance (validation required)

**Decision criterion:** Only invest in this if Phase 19 experiment shows <10cm accuracy at 1m. If not, retain explicit device list selection for V2.

---

*Document 05 of 11 — See [00_INDEX.md](./00_INDEX.md) for the full library*
