#!/usr/bin/env bash
# Download prebuilt Go FFI static/shared archives and header from a completed
# go-bindings.yml workflow run and stage them into bindings/go/ipcprims/ locally
# so the maintainer or supervised agent can review and commit them with a standard
# attribution footer (CI holds zero contents:write or pull-requests:write scope).
#
# Usage: scripts/sync-go-prebuilt-artifacts.sh <run_id>
set -euo pipefail

die() {
	echo "error: $*" >&2
	exit 1
}

run_id="${1:-${RUN_ID:-}}"
[[ "$run_id" =~ ^[1-9][0-9]*$ ]] || die "usage: sync-go-prebuilt-artifacts.sh <run_id>"

root="$(cd "$(dirname "$0")/.." && pwd -P)"
# shellcheck source=scripts/release-gh.sh
source "$root/scripts/release-gh.sh"

for cmd in gh jq; do
	command -v "$cmd" >/dev/null 2>&1 || die "$cmd not found in PATH"
done

repo="3leaps/ipcprims"
run_json="$(release_gh api "repos/$repo/actions/runs/$run_id" --jq '{path, status, conclusion, head_sha}')" ||
	die "could not query run $run_id on $repo"
jq -e '.path == ".github/workflows/go-bindings.yml" and .status == "completed" and .conclusion == "success"' <<<"$run_json" >/dev/null ||
	die "run $run_id is not a completed successful go-bindings.yml run: $run_json"

work="$(mktemp -d "${TMPDIR:-/tmp}/ipcprims-go-artifacts.XXXXXX")"
trap 'rm -rf "$work"' EXIT

release_gh run download "$run_id" --repo "$repo" --dir "$work"

[[ -s "$work/c-header/ipcprims.h" ]] || die "downloaded c-header/ipcprims.h is missing or empty"
mkdir -p "$root/bindings/go/ipcprims/include"
cp "$work/c-header/ipcprims.h" "$root/bindings/go/ipcprims/include/ipcprims.h"

platforms=(
	darwin-amd64
	darwin-arm64
	linux-amd64
	linux-amd64-musl
	linux-arm64
	linux-arm64-musl
	windows-amd64
)
for plat in "${platforms[@]}"; do
	src="$work/ffi-$plat/libipcprims_ffi.a"
	[[ -s "$src" ]] || die "downloaded $src is missing or empty"
	mkdir -p "$root/bindings/go/ipcprims/lib/$plat"
	cp "$src" "$root/bindings/go/ipcprims/lib/$plat/libipcprims_ffi.a"
done

shared_platforms=(
	darwin-amd64
	darwin-arm64
	linux-amd64
	linux-arm64
	windows-amd64
	windows-arm64
	windows-amd64-msvc
	windows-arm64-msvc
)
for plat in "${shared_platforms[@]}"; do
	if [[ -d "$work/ffi-shared-$plat" ]]; then
		mkdir -p "$root/bindings/go/ipcprims/lib-shared/$plat"
		cp "$work/ffi-shared-$plat"/* "$root/bindings/go/ipcprims/lib-shared/$plat/"
	fi
done

echo "[ok] synced Go prebuilt header and FFI archives from $repo run $run_id into bindings/go/ipcprims/"
