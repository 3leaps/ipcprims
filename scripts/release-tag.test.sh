#!/usr/bin/env bash
# make release-tag checks every input before it signs anything, signs the whole
# set at HEAD, and a failure part way through leaves no tag behind.
set -euo pipefail
# shellcheck disable=SC2119
# shellcheck source=scripts/release-test-fixture.sh
source "$(dirname "$0")/release-test-fixture.sh"
decernor="$(fixture_decernor)"
version=1.2.3
repo="$fixture_dir/repo"
origin="$fixture_dir/origin.git"
messages="$fixture_dir/messages/v$version"
read -r _ subkey < <(fixture_keys "$fixture_dir/gpg")
fixture_repo "$repo" "$version" publish 1
cp "$fixture_root/scripts/"{release-tag.sh,release-verify-tag.sh,release-tag-operator.sh,release-push-tag.sh,release-verify-remote-tag.sh} "$repo/scripts/"
cp "$fixture_root/Makefile" "$repo/Makefile"
gpg --homedir "$fixture_dir/gpg" --batch --armor --export-options export-minimal --export "$subkey!" \
	>"$repo/docs/security/release-signing-keys.asc"
fixture_minisign_pub "$repo/docs/security/ipcprims-minisign.pub" 1
printf '%s\n' "$subkey" >"$repo/config/release/signing-subkey.txt"
fixture_commit "$repo" pins
IPCPRIMS_DECERNOR_BIN="$decernor" "$repo/scripts/release-insert-anchors.sh" >/dev/null
fixture_commit "$repo" anchors
git init -q --bare -b main "$origin"
git -C "$repo" push -q "$origin" main
git -C "$repo" fetch -q "$origin" '+refs/heads/main:refs/remotes/origin/main'
git -C "$repo" config "url.$origin.insteadOf" https://github.com/3leaps/ipcprims.git
tags=("v$version" "bindings/go/ipcprims/v$version")
fixture_messages "$messages" "$version" "${tags[@]}"
# shellcheck disable=SC2120
tag_run() {
	local unset=()
	while [[ "${1:-}" == -u ]]; do
		unset+=("$1" "$2")
		shift 2
	done
	(cd "$repo" && env IPCPRIMS_RELEASE_TAG="v$version" IPCPRIMS_TAG_MESSAGE_DIR="$messages" \
		IPCPRIMS_TAGGER_NAME='3 Leaps Infosec Team' IPCPRIMS_TAGGER_EMAIL=infosec@3leaps.net \
		IPCPRIMS_PGP_KEY_ID="$subkey!" IPCPRIMS_GPG_HOMEDIR="$fixture_dir/gpg" \
		IPCPRIMS_DECERNOR_BIN="$decernor" "$@" env ${unset[@]+"${unset[@]}"} ./scripts/release-tag.sh)
}
no_tags() { [[ -z "$(git -C "$repo" tag -l)" ]]; }
real_git="$(command -v git)"
mkdir -p "$fixture_dir/spy"
cat >"$fixture_dir/spy/git" <<SH
#!/usr/bin/env bash
[[ " \$* " == *" tag "* && " \$* " == *" -s "* ]] && echo "\$*" >>"$fixture_dir/signed.log"
exec "$real_git" "\$@"
SH
chmod +x "$fixture_dir/spy/git"
nothing_signed() { [[ ! -s "$fixture_dir/signed.log" ]] && no_tags; }

rm -f "$fixture_dir/signed.log"
expect_fail_with 'IPCPRIMS_DECERNOR_BIN is required' tag_run -u IPCPRIMS_DECERNOR_BIN PATH="$fixture_dir/spy:$PATH"
nothing_signed
expect_fail_with 'absolute executable' tag_run IPCPRIMS_DECERNOR_BIN=decernor PATH="$fixture_dir/spy:$PATH"
nothing_signed
expect_fail_with 'IPCPRIMS_YAMLPRIMS_BIN is required' tag_run -u IPCPRIMS_YAMLPRIMS_BIN PATH="$fixture_dir/spy:$PATH"
nothing_signed
printf '#!/usr/bin/env bash\nexit 0\n' >"$fixture_dir/fake-yamlprims"
chmod +x "$fixture_dir/fake-yamlprims"
expect_fail_with 'is not a released yamlprims binary' tag_run IPCPRIMS_YAMLPRIMS_BIN="$fixture_dir/fake-yamlprims" PATH="$fixture_dir/spy:$PATH"
nothing_signed
expect_fail_with 'differs from config/release/signing-subkey.txt' tag_run IPCPRIMS_PGP_KEY_ID="$(printf 'F%.0s' $(seq 40))!"
no_tags
expect_fail_with 'committed tagger identity' tag_run IPCPRIMS_TAGGER_NAME=Someone
no_tags
mv "$messages/bindings__go__ipcprims__v$version.txt" "$fixture_dir/held.txt"
expect_fail_with "tag message for bindings/go/ipcprims/v$version is missing" tag_run
no_tags
mv "$fixture_dir/held.txt" "$messages/bindings__go__ipcprims__v$version.txt"

# A signing failure on the companion tag rolls back the tags this run created.
mkdir -p "$fixture_dir/bin"
cat >"$fixture_dir/bin/git" <<SH
#!/usr/bin/env bash
if [[ " \$* " == *" tag "* && " \$* " == *" bindings/go/ipcprims/v$version "* && " \$* " == *" -s "* ]]; then
	echo 'simulated signing failure' >&2
	exit 1
