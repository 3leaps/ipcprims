# Changelog

All notable changes to this project are documented in this file.

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
This project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

> **Purge policy**: This file retains the **latest 10 releases** in reverse chronological order.
> Older entries are archived to `docs/releases/v<semver>.md` and removed from this file.
> For individual release summaries, see `RELEASE_NOTES.md`.

---

## [Unreleased]

## [0.2.7] — 2026-12-11

Patch release superseding `v0.2.6` (unpublished tag) with release-workflow tag verification and shell-formatting fixes; carries forward all `v0.2.6` security, macOS peer evidence, and tooling updates.

### Fixed

- `scripts/verify-pinned-tag.sh` now resolves `RELEASE_DECERNOR_BIN` from `IPCPRIMS_DECERNOR_BIN` via `scripts/release-decernor.sh` when called directly by release workflows (`release.yml`, `registry-publish.yml`, `typescript-napi-prebuilds.yml`).
- Made three multi-line conditionals in release scripts format identically across `shfmt` versions, and documented `NPM_CONFIG_OTP` for `make release-check-npm-trust` in `RELEASE_CHECKLIST.md`.

## [0.2.6] — 2026-12-09

Patch release refreshing workspace dependencies for security advisories, adding macOS peer evidence parity, hardening CI/release workflows to read-only provenance tooling, and declaring repository taxonomy metadata.

### Changed

- Refreshed compatible Rust lockfile dependencies: `serde_json` (`RUSTSEC-2026-0649`, `RUSTSEC-2026-0650`, peer/FFI/schema/CLI JSON parsing); `rustls` (`RUSTSEC-2026-0346`, `RUSTSEC-2026-0347`, `RUSTSEC-2026-0348`, `RUSTSEC-2026-0349`), `rustls-webpki` (`RUSTSEC-2026-0382`), `webpki-root-certs` (`RUSTSEC-2026-0383`), `url` (`RUSTSEC-2026-0592`), and `RUSTSEC-2026-0285` on the `schema` HTTP-resolver path; `tokio` (`RUSTSEC-2026-0386`) on the `async` feature path; `rustix` (`RUSTSEC-2026-0486`) on the CLI path; and non-yanked `pin-project-lite` and `yoke-derive`.
- macOS sync and async Unix streams now return peer uid/gid/pid from `getpeereid` and `LOCAL_PEERPID` when all three are available. Previously `peer_credentials()` returned `None` on macOS; it still returns `None` if the pid cannot be observed. Linux tuple behavior is unchanged.
- Added typed `peer_evidence()` to Rust streams and peers with source, optional pid, and explicit unavailable reason. Peer evidence is not authentication. Windows remains unavailable.
- Go module minimum version moved from Go 1.21 to Go 1.26.0 (`bindings/go/ipcprims` and root `go.mod`), and embedded LTO bitcode sections are stripped from `libipcprims_ffi.a` archives for Go 1.27+ cgo compatibility.
- Refreshed CI runner, container, and toolchain pins: host builds (macOS, Windows, TypeScript prebuilds) use Rust 1.98.1 (`MSRV` 1.88.0), while container-built Linux CLI and FFI artifacts use Rust 1.94.1 inside `goneat-tools-runner-glibc` v0.5.17 (preserving the `GLIBC_2.17` ABI floor).
- Hardened GitHub Actions workflows to read-only (`permissions: contents: read`) with isolated npm OIDC publishing (`registry-publish.yml`) and ported operator-driven release provenance tooling.
- Added `.fulmen/repo.yaml` repository class declaration (`class: prims`, `profile: A`, `leaf: true`) and `scripts/deps-check.sh` leaf dependency guard in `Makefile` and CI.
- Corrected the state of organization in the license trailer (North Carolina LLC).

## [0.2.5] — 2026-08-25

Patch release for TypeScript package interoperability and SchemaRegistry guidance.

### Changed

- **TypeScript package exports**: the package now provides explicit CommonJS and ESM entrypoints with matching declarations, including ESM named imports.
- **SchemaRegistry documentation**: added configuration, strict-mode, directory-loading, peer-integration, and TypeScript usage guidance.

### Compatibility

- CommonJS `require()` support remains available. The TypeScript package continues to require Node.js 20+.
- No wire format, peer transport, or SchemaRegistry runtime behavior changed in this release.

## [0.2.4] — 2026-08-21

Patch release for a compatible Rust lockfile refresh, including `h2` 0.4.18 on the schema HTTP resolver path.

### Changed

