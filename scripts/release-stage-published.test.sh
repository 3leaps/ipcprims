#!/usr/bin/env bash
# SPDX-License-Identifier: MIT OR Apache-2.0
# release-stage-published.sh stages only an undrafted, immutable GitHub release
# whose tag set, commit, asset inventory, digests, checksums, public keys,
# anchors and signatures all verify against the tagged commit.
set -euo pipefail
# shellcheck source=scripts/release-test-fixture.sh
source "$(dirname "$0")/release-test-fixture.sh"
decernor="$(fixture_decernor)"
version=1.2.3
repo="$fixture_dir/repo"
messages="$fixture_dir/messages/v$version"
read -r _ subkey < <(fixture_keys "$fixture_dir/gpg")

fixture_repo "$repo" "$version" publish 1
cp "$fixture_root/Makefile" "$repo/Makefile"
cp "$fixture_root/scripts/"{release-stage-published.sh,release-integrity.mjs,version-pack.mjs,verify-signatures.sh,sign-release-assets.sh,generate-checksums.sh} "$repo/scripts/"
printf '#!/usr/bin/env bash\nexit 0\n' >"$repo/scripts/release-guard-tag-version.sh"
chmod +x "$repo/scripts/release-guard-tag-version.sh"
printf 'notes\n' >"$repo/docs/releases/v$version.md"
gpg --homedir "$fixture_dir/gpg" --batch --armor --export-options export-minimal --export "$subkey!" \
	>"$repo/docs/security/release-signing-keys.asc"
minisign -G -W -p "$repo/docs/security/ipcprims-minisign.pub" -s "$fixture_dir/minisign.key" >/dev/null 2>&1
printf '%s\n' "$subkey" >"$repo/config/release/signing-subkey.txt"
fixture_commit "$repo" pins
IPCPRIMS_DECERNOR_BIN="$decernor" "$repo/scripts/release-insert-anchors.sh" >/dev/null
fixture_commit "$repo" anchors

tags=("v$version" "bindings/go/ipcprims/v$version")
fixture_messages "$messages" "$version" "${tags[@]}"
for tag in "${tags[@]}"; do
	GNUPGHOME="$fixture_dir/gpg" GIT_COMMITTER_NAME='3 Leaps Infosec Team' GIT_COMMITTER_EMAIL=infosec@3leaps.net \
		git -C "$repo" tag -s -a --cleanup=verbatim -u "$subkey!" -F "$messages/${tag//\//__}.txt" "$tag" HEAD
done
commit="$(git -C "$repo" rev-parse "v$version^{commit}")"
tag_object="$(git -C "$repo" rev-parse "refs/tags/v$version")"

remote="$fixture_dir/remote"
mkdir -p "$remote"
node --input-type=module - "$remote" "$version" <<'EOF'
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { expectedInventory } from "./scripts/release-integrity.mjs";
const [, , dir, version] = process.argv;
for (const name of expectedInventory(version).base) {
  if (!name.startsWith("release-notes-") && !name.startsWith("expected-fingerprints.")) {
    writeFileSync(join(dir, name), `${name}\n`);
  }
}
EOF
cp "$repo/docs/releases/v$version.md" "$remote/release-notes-v$version.md"
(cd "$repo" && IPCPRIMS_RELEASE_TAG="v$version" ./scripts/release-stage-public.sh --anchors "$remote" >/dev/null)
(cd "$repo" && ./scripts/generate-checksums.sh "$remote" "v$version" >/dev/null)
(cd "$repo" && IPCPRIMS_MINISIGN_KEY="$fixture_dir/minisign.key" IPCPRIMS_PGP_KEY_ID="$subkey!" \
	IPCPRIMS_GPG_HOMEDIR="$fixture_dir/gpg" ./scripts/sign-release-assets.sh "v$version" "$remote" >/dev/null)
(cd "$repo" && IPCPRIMS_RELEASE_TAG="v$version" IPCPRIMS_DECERNOR_BIN="$decernor" ./scripts/release-stage-public.sh "$remote" >/dev/null)

