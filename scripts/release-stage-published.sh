#!/usr/bin/env bash
# SPDX-License-Identifier: MIT OR Apache-2.0
# Download the published GitHub Release for IPCPRIMS_RELEASE_TAG, verify every
# signed asset, digest, anchor, public key, signature, and embedded package
# metadata against the tagged commit, and stage the verified directory (or the
# subset requested by --npm-only).
#
# Usage: release-stage-published.sh [--npm-only] [dist-dir]
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd -P)"
# shellcheck source=scripts/release-gh.sh
source "$root/scripts/release-gh.sh"
# shellcheck source=scripts/release-tag-common.sh
source "$root/scripts/release-tag-common.sh"
# shellcheck source=scripts/release-decernor.sh
source "$root/scripts/release-decernor.sh"
# shellcheck source=scripts/release-yamlprims.sh
source "$root/scripts/release-yamlprims.sh"
die() {
	echo "error: $*" >&2
	exit 1
}

mode="all"
case "${1:-}" in
--npm-only)
	mode="npm"
	shift
	;;
--*)
	die 'usage: release-stage-published.sh [--npm-only] [dist-dir]'
	;;
esac
[[ $# -le 1 ]] || die 'usage: release-stage-published.sh [--npm-only] [dist-dir]'

tag_version
tag="$IPCPRIMS_RELEASE_TAG"
default_out="$root/dist/published"
if [[ "$mode" == npm ]]; then
	default_out="$root/dist/published-npm"
fi
out="${1:-$default_out}"
anchor="${out%/}.anchor"
[[ ! -e "$out" && ! -L "$out" ]] || die "$out already exists; run make release-clean first"
[[ ! -e "$anchor" && ! -L "$anchor" ]] || die "$anchor already exists; run make release-clean first"

resolve_release_decernor
resolve_release_yamlprims
RELEASE_DECERNOR_BIN="$RELEASE_DECERNOR_BIN" "$root/scripts/verify-pinned-tag.sh" --published >/dev/null
tag_object="$(git rev-parse --verify "refs/tags/$tag")"
commit="$(git rev-parse "${tag_object}^{commit}")"
version="$(git cat-file blob "$commit:VERSION" | tr -d ' \t\r\n')"
[[ "v$version" == "$tag" ]] || die "tagged VERSION ($version) does not match $tag"

work="$(mktemp -d "${TMPDIR:-/tmp}/ipcprims-published.XXXXXX")"
trap 'rm -rf "$work"' EXIT
chmod 700 "$work"
mkdir -m 700 "$work/assets"

if [[ -n "${IPCPRIMS_PUBLISHED_RELEASE_METADATA_FILE:-}" ]]; then
	cp "$IPCPRIMS_PUBLISHED_RELEASE_METADATA_FILE" "$work/release.json"
else
	release_gh api "repos/3leaps/ipcprims/releases/tags/$tag" >"$work/release.json"
fi

if [[ -n "${IPCPRIMS_REMOTE_ASSET_DIR:-}" ]]; then
	cp "$IPCPRIMS_REMOTE_ASSET_DIR"/* "$work/assets/"
else
	release_gh release download "$tag" --repo 3leaps/ipcprims --dir "$work/assets"
fi

node --input-type=module - "$root" "$work/assets" "$work/release.json" "$version" "$commit" "$mode" >"$work/surfaces.json" <<'EOF'
import { createHash } from "node:crypto";
import { spawnSync } from "node:child_process";
import { lstatSync, readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";
import {
  NPM_TARBALL_PACKAGES,
  assertInventory,
  inventoryForCommit,
  surfacesAtCommit,
  verifyChecksums,
  verifyTaggedAssets,
} from "./scripts/release-integrity.mjs";

const [, , root, assetsDir, releaseJsonPath, version, commit, mode] = process.argv;
const tag = `v${version}`;
const fail = (msg) => { console.error(`error: ${msg}`); process.exit(1); };
const sha256 = (p) => createHash("sha256").update(readFileSync(p)).digest("hex");

const release = JSON.parse(readFileSync(releaseJsonPath, "utf8"));
if (release.tag_name !== tag) fail(`published release tag_name (${release.tag_name}) does not match ${tag}`);
if (release.target_commitish !== commit) fail(`published release target_commitish (${release.target_commitish}) does not match tagged commit ${commit}`);
if (release.draft !== false) fail(`release ${tag} is still a draft; run make release-publish first`);
if (release.immutable !== true) fail(`published release ${tag} is not immutable (immutable=${release.immutable})`);

for (const entry of readdirSync(assetsDir)) {
  const st = lstatSync(join(assetsDir, entry));
  if (st.isSymbolicLink() || !st.isFile()) fail(`downloaded asset is not a regular file: ${entry}`);
}

const surfaces = surfacesAtCommit(root, commit, version);
const { base, signed } = inventoryForCommit(root, commit, version);
assertInventory(assetsDir, signed, "published release");

const byName = new Map((release.assets ?? []).map((a) => [a.name, a]));
if (byName.size !== signed.length) fail("published release asset count mismatch");
for (const name of signed) {
  const asset = byName.get(name);
  if (!asset) fail(`published release metadata missing asset: ${name}`);
  const digest = asset.digest?.replace(/^sha256:/, "");
  if (!/^[0-9a-f]{64}$/.test(digest ?? "")) fail(`published release asset has no SHA-256 digest: ${name}`);
  if (digest !== sha256(join(assetsDir, name))) fail(`published release digest mismatch for ${name}`);
}

verifyTaggedAssets(root, assetsDir, version);
for (const [blobPath, assetName] of [
  ["docs/security/release-signing-keys.asc", "ipcprims-release-signing-key.asc"],
  ["docs/security/ipcprims-minisign.pub", "ipcprims-minisign.pub"],
]) {
  const blob = spawnSync("git", ["cat-file", "blob", `${commit}:${blobPath}`], { cwd: root }).stdout;
  if (!blob?.length) fail(`committed ${blobPath} is empty in ${commit}`);
  if (!readFileSync(join(assetsDir, assetName)).equals(blob)) {
    fail(`${assetName} in the published release differs from ${commit}:${blobPath}`);
  }
}
verifyChecksums(assetsDir, base);

const tsPublish = surfaces?.typescript?.disposition === "publish";
if (mode === "npm" && !tsPublish) fail(`release plan at ${commit} does not attach npm tarballs`);

const npmPackages = tsPublish
  ? NPM_TARBALL_PACKAGES.map(([prefix, pkgName]) => ({ file: `${prefix}-${version}.tgz`, name: pkgName }))
  : [];

console.log(JSON.stringify({ tsPublish, npmPackages, base }));
EOF

"$root/scripts/verify-public-keys.sh" "$work/assets" >/dev/null
"$root/scripts/verify-signatures.sh" "$work/assets" >/dev/null

python3 -I -B - "$work/assets" "$version" "$work/surfaces.json" <<'PY'
import json
import pathlib
import re
import sys
import tarfile

assets = pathlib.Path(sys.argv[1])
version = sys.argv[2]
meta = json.loads(pathlib.Path(sys.argv[3]).read_text(encoding="utf-8"))


def validate_member_path(
    raw: str,
    allowed_roots: set[str],
    seen_folded: set[str],
    archive_label: str,
    *,
    is_dir: bool = False,
) -> None:
    if (
        not raw
        or "\\" in raw
        or raw.startswith("/")
        or (not is_dir and raw.endswith("/"))
        or any(ord(ch) < 32 for ch in raw)
        or re.match(r"^[A-Za-z]:", raw)
    ):
        sys.exit(f"error: unsafe archive entry path in {archive_label}: {raw!r}")
    trimmed = raw.rstrip("/") if is_dir else raw
    parts = trimmed.split("/")
    if (
        not trimmed
        or any(p in ("", ".", "..") or re.match(r"^[A-Za-z]:", p) for p in parts)
        or parts[0] not in allowed_roots
        or (not is_dir and len(parts) < 2)
    ):
        sys.exit(f"error: unexpected archive entry path in {archive_label}: {raw!r}")
    folded = "/".join(p.casefold() for p in parts)
    if folded in seen_folded:
        sys.exit(f"error: duplicate or case-colliding archive entry in {archive_label}: {raw!r}")
    seen_folded.add(folded)


if meta["tsPublish"]:
    if len(meta["npmPackages"]) != 6:
        sys.exit(f"error: expected 6 npm tarballs for {version}, found {len(meta['npmPackages'])}")
    npm_roots = {"package"}
    for entry in meta["npmPackages"]:
        tgz_path = assets / entry["file"]
        seen_tgz_folded: set[str] = set()
        with tarfile.open(tgz_path, "r:gz") as tf:
            for member in tf.getmembers():
                if (
                    member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
                    or member.issym()
                    or member.islnk()
                    or member.isfifo()
                    or member.ischr()
                    or member.isblk()
                    or member.isdev()
                ):
                    sys.exit(f"error: non-regular entry in {tgz_path.name}: {member.name!r}")
                validate_member_path(
                    member.name,
                    npm_roots,
                    seen_tgz_folded,
                    tgz_path.name,
                    is_dir=member.isdir(),
                )
            extracted = tf.extractfile("package/package.json")
            if extracted is None:
                sys.exit(f"error: {tgz_path.name} missing package/package.json")
            pkg = json.loads(extracted.read().decode("utf-8"))
        repo_url = (pkg.get("repository") or {}).get("url")
        if (
            pkg.get("name") != entry["name"]
            or pkg.get("version") != version
            or repo_url != "git+https://github.com/3leaps/ipcprims.git"
        ):
            sys.exit(f"error: {tgz_path.name} package.json mismatch: {pkg}")
PY

stage_src="$work/assets"
anchor_list="base"
if [[ "$mode" == npm ]]; then
	mkdir -m 700 "$work/subset"
	anchor_list="npmFiles"
	subset_files="$(python3 -I -B -c 'import json,sys; print("\n".join(sorted(e["file"] for e in json.load(open(sys.argv[1]))["npmPackages"])))' "$work/surfaces.json")"
	if [[ -n "$subset_files" ]]; then
		while IFS= read -r file; do
			cp -p "$work/assets/$file" "$work/subset/$file"
		done <<<"$subset_files"
	fi
	stage_src="$work/subset"
fi

{
	printf 'tag=%s\nobject=%s\ncommit=%s\n' "$tag" "$tag_object" "$commit"
	python3 -I -B - "$stage_src" "$work/surfaces.json" "$anchor_list" <<'PY'
import hashlib
import json
import pathlib
import sys

stage_dir = pathlib.Path(sys.argv[1])
meta = json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))
which = sys.argv[3]
if which == "npmFiles":
    names = sorted(e["file"] for e in meta["npmPackages"])
else:
    names = sorted(meta["base"])
for name in names:
    digest = hashlib.sha256((stage_dir / name).read_bytes()).hexdigest()
    print(f"file={digest} {name}")
PY
} >"$work/anchor"

mkdir -p "$(dirname "$out")"
mv "$stage_src" "$out"
"$root/scripts/write-exclusive.py" "$work/anchor" "$anchor"
echo "[ok] verified published release $tag staged in $out ($anchor)"