- **Rust lockfile**: refreshed compatible crate versions. `h2` moved 0.4.15 → 0.4.18 on the `jsonschema` → `reqwest` schema HTTP resolver path. This is not a change to the UDS/named-pipe peer transport.
- **Go prebuilts**: Go Bindings Prep is required for this cut even when FFI source is unchanged, because the workflow builds `--locked` against the workspace graph.

### Notes

- This fixes repo-built artifacts and CI. Downstream Rust consumers with their own `Cargo.lock` are not forced to take the new `h2`.
- `jsonschema` remains 0.46.10. rustls remains 0.23.x. napi remains 2.16.x.

### Known Issues

- **NAPI-RS major update deferred**: `@napi-rs/cli` 3.x and Rust `napi`/`napi-derive` 3.x remain on the 2.x line.
- **Transitive dep duplication**: `getrandom` (0.2 + 0.3) and `hashbrown` (0.16 + 0.17) remain via the current `jsonschema`/HTTP/TLS graph. `syn` 2.x and 3.x both appear as proc-macro crates.

## [0.2.3] — 2026-07-07

Fast-follow release for dependency hygiene, MSRV alignment, and TypeScript runtime floor cleanup after v0.2.2.

### Changed

- **MSRV policy**: Rust MSRV moved to 1.88.0 across the workspace and CI MSRV gates, aligning core crates with the existing N-API toolchain floor.
- **Schema validation dependency**: `jsonschema` moved from 0.41 to 0.46.10 with explicit `resolve-http`, `resolve-file`, and `tls-ring` features. This keeps the ring-backed TLS posture while taking validation/reference correctness fixes.
- **TypeScript runtime floor**: Published package engine floor moved from Node.js 18+ to Node.js 20+; TypeScript config updated for TypeScript 6.
- **TypeScript dev dependencies**: `@types/node` aligned to the Node 20 supported runtime line; TypeScript moved to 6.0.3.

### Fixed

- **CLI envinfo**: Dependency report now identifies `jsonschema` as 0.46.

### Known Issues

- **NAPI-RS major update deferred**: `@napi-rs/cli` 3.x and Rust `napi`/`napi-derive` 3.x are not source/workflow-compatible with the current binding scripts. They remain on the 2.x line for v0.2.3.
- **Transitive dep duplication**: `getrandom` (0.2 + 0.3) and `hashbrown` (0.16 + 0.17) remain via the current `jsonschema`/HTTP/TLS graph. No functional impact.

## [0.2.2] — 2026-07-06

### Breaking Change

- **Token-bearing handshake wire format**: Token-bearing handshakes now encode `auth_token` as bytes rather than a UTF-8 string. No-auth peers remain compatible, but older token-authenticated peers that send string tokens fail closed. Token-authenticated peers should upgrade both sides together.

### Added

- **TypeScript async peer surface**: `AsyncPeer`, `AsyncListener`, `recvAsync`, `recvOnAsync`, async channel receivers, and promise-based send/ping/shutdown backed by Rust `AsyncPeer`; includes `AbortSignal` cancellation for pending receives and Node/Bun timer-liveness coverage.
- **Auth token byte contract**: Rust handshake, C ABI, Go, and TypeScript bindings now carry auth tokens as opaque bytes with zeroizing storage, explicit server-side retrieval, and a dedicated zeroizing free path for FFI token buffers.

## [0.2.1] — 2026-04-04

Windows named pipe transport (sync + async), CI/releng expansion, and developer experience improvements.

### Added

- **Windows named pipes (sync)**: `NamedPipeListener` and `NamedPipeStream` replace the `Unavailable` placeholder in `ipcprims-transport`; peer connect/listen paths wired to named pipes on Windows
- **Windows named pipes (async)**: `AsyncNamedPipeStream` transport wrapper; async peer/platform gates lifted so `AsyncPeer`/`AsyncPeerListener`/`async_connect` compile and work on Windows
- **Named pipe timeouts**: Overlapped I/O enforcement of read/write timeouts on Windows named pipes, with timeout reset/clamp tests
- **Named pipe access control**: Owner-only DACL for Windows named-pipe listener instances (aligns with Unix 0o600 semantics)
- **Windows test coverage**: Multi-client reconnect, DACL verification, async transport roundtrip, timeout behavior, peer unsupported-behavior tests
- **Windows CLI dogfood**: `cli-matrix.sh` supports Windows named pipe paths with retry helper and explicit process tracking
- **Windows CI/releng**: `windows-test`, `windows-test-async`, `windows-dogfood` jobs in CI; Windows CLI build jobs (x64 + arm64) in release workflow
- **Dev tooling**: `make doctor-env` target for environment diagnostics; `make check-unix-clippy` for cross-host lint coverage of Unix-gated code
- **Documentation**: `docs/guides/windows-dev-setup.md`, `docs/guides/windows-arm64-rough-edges.md`, `docs/guides/npm-publishing.md`
- **Roles**: `devrev` role definition for code review agents

