#!/usr/bin/env bash
# The release tag set verifies only against the pin committed in the tagged
# commit, and only when every tag is annotated, signed by the committed signing
# subkey and points at one commit.
set -euo pipefail
# shellcheck disable=SC2119
# shellcheck source=scripts/release-test-fixture.sh
source "$(dirname "$0")/release-test-fixture.sh"
decernor="$(fixture_decernor)"
version=1.2.3
repo="$fixture_dir/repo"
messages="$fixture_dir/messages/v$version"
read -r primary subkey < <(fixture_keys "$fixture_dir/gpg")
read -r other_primary other_subkey < <(fixture_keys "$fixture_dir/gpg-other")

fixture_repo "$repo" "$version" publish 1
gpg --homedir "$fixture_dir/gpg" --batch --armor --export-options export-minimal --export "$subkey!" \
	>"$repo/docs/security/release-signing-keys.asc"
fixture_minisign_pub "$repo/docs/security/ipcprims-minisign.pub" 1
printf '%s\n' "$subkey" >"$repo/config/release/signing-subkey.txt"
fixture_commit "$repo" pins
IPCPRIMS_DECERNOR_BIN="$decernor" "$repo/scripts/release-insert-anchors.sh" >/dev/null
[[ "$(awk '$1=="gpg" {print $2}' "$repo/keys/expected-fingerprints.txt")" == "$primary" ]]
fixture_commit "$repo" anchors

tags=("v$version" "bindings/go/ipcprims/v$version")
fixture_messages "$messages" "$version" "${tags[@]}"
sign() {
	local home="$1" key="$2" tag="$3" target="${4:-HEAD}"
	GNUPGHOME="$home" GIT_COMMITTER_NAME='3 Leaps Infosec Team' GIT_COMMITTER_EMAIL=infosec@3leaps.net \
		git -C "$repo" tag -s -a --cleanup=verbatim -u "$key!" -F "$messages/${tag//\//__}.txt" "$tag" "$target"
}
for tag in "${tags[@]}"; do sign "$fixture_dir/gpg" "$subkey" "$tag"; done

# shellcheck disable=SC2120
verify() {
	(cd "$repo" && IPCPRIMS_RELEASE_TAG="v$version" RELEASE_DECERNOR_BIN="$decernor" ./scripts/verify-pinned-tag.sh "$@")
}
out="$(verify)"
[[ "$out" == *"2 signed tag(s) verified"* ]]

retag() { git -C "$repo" tag -d "$1" >/dev/null; }

# A tag that points at a different commit fails, even though it is validly signed.
git -C "$repo" commit -q --allow-empty -m later
retag "bindings/go/ipcprims/v$version"
sign "$fixture_dir/gpg" "$subkey" "bindings/go/ipcprims/v$version" HEAD
expect_fail_with 'tag must point at HEAD' verify
expect_fail_with "bindings/go/ipcprims/v$version does not point at the release commit" verify --published
retag "bindings/go/ipcprims/v$version"
sign "$fixture_dir/gpg" "$subkey" "bindings/go/ipcprims/v$version" "v$version^{commit}"
git -C "$repo" reset -q --hard "v$version^{commit}"
verify >/dev/null

# A lightweight tag fails.
retag "bindings/go/ipcprims/v$version"
git -C "$repo" tag "bindings/go/ipcprims/v$version"
expect_fail_with 'must be an annotated tag' verify
retag "bindings/go/ipcprims/v$version"
sign "$fixture_dir/gpg" "$subkey" "bindings/go/ipcprims/v$version"
verify >/dev/null

# A publishing workflow in the tagged commit that differs from its pin fails.
git -C "$repo" tag -d "${tags[@]}" >/dev/null
printf '# unreviewed\n' >>"$repo/.github/workflows/release.yml"
fixture_commit "$repo" unreviewed-workflow
for tag in "${tags[@]}"; do sign "$fixture_dir/gpg" "$subkey" "$tag"; done
expect_fail_with 'publishing workflow in the tagged commit differs' verify
git -C "$repo" tag -d "${tags[@]}" >/dev/null
git -C "$repo" reset -q --hard HEAD~1
for tag in "${tags[@]}"; do sign "$fixture_dir/gpg" "$subkey" "$tag"; done
verify >/dev/null

# A tag signed by a key that is not the committed subkey fails.
retag "bindings/go/ipcprims/v$version"
sign "$fixture_dir/gpg-other" "$other_subkey" "bindings/go/ipcprims/v$version"
expect_fail_with 'signature is invalid under the pin|not signed by the committed signing subkey' verify
retag "bindings/go/ipcprims/v$version"
sign "$fixture_dir/gpg" "$subkey" "bindings/go/ipcprims/v$version"
verify >/dev/null

