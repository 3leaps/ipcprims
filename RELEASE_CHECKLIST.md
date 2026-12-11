# Release Checklist

This document walks maintainers through the build, sign, and publish ceremony for each `ipcprims` release. CI workflows hold read-only repository permissions (`contents: read`) and never create, edit, or publish GitHub releases; the maintainer verifies, signs, creates the draft, and promotes the immutable release locally.

## Prerequisites

- GPG and minisign installed (`make doctor` / `make doctor-release` verifies host tool minimums)
- Signing keys configured (`docs/security/README.md`)
- `gh` CLI authenticated against `github.com`
- `limensafe` installed and `LIMENSAFE_CATALOG_PATH` exported to an external catalog file outside the repository (the PR final and release preflight gates require it; `make surface-scan` skips when unset)
- Pinned `yamlprims` CLI matching `config/yamlprims-cli.txt`, exported via `IPCPRIMS_YAMLPRIMS_BIN` (absolute path; no `PATH` fallback). Post-tag targets run from the detached tag checkout, so the binary must match the **tag's** `config/yamlprims-cli.txt`
- Pinned `decernor` CLI (`>= 0.1.8`) exported via `IPCPRIMS_DECERNOR_BIN` (absolute path; no `PATH` fallback)
- All feature PRs for this release merged to `main`

## 1. Pre-Release Preparation

### Release Tag Environment (Once per Release Shell)

Release targets that read the tag require `IPCPRIMS_RELEASE_TAG` and refuse a bare `RELEASE_TAG` from any origin (environment or command line). Set this in your release shell once `VERSION` holds the intended version:

```bash
unset RELEASE_TAG
export IPCPRIMS_RELEASE_TAG="v$(cat VERSION)"
```

Targets that read no tag (such as `make release-plan-check`, `make release-validate-pin`, `make release-guard-provenance`, and `make release-check-npm-trust`) work with or without `IPCPRIMS_RELEASE_TAG`.

### Version, Plan, and Go Prebuilt Sync (`v0.2.x`)

1. Update `VERSION` with the target semver (for example `0.2.6`).
2. Create `docs/releases/vX.Y.Z.json` declaring publish/skip dispositions for `rust`, `cli`, `ffi` (required before `0.3.0`, retired from `0.3.0` onward), `go`, and `typescript`, with `provenance_policy: "commit_footer"`.
   - While refreshing prebuilt Go FFI archives on a prep branch, set `go.lock_phase: "pre_build"` if needed, then switch to `go.lock_phase: "resolved"` once the refreshed archives land (`make release-preflight` requires `resolved`).
3. Synchronize authored workspace and TypeScript package coordinates:
   ```bash
   make version-sync
   make release-plan-check
   make version-check
   ```
4. Update `CHANGELOG.md` (including reference-style compare links at the bottom of the file) and write `docs/releases/vX.Y.Z.md`.
5. **Pre-tag Go prebuilt FFI refresh (`v0.2.x` only; retires at `v0.3.0`)**:
   - Dispatch `.github/workflows/go-bindings.yml` on the release-prep ref after `VERSION` is updated:
     ```bash
     gh workflow run go-bindings.yml --ref <branch-or-main> -f version="$(cat VERSION)"
     ```
   - `go-bindings.yml` runs with `contents: read` only and uploads platform FFI static/shared artifacts plus `ipcprims.h`. Once the run succeeds, stage the artifacts locally:
     ```bash
     make go-bindings-download RUN_ID=<go-bindings-run-id>
     ```
   - Set `surfaces.go.lock_phase` to `"resolved"` in `docs/releases/vX.Y.Z.json`, verify `make go-test` and `make version-check`, and commit the updated prebuilt archives and release pack with the required three-line attribution footer.
6. Write the release-pack PR title and body to an external file outside the repository and run the final merge-readiness gate:
   ```bash
   IPCPRIMS_SURFACE_PR_TEXT=/path/outside/repository/pr-body.md make pr-final
   ```
7. Merge the release-pack PR to `main` preserving the exact three-line attribution footer at the end of the squash commit body (prefer `gh pr merge --squash --body-file <file>` so GitHub UI trailers are not appended after `Committer-of-Record: @3leapsdave`).

### Repository Governance & npm Trusted Publisher Preflight (Before Tagging)

Pull `main`, confirm CI is green on the merged release-pack commit, and verify commit provenance, GitHub repository rulesets/environments, and npm OIDC trusted publisher bindings **before** cutting any tag:

```bash
git checkout main
git pull --ff-only origin main
git log -1 --format=%B
make release-guard-provenance
make release-github-preflight
make release-check-npm-trust
make release-preflight
```

What these pre-tag gates enforce:

- `make release-guard-provenance`: verifies the target commit carries a complete attribution footer (or a minisign-verified out-of-band provenance exception receipt).
- `make release-github-preflight`: verifies `Tag Publish Protection` is active for both `refs/tags/v*` and `refs/tags/bindings/go/ipcprims/v*` (`creation`, `update`, `deletion`, `non_fast_forward`, `OrganizationAdmin` bypass only), repository `immutable_releases` is enabled, and the `publish-npm` environment requires `@3leapsdave` review (`can_admins_bypass: false`) and restricts deployments to `v*` tags.
- `make release-check-npm-trust`: runs `npm trust list <pkg> --json` across all six npm packages (`@3leaps/ipcprims`, `@3leaps/ipcprims-darwin-arm64`, `@3leaps/ipcprims-linux-arm64-gnu`, `@3leaps/ipcprims-linux-x64-gnu`, `@3leaps/ipcprims-linux-x64-musl`, `@3leaps/ipcprims-win32-x64-msvc`) and confirms each package trusts repository `3leaps/ipcprims`, workflow `registry-publish.yml`, and environment `publish-npm`. For 2FA-enabled npm accounts, pass a fresh TOTP code: `NPM_CONFIG_OTP=<6-digit-totp> make release-check-npm-trust`.
- `make release-preflight`: verifies `IPCPRIMS_YAMLPRIMS_BIN`, `make workflow-pin`, clean working tree, `go.lock_phase == "resolved"`, `make prepush`, release-scope `limensafe` public-surface scan, `docs/releases/vX.Y.Z.md`, and exact `HEAD == origin/main` sync.

## 2. Dual-Tag Signing Ceremony (`vX.Y.Z` + `bindings/go/ipcprims/vX.Y.Z`)

Through `v0.2.x`, Go module resolution for `github.com/3leaps/ipcprims/bindings/go/ipcprims` requires the companion tag `bindings/go/ipcprims/vX.Y.Z` alongside the canonical `vX.Y.Z` tag (the companion tag retires at `v0.3.0`). Both tags are signed locally with the pinned OpenPGP signing subkey, verified with `decernor`, and pushed atomically.

Export the operator ceremony environment variables (keep all keys, GPG homes, and tag-message directories outside the repository):

```bash
unset RELEASE_TAG
export IPCPRIMS_RELEASE_TAG="v$(cat VERSION)"
export IPCPRIMS_TAG_MESSAGE_DIR="/path/outside/repository/tag-messages/${IPCPRIMS_RELEASE_TAG}"
export IPCPRIMS_DECERNOR_BIN="/path/outside/repository/bin/decernor"
export IPCPRIMS_YAMLPRIMS_BIN="/path/outside/repository/bin/yamlprims"
export IPCPRIMS_TAGGER_NAME="3 Leaps Infosec Team"
export IPCPRIMS_TAGGER_EMAIL="infosec@3leaps.net"
export IPCPRIMS_PGP_KEY_ID="<40-CHAR-UPPERCASE-SIGNING-SUBKEY-FINGERPRINT>!"
export IPCPRIMS_GPG_HOMEDIR="/path/outside/repository/gnupg"
```

Run the tag ceremony in order:

1. Prepare per-tag annotation templates in `IPCPRIMS_TAG_MESSAGE_DIR`:
   ```bash
   make release-prepare-tag-message
   ```
   Edit `${IPCPRIMS_TAG_MESSAGE_DIR}/vX.Y.Z.txt` (subject `Release X.Y.Z`) and `${IPCPRIMS_TAG_MESSAGE_DIR}/bindings__go__ipcprims__vX.Y.Z.txt` (subject `bindings/go/ipcprims/vX.Y.Z`), replacing placeholders with the release summary and complete attribution footer.
2. Validate committed public signing pins and fingerprint anchors:
   ```bash
   make release-validate-pin
   ```
   _(First-time key rotation only: use `make release-export-pin` and `make release-insert-anchors` on a reviewed PR before the release pack.)_
3. Create every required signed tag locally (rolls back automatically if any tag fails):
   ```bash
   make release-tag
   ```
4. Verify local tag signatures, tagger identity, message bytes, and common target commit:
   ```bash
   make release-verify-tag
   ```
5. Push both tags atomically to `origin` and verify the remote tag objects:
   ```bash
   make release-push-tag
   make release-guard-tag-version-post
   ```

## 3. Detached Tag Checkout, Local Signing, and Immutable GitHub Release

All post-tag steps **must** run from a detached checkout of the canonical release tag, never `main`:

```bash
git switch --detach "$IPCPRIMS_RELEASE_TAG"
export IPCPRIMS_MINISIGN_KEY="/path/outside/repository/ipcprims-minisign.key"
```