### Changed

- **Peer disconnect handling**: `BrokenPipe` and `ConnectionReset` frame errors classified as `Disconnected` (not `Fatal`) — fixes echo server exit on Windows pipe closure
- **CI windows-cross-check**: Scoped to foundation crates (`ipcprims-transport`, `ipcprims-frame`) to match local `make check-windows*` targets
- **npm publish**: Idempotent — skips already-published versions; OIDC npmrc fix ported from sysprims; registry API used for package verification
- **cbindgen**: 0.29.0 → 0.29.2; header refreshed

### Fixed

- **RUSTSEC-2026-0049**: `rustls-webpki` 0.103.9 → 0.103.10 (CRL distribution point matching)
- **npm publish E404**: `setup-node` `always-auth=true` override fixed by writing clean `NPM_CONFIG_USERCONFIG`
- **Windows prepush**: Unix-gated clippy paths caught via `make check-unix-clippy` on Windows hosts
- **Named pipe write-timeout test**: Handle `Ok(0)` to prevent infinite loop on pipe close

### Known Issues

- **Transitive dep duplication**: `getrandom` (0.2 + 0.3) and `windows-sys` (0.60 + 0.61) via `jsonschema` dep tree. No functional impact.

## [0.2.0] — 2026-02-26

Tokio-native async API on Unix (UDS), MSRV consistency fixes, and dev tooling improvements.

### Added

- **Async (Tokio, Unix-only)**: `ipcprims-transport` async UDS transport (`AsyncUnixDomainSocket`, `AsyncIpcStream`), `ipcprims-frame` async codec (`IpcCodec` for `tokio_util::codec::Framed*`), and `ipcprims-peer` async peer API (`AsyncPeer` with split Tx/Rx). (feature: `async`)
- **Async test hardening**: `tokio_util::codec::Framed` integration test for `IpcCodec`, oversize-length rejection regression test, and async UDS hardening parity tests.
- **AsyncPeer cancellation**: optional external `CancellationToken` wiring for structured shutdown, and reader task cancellation on drop (prevents leaked background read tasks).
- **Dev tooling**: `scripts/commit-template-ai.txt` helper for correct AI-assisted commit trailers.
- **Makefile**: `check-windows`, `check-windows-msvc`, `check-windows-gnu`, `check-windows-arm64-msvc` targets for local Windows target `cargo check` (no link) of core crates — mirrors CI `windows-cross-check` with `RUSTFLAGS="-Dwarnings"`.
- **CI MSRV**: tag-triggered `msrv-matrix.yml` workflow for release-time MSRV confirmation (Linux/macOS/Windows).
- **ADR-0001**: accepted design decision for async peer receive model (arrival-ordered global queue vs per-channel fanout).

### Changed

- **PeerConfig**: added `enable_any_delivery` (async-only; defaults to enabled) to allow construction-time disabling of the arrival-ordered `any_rx` queue for channel-only consumers.
- **MSRV policy**: README badge updated to `1.85+`; core crate MSRV remains 1.85.0; `ipcprims-napi` overrides to 1.88.0 (napi-build requirement).
- **Makefile**: added `make msrv` target for local MSRV verification (excludes `ipcprims-napi`).

### Fixed

- **AsyncPeer**: reader task now cancels on drop (fixes resource leak for background read tasks).
- **MSRV alignment**: envinfo test fixture updated to 1.85.0; NAPI Cargo.toml override documented.

## [0.1.2] — 2026-02-15

Release pipeline: multi-platform FFI build matrix, SBOM generation, and structured draft releases — matching the sysprims/docprims release pattern.

### Changed

- **release.yml**: Complete rewrite from 4-job skeleton to 14 release-specific jobs (35 total including CI call) — multi-platform FFI builds, cbindgen header, CycloneDX SBOM, FFI bundle packaging, and draft GitHub release with platform matrix table
- **ipcprims-peer**: cfg-gated Unix-specific imports behind `#[cfg(unix)]` so `ipcprims-ffi` compiles on Windows targets; non-Unix builds return explicit `Unsupported` errors (no fake runtime support)

### Fixed

- **release.yml known issue**: Resolved the v0.1.1 known issue — release pipeline now produces full multi-platform FFI bundles instead of the minimal skeleton

