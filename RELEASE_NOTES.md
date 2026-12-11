# Release Notes

> **Purge policy**: This file retains the **latest 3 releases** in reverse chronological order.
> Older entries are archived to `docs/releases/v<semver>.md` and removed from this file.
> For the complete changelog, see `CHANGELOG.md`.

---

## v0.2.7 — 2026-12-11

Patch release superseding unpublished `v0.2.6` tag with release-workflow tag verification and shell-formatting fixes; ships all `v0.2.6` security, macOS peer evidence, and tooling updates (Go module retains `bindings/go/ipcprims/v0.2.6`).

### Highlights

- **Release workflow tag verification**: `scripts/verify-pinned-tag.sh` now resolves `RELEASE_DECERNOR_BIN` from `IPCPRIMS_DECERNOR_BIN` when invoked directly by release workflows.
- **Shell formatting & checklist**: Aligned release-script conditionals across `shfmt` versions and documented `NPM_CONFIG_OTP` for `make release-check-npm-trust`.
- **Carried forward from v0.2.6**: Full Rust lockfile advisory refresh, macOS `peer_credentials()` / `peer_evidence()` parity (peer evidence is an observation, not authentication), Go 1.26.0 + LTO-bitcode-stripped archives (`bindings/go/ipcprims/v0.2.6`), read-only workflows, `.fulmen/repo.yaml` + leaf dependency guard, and North Carolina LLC license trailer.

Full release details: [docs/releases/v0.2.7.md](docs/releases/v0.2.7.md)

---

## v0.2.6 — 2026-12-09

Patch release refreshing workspace dependencies for security advisories, adding macOS peer evidence parity, hardening CI/release workflows to read-only provenance tooling, and declaring repository taxonomy metadata.

### Highlights

- **Security lockfile refresh**: Updated compatible Rust dependencies (`serde_json`, `rustls`, `rustls-webpki`, `webpki-root-certs`, `url`, `tokio`, `rustix`, and non-yanked `pin-project-lite`/`yoke-derive`). The TLS/HTTP advisories apply to the optional `schema` HTTP-resolver path, not the UDS/named-pipe peer transport.
- **macOS peer evidence parity**: `peer_credentials()` now returns `Some((uid, gid, pid))` on macOS when `getpeereid` and `LOCAL_PEERPID` succeed, alongside the additive typed `peer_evidence()` accessor. Peer evidence is an observation, not authentication.
- **Go 1.26.0 & Go 1.27+ cgo compatibility**: Bumped minimum Go version to 1.26.0 and stripped embedded LTO bitcode from `libipcprims_ffi.a`.
- **Read-only workflows, release provenance, & repo declaration**: Hardened all GitHub Actions workflows to `permissions: contents: read`, ported release provenance tooling, added `.fulmen/repo.yaml` + `scripts/deps-check.sh`, and corrected the license trailer (North Carolina LLC).

### Compatibility

- **Rust / Go / Node**: MSRV remains 1.88.0; Go minimum is now 1.26.0; Node.js floor remains 20+; Linux `GLIBC_2.17` ABI floor is preserved.
- **Downstream lockfiles**: Refreshing `Cargo.lock` updates repo-built artifacts and CI; downstream Rust consumers with their own `Cargo.lock` should run `cargo update`.

### Known Issues

- **NAPI-RS major update deferred**: `@napi-rs/cli` 3.x and Rust `napi`/`napi-derive` 3.x remain on 2.x.

Full release details: [docs/releases/v0.2.6.md](docs/releases/v0.2.6.md)

---

## v0.2.5 — 2026-08-25

Patch release for TypeScript package interoperability and SchemaRegistry guidance.

### Highlights

- **CommonJS and ESM entrypoints**: `@3leaps/ipcprims` now exposes explicit conditional exports with matching declaration files. ESM consumers can use named imports while CommonJS `require()` remains supported.
- **SchemaRegistry guide**: new documentation covers configuration defaults, strict-mode behavior, safe directory loading, Rust peer integration, CLI validation, and standalone TypeScript validation.

### Compatibility

- **Node.js**: the TypeScript package continues to require Node.js 20+.
- **Runtime behavior**: no wire format, peer transport, or SchemaRegistry runtime behavior changed.

### Known Issues

- **NAPI-RS major update deferred**: `@napi-rs/cli` 3.x and Rust `napi`/`napi-derive` 3.x remain on 2.x.

Full release details: [docs/releases/v0.2.5.md](docs/releases/v0.2.5.md)
