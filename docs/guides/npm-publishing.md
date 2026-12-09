# npm Publishing Guide

This document describes how `ipcprims` packages, verifies, and publishes its TypeScript bindings to npm. `RELEASE_CHECKLIST.md` is the step-by-step operator sequence; consult this guide for package architecture, pre-tag OIDC trusted publisher setup, and troubleshooting.

## Package Structure

`ipcprims` publishes **six** npm packages per release:

| Package                            | Contents                                                        |
| ---------------------------------- | --------------------------------------------------------------- |
| `@3leaps/ipcprims`                 | Root JS/TS package with injected `optionalDependencies` at pack |
| `@3leaps/ipcprims-darwin-arm64`    | macOS arm64 `.node` prebuild                                    |
| `@3leaps/ipcprims-linux-arm64-gnu` | Linux arm64 glibc `.node` prebuild                              |
| `@3leaps/ipcprims-linux-x64-gnu`   | Linux x64 glibc 2.17+ `.node` prebuild                          |
| `@3leaps/ipcprims-linux-x64-musl`  | Linux x64 musl `.node` prebuild                                 |
| `@3leaps/ipcprims-win32-x64-msvc`  | Windows x64 MSVC `.node` prebuild                               |

### Why `optionalDependencies` Are Injected Only at Release Pack Time

Committed `bindings/typescript/package.json` and `bindings/typescript/package-lock.json` intentionally omit `@3leaps/ipcprims-*` `optionalDependencies` (`make version-check` enforces this). Keeping unpublished target-version platform packages out of the committed manifest allows every CI and release workflow to run deterministic `npm ci --ignore-scripts` before the new version exists on npm.

During the tag-triggered `Release` workflow (`.github/workflows/release.yml`, `package-npm-tarballs` job):

1. `npx napi create-npm-dir -t .` generates the five platform package directories under `bindings/typescript/npm/`.
2. `npm run platform-packages:check` (`bindings/typescript/scripts/verify-platform-packages.js`) validates every platform manifest's name, version, `os`, `cpu`, `libc`, `repository.url`, and single `.node` binary payload.
3. `node scripts/set-platform-packages.js npm` validates the staged platform manifests.
4. `node scripts/npm-release.mjs stage` packs the five platform `.tgz` tarballs and injects matching exact-version `optionalDependencies` into a temporary copy of `@3leaps/ipcprims` when packing `3leaps-ipcprims-<version>.tgz`, recording SHA-256 and SHA-512 SRI digests in `manifest.json`.
5. All six `.tgz` tarballs are included in `release-packages-vX.Y.Z`, signed locally by the maintainer (`SHA256SUMS` / `SHA512SUMS` + `.minisig` + `.asc`), and published on the immutable GitHub Release.

## Pre-Tag Trusted Publisher Setup & Verification

OIDC trusted publishing via `.github/workflows/registry-publish.yml` requires all six packages to exist on npm and trust:

- **Repository**: `3leaps/ipcprims`
- **Workflow file**: `registry-publish.yml`
- **Environment**: `publish-npm`

Before cutting a release tag, run:

```bash
make release-check-npm-trust
```

If any package is still bound to the retired `typescript-publish-npm.yml` workflow or lacks a trusted publisher entry, update it before tagging (requires an interactive npm session with 2FA):

```bash
for pkg in \
  @3leaps/ipcprims \
  @3leaps/ipcprims-darwin-arm64 \
  @3leaps/ipcprims-linux-arm64-gnu \
  @3leaps/ipcprims-linux-x64-gnu \
  @3leaps/ipcprims-linux-x64-musl \
  @3leaps/ipcprims-win32-x64-msvc
do
  npm trust github "$pkg" \
    --file registry-publish.yml \
    --repo 3leaps/ipcprims \
    --env publish-npm \
    --allow-publish \
    -y
done
```

Then re-run `make release-check-npm-trust` to confirm all six packages pass.

## Normal Release Flow (Zero-Rebuild OIDC Publication)

After the signed GitHub Release is promoted (`make release-publish`) and `crates.io` publication completes:

```bash
# 1. Dry-run stage and compare (no OIDC environment entered)
make release-publish-registries

# 2. Live OIDC publish (enters publish-npm environment for @3leapsdave approval)
make release-publish-registries DRY_RUN=false

# 3. Verify registry visibility and Sigstore SLSA v1 provenance attestations
make release-registry-status
make release-verify-registries
```

Inside `.github/workflows/registry-publish.yml`:

- **`stage` job** (`contents: read`, no environment, no `id-token: write`): restores and verifies both signed release tags (`vX.Y.Z` and `bindings/go/ipcprims/vX.Y.Z`), downloads the published GitHub Release assets, verifies minisign and OpenPGP signatures against the tagged commit's pinned keys, extracts and validates the six `.tgz` tarballs into `dist/npm-stage`, checks idempotency against the live npm registry (`npm-release.mjs compare`), and uploads `npm-release-stage`.
- **`publish-npm` job** (`if: ${{ !inputs.dry_run && needs.stage.outputs.stage_npm == 'true' }}`, `environment: publish-npm`, `contents: read`, `id-token: write`, Node `24.22.1`, `npm@11.5.1`): overwrites `NPM_CONFIG_USERCONFIG` with `always-auth=false` and `registry=https://registry.npmjs.org/`, unsets `NODE_AUTH_TOKEN`/`NPM_TOKEN`, verifies `dist/npm-stage` digests against the tag commit, publishes the five `@3leaps/ipcprims-*` tarballs with `--provenance --access public`, polls registry visibility so root resolution is never broken, and then publishes `@3leaps/ipcprims` with `--provenance --access public`.

Rerunning `registry-publish.yml` is idempotent and resumable: any package already published on npm with byte-identical tarball integrity is skipped cleanly, while a published version with different bytes fails closed.

## Bare-Name Redirector Package (`ipcprims`, Optional)

If maintaining an unscoped `ipcprims` redirector package on npm pointing users to `@3leaps/ipcprims`, build the deterministic tarball locally with:

```bash
make release-pack-npm-redirector
```

This writes `dist/npm-redirector/ipcprims-<version>.tgz` (containing `index.js`, `index.d.ts`, `README.md`, `LICENSE-MIT`, and `LICENSE-APACHE`) with zero install lifecycle hooks.

## Troubleshooting

### `E404` or OIDC authentication failure during `publish-npm`

1. Run `make release-check-npm-trust` locally to confirm all six packages list `3leaps/ipcprims`, `registry-publish.yml`, and `publish-npm`.
2. Confirm the workflow was dispatched with `--ref vX.Y.Z` (`make release-publish-registries` enforces `--ref "$IPCPRIMS_RELEASE_TAG"` automatically).
3. If a brand-new platform package name is ever added in a future release, OIDC cannot create a non-existent npm package; publish the initial `0.0.0` or first release tarball once via interactive `npm login` + `npm publish --access public --ignore-scripts`, configure `npm trust github`, and use `registry-publish.yml` for all subsequent releases.