### Known Issues

- **Go prebuilt libs**: Not yet populated — `go-bindings.yml` must run before tagging to create prebuilt libs PR. Tracked as v0.1.2 pre-tag checklist item (d4-02).
- **Transitive dep duplication**: `getrandom` (0.2 + 0.3) and `windows-sys` (0.60 + 0.61) via `jsonschema` dep tree. No functional impact.

## [0.1.1] — 2026-02-15

Infrastructure release: cross-language binding scaffolds (FFI, Go, TypeScript) and CI/release pipeline maturation.

### Added

- **ipcprims-ffi**: C-ABI crate with `staticlib` + `cdylib` outputs; exports for init, listener, peer, frame, schema; `cbindgen`-generated header (`be2dd5d`)
- **Go bindings**: CGo module at `bindings/go/ipcprims` with Listener, Peer, SchemaRegistry; stub FFI bridge for platforms without prebuilt libs (`965fbf1`)
- **TypeScript bindings**: NAPI-RS package `@3leaps/ipcprims` at `bindings/typescript` with Listener, Peer, SchemaRegistry; 5-platform prebuild matrix (`319d037`)
- **CI**: `windows-cross-check` job — `cargo check` for 3 Windows targets (msvc x64, gnu x64, msvc arm64) without SDK
- **CI**: `test-musl` job — build + test on `x86_64-unknown-linux-musl`
- **CI**: `ffi` job — cbindgen header generation + C smoke test (Linux, macOS)
- **CI**: `go-bindings` job — Go build + lint + test (Linux, macOS)
- **CI**: `typescript-bindings` job — NAPI build + test + typecheck (Linux, macOS)
- **Workflows**: `go-bindings.yml` — multi-platform FFI build pipeline with PR creation for prebuilt libs
- **Workflows**: `typescript-bindings.yml` — cross-platform test matrix (4 OS + Alpine musl)
- **Workflows**: `typescript-napi-prebuilds.yml` — build `.node` prebuilds for 5 platforms via zig cross-compilation
- **Workflows**: `typescript-publish-npm.yml` — OIDC trusted publishing to npm
- **Release scripts**: download, upload, checksum scripts now handle FFI bundles, C headers, and SBOM artifacts
- **Go workspace**: root `go.mod` + `go.work` for repo-level Go tooling compatibility
- **actionlint config**: `.github/actionlint.yaml` with self-hosted runner labels

### Changed

- **RELEASE_CHECKLIST.md**: Added Go bindings pre-tag workflow and TypeScript post-signing publish steps
- **Makefile**: Binding workflow instructions replace v0.2.0 stubs
- **cbindgen.toml**: Updated from placeholder to production configuration for ipcprims-ffi

### Fixed

- FFI `map_peer_error` match exhaustiveness under Cargo workspace feature unification (`error.rs`)
- FFI `ipc_schema_registry_free` needless-return lint under conditional compilation (`schema.rs`)
- TypeScript test file: replaced `any` types with typed interfaces (`ipcprims.test.ts`)
- TypeScript loader: replaced `&&` chain with optional chaining (`index.js`)
- goneat assess config: disabled shellcheck, added Go linting note (sysprims parity)

### Known Issues

- **Async API**: Feature flags declared but no async code exists. Planned for v0.2.0.
- **Transitive dep duplication**: `getrandom` (0.2 + 0.3) and `windows-sys` (0.60 + 0.61) via `jsonschema` dep tree. No functional impact.
- **release.yml**: Still uses minimal v0.1.0 skeleton (validate + create release). Multi-platform build matrix planned for v0.1.2.
- **Go prebuilt libs**: Not yet populated — `go-bindings.yml` workflow creates the PR. Stub bridge compiles but FFI calls return `ErrFFIUnavailable` without prebuilts.

## [0.1.0] — 2026-02-13

First functional release. Transport, framing, schema validation, peer management, and CLI.

### Added

