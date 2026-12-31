# Third-party source

GLIDE vendors Ali Sharjeel's version 5.0.0 core, voice, UIA, cursor, providers and agent crates, plus the desktop application's installer, voice routing, confirmation and MCP modules. Source revision `82c4ce481fbc709f844e429058b8807dd9a30c32` is recorded for provenance. Windows speech output, playback, pointer context, language handling, task queuing and related runtime updates use revision 175d028da7327cb397196fddd0894164fd812a80 from the same project. Keep the original [MIT license and copyright notice](LICENSE-MIT) with redistributed copies.

The local workspace adapts crate names, storage paths and dependencies. GLIDE integrates microphone capture, session steering, privacy exclusions and process cleanup with its private worker protocol. The hosted backend remains available for compatibility. The [reference directory](../../reference/) contains older app and example sources outside the build.

Inter Regular and SemiBold are bundled under the [SIL Open Font License 1.1](assets/fonts/Inter-LICENSE.txt), copyright 2016 The Inter Project Authors. The speech models and native inference runtimes have separate terms and are downloaded independently when requested.