meta="$fixture_dir/release.json"
write_meta() {
	node --input-type=module - "$remote" "$meta" "$version" "$commit" "${1:-false}" "${2:-true}" <<'EOF'
import { createHash } from "node:crypto";
import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
const [, , dir, out, version, commit, draft, immutable] = process.argv;
const assets = readdirSync(dir).sort().map((name) => ({
  name,
  digest: `sha256:${createHash("sha256").update(readFileSync(join(dir, name))).digest("hex")}`,
}));
writeFileSync(out, JSON.stringify({
  tag_name: `v${version}`,
  target_commitish: commit,
  draft: draft === "true",
  immutable: immutable === "true",
  assets,
}));
EOF
}

stage() {
	rm -rf "$repo/dist/published" "$repo/dist/published.anchor"
	(cd "$repo" && IPCPRIMS_RELEASE_TAG="v$version" IPCPRIMS_DECERNOR_BIN="$decernor" \
		IPCPRIMS_PUBLISHED_RELEASE_METADATA_FILE="$meta" IPCPRIMS_REMOTE_ASSET_DIR="$remote" \
		./scripts/release-stage-published.sh "$repo/dist/published")
}

# Draft or mutable release is refused.
write_meta true true
expect_fail_with 'still a draft' stage
[[ ! -e "$repo/dist/published" && ! -e "$repo/dist/published.anchor" ]]
write_meta false false
expect_fail_with 'is not immutable' stage
[[ ! -e "$repo/dist/published" && ! -e "$repo/dist/published.anchor" ]]

# Wrong target_commitish is refused.
write_meta false true
node -e 'const fs=require("fs"); const d=JSON.parse(fs.readFileSync(process.argv[1])); d.target_commitish="0".repeat(40); fs.writeFileSync(process.argv[1], JSON.stringify(d));' "$meta"
expect_fail_with 'target_commitish .* does not match' stage

# Tampered asset digest is refused.
write_meta false true
node -e 'const fs=require("fs"); const d=JSON.parse(fs.readFileSync(process.argv[1])); d.assets[0].digest="sha256:"+"0".repeat(64); fs.writeFileSync(process.argv[1], JSON.stringify(d));' "$meta"
expect_fail_with 'digest mismatch' stage

# Valid immutable published release stages cleanly and writes the anchor.
write_meta false true
stage >/dev/null
[[ -d "$repo/dist/published" && -f "$repo/dist/published.anchor" ]]
grep -qx "tag=v$version" "$repo/dist/published.anchor"
grep -qx "object=$tag_object" "$repo/dist/published.anchor"
grep -qx "commit=$commit" "$repo/dist/published.anchor"

expect_fail_with 'already exists' bash -c "cd '$repo' && IPCPRIMS_RELEASE_TAG='v$version' IPCPRIMS_DECERNOR_BIN='$decernor' ./scripts/release-stage-published.sh '$repo/dist/published'"

(cd "$repo" && env -u RELEASE_TAG IPCPRIMS_RELEASE_TAG="v$version" IPCPRIMS_DECERNOR_BIN="$decernor" \
	IPCPRIMS_PUBLISHED_RELEASE_METADATA_FILE="$meta" IPCPRIMS_REMOTE_ASSET_DIR="$remote" \
	make -s release-stage-published >/dev/null)
[[ -d "$repo/dist/published" && -f "$repo/dist/published.anchor" ]]
grep -qx "tag=v$version" "$repo/dist/published.anchor"
grep -qx "object=$tag_object" "$repo/dist/published.anchor"
grep -qx "commit=$commit" "$repo/dist/published.anchor"

# Full 5-surface release plan: verifies 6 npm tarballs + FFI assets,
# supports --npm-only, and rejects tampered embedded metadata or traversal entries.
v2=0.2.6
repo2="$fixture_dir/repo2"
messages2="$fixture_dir/messages/v$v2"
fixture_repo "$repo2" "$v2" publish 1
cp "$fixture_root/Makefile" "$repo2/Makefile"
cp "$fixture_root/scripts/"{release-stage-published.sh,release-integrity.mjs,version-pack.mjs,verify-signatures.sh,sign-release-assets.sh,generate-checksums.sh} "$repo2/scripts/"
printf '#!/usr/bin/env bash\nexit 0\n' >"$repo2/scripts/release-guard-tag-version.sh"
chmod +x "$repo2/scripts/release-guard-tag-version.sh"
printf '{"schema":"ipcprims-release-plan/v1","version":"%s","provenance_policy":"commit_footer","surfaces":{"rust":{"disposition":"publish"},"cli":{"disposition":"publish"},"ffi":{"disposition":"publish"},"go":{"disposition":"publish","lock_phase":"resolved"},"typescript":{"disposition":"publish"}}}\n' "$v2" \
	>"$repo2/docs/releases/v$v2.json"