- **ipcprims-transport**: Unix domain socket transport with bind/accept/connect, hardened default permissions (0o600), automatic socket cleanup on drop (`aff997d`, `5557234`)
- **ipcprims-frame**: Length-prefixed wire format codec (`[magic:2][length:4 LE][channel:2 LE][payload]`), sync FrameReader/FrameWriter with partial-read handling and configurable timeouts (`aff997d`)
- **ipcprims-frame**: Built-in channel constants (CONTROL=0, COMMAND=1, DATA=2, TELEMETRY=3, ERROR=4) with user-defined range 256-65535 (`aff997d`)
- **ipcprims-schema**: JSON Schema 2020-12 validation via SchemaRegistry with strict mode, directory loading, symlink rejection, and file-size limits (`46fa086`)
- **ipcprims-peer**: Handshake protocol over CONTROL channel with version negotiation, channel intersection, and optional auth token (`3e50d00`)
- **ipcprims-peer**: Peer API with send/recv/recv_on/request patterns, bounded per-channel buffering, control flood protection, ping/pong, graceful shutdown (`67c0da0`)
- **ipcprims (CLI)**: P0 commands — `listen`, `send`, `echo`, `version` with `--format json|table|pretty|raw` output and rsfulmen-aligned exit codes (`33ea05a`)
- **ipcprims (CLI)**: P1 commands — `info`, `doctor`, `envinfo`, `version --extended` with build provenance (`f1bff63`)
- **ipcprims (CLI)**: `send --wait` with `--wait-timeout` and ERROR channel negotiation (`175319f`)
- **ipcprims (CLI)**: `echo --validate` with JSON error payloads on ERROR channel (`e6124dd`)
- Examples: `echo-server` and `multi-channel` in umbrella crate (`39ed82f`)
- Dogfooding infrastructure: `scripts/dogfood/cli-matrix.sh`, guide at `docs/guides/cli-dogfooding.md`, `make dogfood-cli` target (`64d7b92`)
- Decision records: DDR-0001 (transport scope), DDR-0002 (CLI precepts), SDR-0001 through SDR-0005 (security boundaries) (`5c92612`, `7c8869d`, `9220e93`)
- Architecture overview at `docs/architecture.md` (`5c92612`)
- CI/CD: GitHub Actions workflows for CI and release, Makefile with quality gates (`f084488`)
- Agentic roles: devlead, deliverylead, secrev, qa, releng, cicd, infoarch (`5557234`, `39ed82f`)

### Fixed

- FrameReader now propagates WouldBlock as IO error instead of retrying unconditionally, restoring Peer timeout semantics on macOS (`175319f`)
- `send --wait` negotiates ERROR channel for validation error responses (`175319f`)
- `echo --validate` sends schema error payloads on ERROR channel and continues serving (`e6124dd`)
- `send --wait` receives on sent channel via `recv_on` instead of any channel (`e6124dd`)
- Auth token no longer exposed via `handshake_result()` accessor; requires explicit `take_client_auth_token()` (`044a23a`)
- Auth token redacted from Debug output of HandshakeResult (`32dab4d`)
- Schema directory loading hardened: symlink rejection, file-size cap, schema-count cap (`bd428fb`)
- Windows file-identity check added for schema loader race hardening (`691067b`)
- Peer and transport defaults hardened per SDR-0002 (`9c4b213`)
- Build target triple exported for `envinfo` via build.rs (`7d94887`)
- Envinfo version test made dynamic via CARGO_PKG_VERSION (`67a70df`)
- Doctor non-Unix platform transport check made explicit (`67a70df`)

### Known Issues

- Async feature flags (`async`) are declared across crates but no async code exists yet. Planned for v0.2.0.
- Transitive dependency duplication: `getrandom` (0.2 + 0.3) and `windows-sys` (0.60 + 0.61) via `jsonschema` dependency tree. No functional impact; tracked for supply chain awareness.
- `cbindgen.toml` is present as a placeholder; the `ffi/` crate does not exist yet. Shipped in v0.1.1.

[Unreleased]: https://github.com/3leaps/ipcprims/compare/v0.2.7...HEAD
[0.2.7]: https://github.com/3leaps/ipcprims/compare/v0.2.6...v0.2.7
[0.2.6]: https://github.com/3leaps/ipcprims/compare/v0.2.5...v0.2.6
[0.2.5]: https://github.com/3leaps/ipcprims/compare/v0.2.4...v0.2.5
[0.2.4]: https://github.com/3leaps/ipcprims/compare/v0.2.3...v0.2.4
[0.2.3]: https://github.com/3leaps/ipcprims/compare/v0.2.2...v0.2.3
[0.2.2]: https://github.com/3leaps/ipcprims/compare/v0.2.1...v0.2.2
[0.2.1]: https://github.com/3leaps/ipcprims/compare/v0.2.0...v0.2.1
[0.2.0]: https://github.com/3leaps/ipcprims/compare/v0.1.2...v0.2.0
[0.1.2]: https://github.com/3leaps/ipcprims/compare/v0.1.1...v0.1.2
[0.1.1]: https://github.com/3leaps/ipcprims/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/3leaps/ipcprims/releases/tag/v0.1.0
