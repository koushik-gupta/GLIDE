# Additional Rust sources

These adapted sources by Ali Sharjeel complete the Rust source set at revision `29e81129943d42b6c1fea3a8dadc5460db982168`. See the [source notice](../runtime/vendor/NOTICE.md) and [MIT license](../runtime/vendor/LICENSE-MIT).

The six libraries and voice installer used by GLIDE live in [runtime/vendor](../runtime/vendor/). The remaining desktop integration, examples and test fixtures live here, with names and paths adapted for GLIDE. This directory is outside the Cargo build. It is a source reference, not a second installed application. It does not start another microphone, run an updater, connect accounts or expose an HTTP server. Packaging resources and standalone app dependencies are not bundled here.