printf 'notes\n' >"$repo2/docs/releases/v$v2.md"
gpg --homedir "$fixture_dir/gpg" --batch --armor --export-options export-minimal --export "$subkey!" \
	>"$repo2/docs/security/release-signing-keys.asc"
cp "$repo/docs/security/ipcprims-minisign.pub" "$repo2/docs/security/ipcprims-minisign.pub"
printf '%s\n' "$subkey" >"$repo2/config/release/signing-subkey.txt"
fixture_commit "$repo2" pins
IPCPRIMS_DECERNOR_BIN="$decernor" "$repo2/scripts/release-insert-anchors.sh" >/dev/null
fixture_commit "$repo2" anchors

tags2=("v$v2" "bindings/go/ipcprims/v$v2")
fixture_messages "$messages2" "$v2" "${tags2[@]}"
for tag in "${tags2[@]}"; do
	GNUPGHOME="$fixture_dir/gpg" GIT_COMMITTER_NAME='3 Leaps Infosec Team' GIT_COMMITTER_EMAIL=infosec@3leaps.net \
		git -C "$repo2" tag -s -a --cleanup=verbatim -u "$subkey!" -F "$messages2/${tag//\//__}.txt" "$tag" HEAD
done
commit2="$(git -C "$repo2" rev-parse "v$v2^{commit}")"

remote2="$fixture_dir/remote2"
mkdir -p "$remote2"
python3 -I -B - "$remote2" "$v2" <<'PY'
import io
import json
import pathlib
import tarfile
import sys

out = pathlib.Path(sys.argv[1])
version = sys.argv[2]

core = [
    "LICENSE-APACHE",
    "LICENSE-MIT",
    "ipcprims.h",
    f"ipcprims-ffi-{version}-libs.tar.gz",
    f"sbom-{version}.cdx.json",
    f"ipcprims-{version}-darwin-amd64.tar.gz",
    f"ipcprims-{version}-darwin-arm64.tar.gz",
    f"ipcprims-{version}-linux-amd64-musl.tar.gz",
    f"ipcprims-{version}-linux-amd64.tar.gz",
    f"ipcprims-{version}-linux-arm64-musl.tar.gz",
    f"ipcprims-{version}-linux-arm64.tar.gz",
    f"ipcprims-{version}-windows-amd64.zip",
    f"ipcprims-{version}-windows-arm64.zip",
]
for name in core:
    (out / name).write_text(f"{name}\n", encoding="utf-8")

npm_pkgs = [
    ("3leaps-ipcprims", "@3leaps/ipcprims"),
    ("3leaps-ipcprims-darwin-arm64", "@3leaps/ipcprims-darwin-arm64"),
    ("3leaps-ipcprims-linux-arm64-gnu", "@3leaps/ipcprims-linux-arm64-gnu"),
    ("3leaps-ipcprims-linux-x64-gnu", "@3leaps/ipcprims-linux-x64-gnu"),
    ("3leaps-ipcprims-linux-x64-musl", "@3leaps/ipcprims-linux-x64-musl"),
    ("3leaps-ipcprims-win32-x64-msvc", "@3leaps/ipcprims-win32-x64-msvc"),
]
for prefix, pkg_name in npm_pkgs:
    tgz_path = out / f"{prefix}-{version}.tgz"
    with tarfile.open(tgz_path, "w:gz") as tf:
        payload = json.dumps({
            "name": pkg_name,
            "version": version,
            "repository": {"type": "git", "url": "git+https://github.com/3leaps/ipcprims.git"},
        }).encode("utf-8")
        ti = tarfile.TarInfo("package/package.json")
        ti.size = len(payload)
        tf.addfile(ti, io.BytesIO(payload))
