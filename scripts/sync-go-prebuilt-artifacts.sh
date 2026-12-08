#!/usr/bin/env bash
# Download prebuilt Go FFI static/shared archives and header from a completed
# go-bindings.yml workflow run and stage them into bindings/go/ipcprims/ locally
# so the maintainer or supervised agent can review and commit them with a standard
# attribution footer (CI holds zero contents:write or pull-requests:write scope).
#
# Usage: scripts/sync-go-prebuilt-artifacts.sh <run_id> [--commit <sha>]
set -euo pipefail

die() {
	echo "error: $*" >&2
	exit 1
}

run_id=""
expected_commit="${EXPECTED_COMMIT:-}"
while [[ $# -gt 0 ]]; do
	case "$1" in
	--commit)
		expected_commit="${2:-}"
		[[ -n "$expected_commit" ]] || die "--commit requires a 40-char commit SHA or ref"
		shift 2
		;;
	-*)
		die "usage: sync-go-prebuilt-artifacts.sh <run_id> [--commit <sha>]"
		;;
	*)
		[[ -z "$run_id" ]] || die "usage: sync-go-prebuilt-artifacts.sh <run_id> [--commit <sha>]"
		run_id="$1"
		shift
		;;
	esac
done

run_id="${run_id:-${RUN_ID:-}}"
[[ "$run_id" =~ ^[1-9][0-9]*$ ]] || die "usage: sync-go-prebuilt-artifacts.sh <run_id> [--commit <sha>]"

root="$(cd "$(dirname "$0")/.." && pwd -P)"
# shellcheck source=scripts/release-gh.sh
source "$root/scripts/release-gh.sh"

for cmd in gh git jq; do
	command -v "$cmd" >/dev/null 2>&1 || die "$cmd not found in PATH"
done

if [[ -n "$expected_commit" ]]; then
	expected_commit="$(git -C "$root" rev-parse --verify "${expected_commit}^{commit}")" ||
		die "could not resolve expected commit: $expected_commit"
else
	expected_commit="$(git -C "$root" rev-parse --verify 'HEAD^{commit}')" ||
		die "could not resolve HEAD commit"
fi

repo="3leaps/ipcprims"
run_json="$(release_gh api "repos/$repo/actions/runs/$run_id" --jq '{path, status, conclusion, head_sha}')" ||
	die "could not query run $run_id on $repo"
jq -e '.path == ".github/workflows/go-bindings.yml" and .status == "completed" and .conclusion == "success"' <<<"$run_json" >/dev/null ||
	die "run $run_id is not a completed successful go-bindings.yml run: $run_json"

run_sha="$(jq -r '.head_sha // ""' <<<"$run_json")"
[[ "$run_sha" == "$expected_commit" ]] ||
	die "run $run_id built head_sha=$run_sha, expected $expected_commit (pass --commit <sha> if intentionally targeting another ref)"

work="$(mktemp -d "${TMPDIR:-/tmp}/ipcprims-go-artifacts.XXXXXX")"
trap 'rm -rf "$work"' EXIT

release_gh run download "$run_id" --repo "$repo" --dir "$work"

# Validate the complete expected artifact set before copying any file into the tree.
[[ -f "$work/c-header/ipcprims.h" && ! -L "$work/c-header/ipcprims.h" && -s "$work/c-header/ipcprims.h" ]] ||
	die "downloaded c-header/ipcprims.h is missing or empty"

static_platforms=(
	darwin-amd64
	darwin-arm64
	linux-amd64
	linux-amd64-musl
	linux-arm64
	linux-arm64-musl
	windows-amd64
)
for plat in "${static_platforms[@]}"; do
	src="$work/ffi-$plat/libipcprims_ffi.a"
	[[ -f "$src" && ! -L "$src" && -s "$src" ]] || die "downloaded $src is missing or empty"
done

shared_entries=(
	"darwin-amd64:libipcprims_ffi.dylib"
	"darwin-arm64:libipcprims_ffi.dylib"
	"linux-amd64:libipcprims_ffi.so"
	"linux-amd64-musl:libipcprims_ffi.so"
	"linux-arm64:libipcprims_ffi.so"
	"linux-arm64-musl:libipcprims_ffi.so"
	"windows-amd64:ipcprims_ffi.dll"
	"windows-amd64:libipcprims_ffi.dll.a"
)
for entry in "${shared_entries[@]}"; do
	plat="${entry%%:*}"
	file="${entry#*:}"
	src="$work/ffi-shared-$plat/$file"
	[[ -f "$src" && ! -L "$src" && -s "$src" ]] || die "downloaded $src is missing or empty"
done

# All expected artifacts validated; now copy the exact files into bindings/go/ipcprims/.
mkdir -p "$root/bindings/go/ipcprims/include"
cp "$work/c-header/ipcprims.h" "$root/bindings/go/ipcprims/include/ipcprims.h"

for plat in "${static_platforms[@]}"; do
	mkdir -p "$root/bindings/go/ipcprims/lib/$plat"
	cp "$work/ffi-$plat/libipcprims_ffi.a" "$root/bindings/go/ipcprims/lib/$plat/libipcprims_ffi.a"
done

for entry in "${shared_entries[@]}"; do
	plat="${entry%%:*}"
	file="${entry#*:}"
	mkdir -p "$root/bindings/go/ipcprims/lib-shared/$plat"
	cp "$work/ffi-shared-$plat/$file" "$root/bindings/go/ipcprims/lib-shared/$plat/$file"
done

echo "[ok] synced Go prebuilt header, 7 static archives, and 7 shared-library sets from $repo run $run_id ($run_sha) into bindings/go/ipcprims/"