1. **Wait for `.github/workflows/release.yml` to succeed on `$IPCPRIMS_RELEASE_TAG`** and record the run ID and attempt:
   ```bash
   make release-find-run
   ```
   The read-only `release.yml` run restores and verifies both signed tags, runs full CI, builds all 8 CLI archives, `ipcprims.h`, `ipcprims-ffi-X.Y.Z-libs.tar.gz`, `sbom-X.Y.Z.cdx.json`, and all 6 `@3leaps/ipcprims*` npm `.tgz` tarballs, and uploads one `release-packages-vX.Y.Z` workflow artifact (18 CI-built files).
2. **Clean local staging and fetch the CI artifact bound to the verified tag commit**:
   ```bash
   make release-clean
   make release-download IPCPRIMS_RELEASE_RUN_ID=<run-id> IPCPRIMS_RELEASE_RUN_ATTEMPT=<attempt>
   ```
3. **Stage tagged release notes, stage committed fingerprint anchors, verify downloaded inventory, and generate `SHA256SUMS` / `SHA512SUMS`**:
   ```bash
   make release-stage
   ```
4. **Sign checksum manifests (minisign + OpenPGP), stage committed public keys, and verify all signatures and public-only key exports**:
   ```bash
   make release-sign
   make release-export-keys
   make release-verify
   ```
5. **Create the draft GitHub release with all 30 signed assets in one atomic upload** (never overwrites or undrafts; `release-guard-uploaded` re-downloads and verifies every asset digest):
   ```bash
   make release-create-draft
   ```
   _(Shortcut: `make release` runs steps 2-5 through draft creation and leaves the release unpublished.)_
6. **Promote the verified draft to an immutable public GitHub release and stage the published release locally**:
   ```bash
   make release-publish
   make release-stage-published
   ```
   Do not run `gh release edit --draft=false` directly; `make release-publish` verifies every remote draft digest before promotion and asserts `.draft == false && .immutable == true` afterwards.

## 4. Ordered `crates.io` Publication (5 Library/CLI Crates)

Workspace `[workspace.package]` sets `publish = false`; only the five crates listed in `config/release/publishable-crates.txt` opt in (`make release-crates-list`):

1. `ipcprims-transport`
2. `ipcprims-frame`
3. `ipcprims-schema`
4. `ipcprims-peer`
5. `ipcprims`

`ipcprims-ffi` and `ipcprims-napi` (`bindings/typescript`) remain `publish = false` and are never published to `crates.io`.

Store a scoped `crates.io` token in a regular file outside the repository (first publication of these crate names at `v0.2.6` requires `publish-new` + `publish-update`; subsequent releases require `publish-update` only) and unset ambient Cargo token variables so the one-shot credential provider releases the token only for the verified `.crate` digest:

```bash
git switch --detach "$IPCPRIMS_RELEASE_TAG"
unset CARGO_REGISTRY_TOKEN CARGO_REGISTRIES_CRATES_IO_TOKEN
export IPCPRIMS_CARGO_TOKEN_FILE="/path/outside/repository/crates-io.token"
make release-crates-dry-run
make release-crates-publish
```

Each crate requires interactive name confirmation and waits for sparse-index visibility (verifying the indexed `.crate` SHA-256) before advancing to dependent crates. Reruns skip already-indexed crates at the target version.

## 5. npm Registry Publication (OIDC Trusted Publishing, Zero Rebuild)

Once the GitHub Release is published and immutable and `crates.io` publication has completed, dispatch `.github/workflows/registry-publish.yml` against `$IPCPRIMS_RELEASE_TAG`. The `stage` job downloads the minisign/PGP-verified `.tgz` tarballs directly from the immutable GitHub Release (zero TypeScript/Rust rebuild) and `publish-npm` publishes the five `@3leaps/ipcprims-*` platform packages with `--provenance` before `@3leaps/ipcprims`.

1. **Dry-run stage and compare first** (default `DRY_RUN=true`; does not enter the `publish-npm` OIDC environment):
   ```bash
   make release-publish-registries
   ```
   Wait for the `Registry Publish` dry-run workflow to turn green.
2. **Dispatch live OIDC publication** and approve the `publish-npm` environment deployment as `@3leapsdave`:
   ```bash
   make release-publish-registries DRY_RUN=false
   ```
3. **Monitor propagation and run final post-publish verification** across `crates.io`, the Go module proxy (`github.com/3leaps/ipcprims/bindings/go/ipcprims@vX.Y.Z`), and all six npm packages (including Sigstore SLSA v1 provenance attestations and `gitHead` commit binding):
   ```bash
   make release-registry-status
   make release-verify-registries
   make release-guard-remote
   ```
