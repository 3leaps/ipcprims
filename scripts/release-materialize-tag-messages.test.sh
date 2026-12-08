#!/usr/bin/env bash
# The workflow step that fetches/reads the release tags and writes their messages
# covers the full tag set decided by the release commit, accepts signed tags
# (the OpenPGP armor is not part of the message) and rejects a wrong subject,
# a missing footer, or a companion tag at another commit.
set -euo pipefail
# shellcheck source=scripts/release-test-fixture.sh
source "$(dirname "$0")/release-test-fixture.sh"
version=1.2.3
origin="$fixture_dir/origin.git"
repo="$fixture_dir/repo"
messages="$fixture_dir/messages"
fixture_repo "$repo" "$version" publish 1
cp "$fixture_root/scripts/release-materialize-tag-messages.mjs" "$repo/scripts/"
read -r _ subkey < <(fixture_keys "$fixture_dir/gpg")
stag() { GNUPGHOME="$fixture_dir/gpg" git -C "$repo" tag -s -a --cleanup=verbatim -u "$subkey!" -F "$2" "$1" "${3:-HEAD}"; }
fixture_commit "$repo"
git init -q --bare -b main "$origin"
git -C "$repo" remote set-url origin "$origin"
tags=("v$version" "bindings/go/ipcprims/v$version")
fixture_messages "$fixture_dir/src" "$version" "${tags[@]}"
for tag in "${tags[@]}"; do
	stag "$tag" "$fixture_dir/src/${tag//\//__}.txt"
done
git -C "$repo" cat-file tag "v$version" | grep -q 'BEGIN PGP SIGNATURE'
git -C "$repo" push -q origin main "${tags[@]/#/refs/tags/}"
run() {
	rm -rf "$messages" "$fixture_dir/ci"
	mkdir -p "$messages"
	git clone -q --no-tags "$origin" "$fixture_dir/ci"
	(cd "$fixture_dir/ci" && RELEASE_TAG="v$version" MESSAGE_DIR="$messages" node scripts/release-materialize-tag-messages.mjs)
}
run >/dev/null
for tag in "${tags[@]}"; do
	cmp "$fixture_dir/src/${tag//\//__}.txt" "$messages/${tag//\//__}.txt"
done

# Without the Go bindings module, only the canonical tag is fetched and written.
git -C "$repo" rm -rq bindings/go/ipcprims
fixture_commit "$repo" no-go-bindings
git -C "$repo" tag -d "${tags[@]}" >/dev/null
git -C "$repo" push -q origin --delete "${tags[@]/#/refs/tags/}"
stag "v$version" "$fixture_dir/src/v$version.txt"
git -C "$repo" push -q origin main "refs/tags/v$version"
run >/dev/null
[[ ! -e "$messages/bindings__go__ipcprims__v$version.txt" ]]

# Restore Go bindings module for negative controls.
mkdir -p "$repo/bindings/go/ipcprims"
printf 'module github.com/3leaps/ipcprims/bindings/go/ipcprims\n' >"$repo/bindings/go/ipcprims/go.mod"
fixture_commit "$repo" restore-go-bindings
git -C "$repo" tag -d "v$version" >/dev/null
git -C "$repo" push -q origin --delete "refs/tags/v$version"
for tag in "${tags[@]}"; do
	stag "$tag" "$fixture_dir/src/${tag//\//__}.txt"
done
git -C "$repo" push -q origin main "${tags[@]/#/refs/tags/}"
run >/dev/null

# A wrong subject or a missing footer fails.
retag() {
	git -C "$repo" tag -d "$1" >/dev/null
	stag "$1" "$2" "${3:-HEAD}"
	git -C "$repo" push -q -f origin "refs/tags/$1"
}
sed '1s/.*/Release 0.0.0/' "$fixture_dir/src/v$version.txt" >"$fixture_dir/bad-subject.txt"
retag "v$version" "$fixture_dir/bad-subject.txt"
expect_fail_with 'unexpected annotation subject' run
sed '/^Committer-of-Record/d' "$fixture_dir/src/v$version.txt" >"$fixture_dir/no-footer.txt"
retag "v$version" "$fixture_dir/no-footer.txt"
expect_fail_with 'attribution footer' run
retag "v$version" "$fixture_dir/src/v$version.txt"
run >/dev/null

# A companion tag at another commit fails, even when validly signed.
git -C "$repo" commit -q --allow-empty -m later
git -C "$repo" push -q origin main
retag "bindings/go/ipcprims/v$version" "$fixture_dir/src/bindings__go__ipcprims__v$version.txt" HEAD
expect_fail_with 'does not point at the release commit' run
retag "bindings/go/ipcprims/v$version" "$fixture_dir/src/bindings__go__ipcprims__v$version.txt" "v$version^{commit}"
run >/dev/null

# A tag absent from the remote fails the fetch.
git -C "$repo" push -q origin --delete "refs/tags/bindings/go/ipcprims/v$version"
expect_fail_with "couldn't find remote ref|failed to fetch refs/tags/bindings/go/ipcprims/v$version" run
echo '[ok] tag-message materialization controls passed'