# A wrong tagger fails.
retag "v$version"
GNUPGHOME="$fixture_dir/gpg" GIT_COMMITTER_NAME='Someone Else' GIT_COMMITTER_EMAIL=else@example.invalid \
	git -C "$repo" tag -s -a --cleanup=verbatim -u "$subkey!" -F "$messages/v$version.txt" "v$version" HEAD
expect_fail_with 'tagger differs' verify
retag "v$version"
sign "$fixture_dir/gpg" "$subkey" "v$version"
verify >/dev/null

# A missing tag from the set fails.
retag "bindings/go/ipcprims/v$version"
expect_fail_with "bindings/go/ipcprims/v$version is absent" verify
sign "$fixture_dir/gpg" "$subkey" "bindings/go/ipcprims/v$version"
verify >/dev/null

# Working-tree edits to the pins are never consulted.
gpg --homedir "$fixture_dir/gpg-other" --batch --armor --export-options export-minimal --export "$other_subkey!" \
	>"$repo/docs/security/release-signing-keys.asc"
printf '%s\n' "$other_subkey" >"$repo/config/release/signing-subkey.txt"
verify >/dev/null
git -C "$repo" checkout -q -- docs/security config/release

# A subkey file that names a different subkey fails at the committed source.
git -C "$repo" tag -d "${tags[@]}" >/dev/null
printf '%s\n' "$other_subkey" >"$repo/config/release/signing-subkey.txt"
fixture_commit "$repo" wrong-subkey
for tag in "${tags[@]}"; do sign "$fixture_dir/gpg" "$subkey" "$tag"; done
expect_fail_with 'not signed by the committed signing subkey' verify

# Without the Go bindings module in the tagged tree, its tag is not required.
git -C "$repo" tag -d "${tags[@]}" >/dev/null
printf '%s\n' "$subkey" >"$repo/config/release/signing-subkey.txt"
git -C "$repo" rm -rq bindings/go/ipcprims
fixture_commit "$repo" no-go-bindings
sign "$fixture_dir/gpg" "$subkey" "v$version"
out="$(verify)"
[[ "$out" == *"1 signed tag(s) verified"* ]]
[[ "$other_primary" != "$primary" ]]

# --published decides the set from the tagged commit.
git -C "$repo" tag -d "v$version" >/dev/null
git -C "$repo" checkout -q HEAD~2 -- bindings
fixture_commit "$repo" module-back
for tag in "${tags[@]}"; do sign "$fixture_dir/gpg" "$subkey" "$tag"; done
verify >/dev/null
retag "bindings/go/ipcprims/v$version"
printf '{"surfaces":{"go":{"disposition":"skip","retained_version":"0.0.1"}}}\n' >"$repo/docs/releases/v$version.json"
git -C "$repo" rm -rq bindings/go/ipcprims
fixture_commit "$repo" later-skip-no-module
expect_fail_with "bindings/go/ipcprims/v$version is absent" verify --published
sign "$fixture_dir/gpg" "$subkey" "bindings/go/ipcprims/v$version" "v$version^{commit}"
out="$(verify --published)"
[[ "$out" == *"2 signed tag(s) verified"* ]]

printf '9.9.9\n' >"$repo/VERSION"
printf '{"surfaces":{"go":{"disposition":"publish"}}}\n' >"$repo/docs/releases/v9.9.9.json"
fixture_commit "$repo" next-version
out="$(verify --published)"
[[ "$out" == *"2 signed tag(s) verified"* ]]
printf 'Release 9.9.9\n' >"$messages/v9.9.9.txt"
sign "$fixture_dir/gpg" "$subkey" v9.9.9 "v$version^{commit}"
expect_fail_with 'cannot resolve the release tag set' bash -c "cd '$repo' && IPCPRIMS_RELEASE_TAG=v9.9.9 RELEASE_DECERNOR_BIN='$decernor' ./scripts/verify-pinned-tag.sh --published"
out="$(cd "$repo" && env -u RELEASE_DECERNOR_BIN IPCPRIMS_DECERNOR_BIN="$decernor" IPCPRIMS_RELEASE_TAG="v$version" ./scripts/verify-pinned-tag.sh --published)"
[[ "$out" == *"2 signed tag(s) verified"* ]]
echo '[ok] verify-pinned-tag controls passed'
