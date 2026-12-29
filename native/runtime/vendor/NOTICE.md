# Third-party source

GLIDE includes local copies of the version 4.0.0 core, voice, UIA, cursor, providers and agent crates and the app's voice installer by Ali Sharjeel. Source revision `29e81129943d42b6c1fea3a8dadc5460db982168` is recorded for provenance only. The original archive SHA-256 was 5d6b1a86fa7c8633ff5bfc25d6d1baf000b9e779e060a7926a49d5f8fbaab8f4.

The observation ring, its tests and the read-only foreground observation method were adapted from revision `6f85d31b860855f4b727c974d6785400f7b89407` by the same author. GLIDE scopes observation to active verification and adapts the harness dispatch and executor wait logic to its private worker protocol. The execution gate and task record match this revision after crate renaming.

GLIDE adds a hosted execution backend to the agent harness. It uses the shared task lifecycle and controller with a private planning and verification protocol.

The upstream workspace declares MIT and names Ali Sharjeel as author. GLIDE includes the standard [MIT terms](LICENSE-MIT) with that attribution. The pinned revision has no standalone project license file and the crate manifests do not explicitly inherit the workspace license. Confirm the scope with the author before distributing a release. Keep these notices with copies.

The [reference directory](../../reference/) carries the additional desktop, example and integration test sources outside the build. The local workspace omits unused Rune git dependencies. The installer moved from crates/glide-app/src/install.rs to installer/install.rs. The Rust source files were unchanged at import. GLIDE renamed the crates, adapted the branding and storage paths, and added a bounded CPAL microphone bridge in glide-voice/src/capture.rs.

Inter Regular and SemiBold are bundled under the [SIL Open Font License 1.1](assets/fonts/Inter-LICENSE.txt), copyright 2016 The Inter Project Authors. The speech models and native inference runtimes have separate terms and are downloaded independently when requested.