fi
exec "$real_git" "\$@"
SH
chmod +x "$fixture_dir/bin/git"
expect_fail_with 'simulated signing failure' tag_run PATH="$fixture_dir/bin:$PATH"
no_tags

mkdir -p "$fixture_dir/opspy"
cat >"$fixture_dir/opspy/git" <<SH
#!/usr/bin/env bash
case "\$1" in fetch | push) echo "\$*" >>"$fixture_dir/ops.log" ;; tag) [[ " \$* " == *" -s "* ]] && echo "\$*" >>"$fixture_dir/ops.log" ;; esac
exec "$real_git" "\$@"
SH
chmod +x "$fixture_dir/opspy/git"
make_run() {
	local unset=()
	while [[ "${1:-}" == -u ]]; do
		unset+=("$1" "$2")
		shift 2
	done
	local target="$1"
	shift
	(cd "$repo" && env -u RELEASE_TAG IPCPRIMS_RELEASE_TAG="v$version" IPCPRIMS_TAG_MESSAGE_DIR="$messages" \
		IPCPRIMS_TAGGER_NAME='3 Leaps Infosec Team' IPCPRIMS_TAGGER_EMAIL=infosec@3leaps.net \
		IPCPRIMS_PGP_KEY_ID="$subkey!" IPCPRIMS_GPG_HOMEDIR="$fixture_dir/gpg" IPCPRIMS_DECERNOR_BIN="$decernor" \
		PATH="$fixture_dir/opspy:$PATH" "$@" env ${unset[@]+"${unset[@]}"} make -s "$target")
}
for target in release-tag release-push-tag; do
	for bad in unset relative impostor; do
		rm -f "$fixture_dir/ops.log"
		case "$bad" in
		unset) expect_fail_with 'IPCPRIMS_DECERNOR_BIN is required' make_run -u IPCPRIMS_DECERNOR_BIN "$target" ;;
		relative) expect_fail_with 'absolute executable' make_run "$target" IPCPRIMS_DECERNOR_BIN=decernor ;;
		impostor)
			printf '#!/bin/sh\necho "notdecernor 9.9.9"\n' >"$fixture_dir/impostor"
			chmod +x "$fixture_dir/impostor"
			expect_fail_with 'does not identify as decernor' make_run "$target" IPCPRIMS_DECERNOR_BIN="$fixture_dir/impostor"
			;;
		esac
		[[ ! -s "$fixture_dir/ops.log" ]] || {
			echo "error: make $target reached $(paste -sd, "$fixture_dir/ops.log") with a bad checker ($bad)" >&2
			exit 1
		}
		no_tags
	done
done

real_gpg="$(command -v gpg)"
real_gpgconf="$(command -v gpgconf)"
mkdir -p "$fixture_dir/card"
cat >"$fixture_dir/card/gpg" <<SH
#!/usr/bin/env bash
case " \$* " in
*" --export-secret-keys "* | *" --export-secret-subkeys "*)
	echo 'gpg: secret key export refused (card stub)' >&2
	exit 2
	;;
esac
if [[ " \$* " == *" --sign "* || " \$* " == *" -bsau "* || " \$* " == *" --detach-sign "* ]]; then
	echo "sign GNUPGHOME=\${GNUPGHOME:-}" >>"$fixture_dir/card.log"
fi
exec "$real_gpg" "\$@"
SH
cat >"$fixture_dir/card/gpgconf" <<SH
#!/usr/bin/env bash
if [[ " \$* " == *" --kill "* && " \$* " == *" $fixture_dir/gpg "* ]]; then
	echo 'gpgconf: refusing to kill the operator agent' >&2
	exit 2
fi
exec "$real_gpgconf" "\$@"
SH
chmod +x "$fixture_dir/card/gpg" "$fixture_dir/card/gpgconf"
git -C "$repo" config gpg.format ssh
out="$(tag_run PATH="$fixture_dir/card:$PATH")"
git -C "$repo" config --unset gpg.format
[[ "$out" == *"2 signed tag(s) created locally"* ]]
[[ "$(grep -c "^sign " "$fixture_dir/card.log")" -ge 2 ]]
if grep -v "^sign GNUPGHOME=$fixture_dir/gpg\$" "$fixture_dir/card.log"; then
	echo 'error: a tag was signed outside the operator GnuPG home' >&2
	exit 1
fi
head="$(git -C "$repo" rev-parse HEAD)"
for tag in "${tags[@]}"; do
	[[ "$(git -C "$repo" rev-parse "$tag^{commit}")" == "$head" ]]
	git -C "$repo" cat-file tag "$tag" | grep -q 'BEGIN PGP SIGNATURE'
done
[[ -z "$(git -C "$origin" tag -l)" ]]
expect_fail_with 'local tag v1.2.3 already exists' tag_run

make_run release-push-tag >/dev/null
[[ "$(git -C "$origin" tag -l | sort | paste -sd, -)" == "bindings/go/ipcprims/v$version,v$version" ]]
printf '9.9.9\n' >"$repo/VERSION"
printf '{"surfaces":{"go":{"disposition":"publish"}}}\n' >"$repo/docs/releases/v9.9.9.json"
fixture_commit "$repo" next-version
(cd "$repo" && IPCPRIMS_RELEASE_TAG="v$version" IPCPRIMS_DECERNOR_BIN="$decernor" ./scripts/release-verify-remote-tag.sh) >/dev/null
echo '[ok] release-tag controls passed'