PY
cp "$repo2/docs/releases/v$v2.md" "$remote2/release-notes-v$v2.md"
(cd "$repo2" && IPCPRIMS_RELEASE_TAG="v$v2" ./scripts/release-stage-public.sh --anchors "$remote2" >/dev/null)
resign_remote2() {
	rm -f "$remote2"/SHA256SUMS* "$remote2"/SHA512SUMS* "$remote2"/ipcprims-minisign.pub "$remote2"/ipcprims-release-signing-key.asc
	(cd "$repo2" && ./scripts/generate-checksums.sh "$remote2" "v$v2" >/dev/null)
	(cd "$repo2" && IPCPRIMS_MINISIGN_KEY="$fixture_dir/minisign.key" IPCPRIMS_PGP_KEY_ID="$subkey!" \
		IPCPRIMS_GPG_HOMEDIR="$fixture_dir/gpg" ./scripts/sign-release-assets.sh "v$v2" "$remote2" >/dev/null)
	(cd "$repo2" && IPCPRIMS_RELEASE_TAG="v$v2" IPCPRIMS_DECERNOR_BIN="$decernor" ./scripts/release-stage-public.sh "$remote2" >/dev/null)
	node --input-type=module - "$remote2" "$fixture_dir/release2.json" "$v2" "$commit2" <<'EOF'
import { createHash } from "node:crypto";
import { readFileSync, readdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
const [, , dir, out, version, commit] = process.argv;
const assets = readdirSync(dir).sort().map((name) => ({
  name,
  digest: `sha256:${createHash("sha256").update(readFileSync(join(dir, name))).digest("hex")}`,
}));
writeFileSync(out, JSON.stringify({
  tag_name: `v${version}`,
  target_commitish: commit,
  draft: false,
  immutable: true,
  assets,
}));
EOF
}
resign_remote2

(cd "$repo2" && IPCPRIMS_RELEASE_TAG="v$v2" IPCPRIMS_DECERNOR_BIN="$decernor" \
	IPCPRIMS_PUBLISHED_RELEASE_METADATA_FILE="$fixture_dir/release2.json" IPCPRIMS_REMOTE_ASSET_DIR="$remote2" \
	./scripts/release-stage-published.sh >/dev/null)
[[ "$(find "$repo2/dist/published" -maxdepth 1 -type f | wc -l | tr -d ' ')" == "30" ]]

(cd "$repo2" && IPCPRIMS_RELEASE_TAG="v$v2" IPCPRIMS_DECERNOR_BIN="$decernor" \
	IPCPRIMS_PUBLISHED_RELEASE_METADATA_FILE="$fixture_dir/release2.json" IPCPRIMS_REMOTE_ASSET_DIR="$remote2" \
	./scripts/release-stage-published.sh --npm-only >/dev/null)
[[ "$(find "$repo2/dist/published-npm" -maxdepth 1 -type f | wc -l | tr -d ' ')" == "6" ]]

cp "$remote2/3leaps-ipcprims-$v2.tgz" "$fixture_dir/good-npm.tgz"
python3 -I -B - "$remote2/3leaps-ipcprims-$v2.tgz" "$v2" <<'PY'
import io, json, sys, tarfile
path, v = sys.argv[1], sys.argv[2]
pkg_bytes = json.dumps({"name": "@3leaps/ipcprims", "version": v, "repository": {"type": "git", "url": "git+https://github.com/3leaps/ipcprims.git"}}).encode()
with tarfile.open(path, "w:gz") as tf:
    for name, body in [("package/package.json", pkg_bytes), ("../../outside.txt", b"bad")]:
        ti = tarfile.TarInfo(name)
        ti.size = len(body)
        tf.addfile(ti, io.BytesIO(body))
PY
resign_remote2
rm -rf "$repo2/dist/published-npm" "$repo2/dist/published-npm.anchor"
expect_fail_with 'archive entry' bash -c "cd '$repo2' && IPCPRIMS_RELEASE_TAG='v$v2' IPCPRIMS_DECERNOR_BIN='$decernor' IPCPRIMS_PUBLISHED_RELEASE_METADATA_FILE='$fixture_dir/release2.json' IPCPRIMS_REMOTE_ASSET_DIR='$remote2' ./scripts/release-stage-published.sh --npm-only"
cp "$fixture_dir/good-npm.tgz" "$remote2/3leaps-ipcprims-$v2.tgz"

echo '[ok] release-stage-published controls passed'
