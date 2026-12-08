#!/usr/bin/env bash
# SPDX-License-Identifier: MIT OR Apache-2.0
# release-restore-tag-ref.sh resolves canonical and Go companion tags through
# the GitHub API with the job token (a stub curl answers from a fixture remote),
# repairs the peeled ref actions/checkout leaves, and refuses an absent,
# lightweight, replaced or misdirected tag, a missing token, and a malformed
# API answer.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd -P)"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
git init -q --bare -b main "$scratch/remote.git"
git init -q -b main "$scratch/source"
git -C "$scratch/source" config user.name 'Fixture Author'
git -C "$scratch/source" config user.email 'fixture@example.invalid'
printf 'fixture\n' >"$scratch/source/file"
printf '1.2.3\n' >"$scratch/source/VERSION"
cat >"$scratch/source/guard.sh" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
[[ "$(git cat-file -t "refs/tags/$1")" == tag ]]
[[ "$(git rev-parse "refs/tags/$1^{}")" == "$(git rev-parse HEAD)" ]]
SH
git -C "$scratch/source" add file VERSION guard.sh
git -C "$scratch/source" commit -qm 'fixture commit'
git -C "$scratch/source" tag -am 'Fixture release' v1.2.3
git -C "$scratch/source" tag -am 'Fixture Go module release' bindings/go/ipcprims/v1.2.3
commit="$(git -C "$scratch/source" rev-parse HEAD)"
object="$(git -C "$scratch/source" rev-parse refs/tags/v1.2.3)"
go_object="$(git -C "$scratch/source" rev-parse refs/tags/bindings/go/ipcprims/v1.2.3)"
git -C "$scratch/source" remote add origin "$scratch/remote.git"
git -C "$scratch/source" push -q origin main refs/tags/v1.2.3 refs/tags/bindings/go/ipcprims/v1.2.3
git clone -q "$scratch/remote.git" "$scratch/checkout"
git -C "$scratch/checkout" checkout -q --detach "$commit"
git -C "$scratch/checkout" fetch -q --no-tags origin "+$commit:refs/tags/v1.2.3" "+$commit:refs/tags/bindings/go/ipcprims/v1.2.3"
[[ "$(git -C "$scratch/checkout" cat-file -t refs/tags/v1.2.3)" == commit ]]
[[ "$(git -C "$scratch/checkout" cat-file -t refs/tags/bindings/go/ipcprims/v1.2.3)" == commit ]]

mkdir -p "$scratch/bin"
cat >"$scratch/bin/curl" <<SH
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "\$*" >>"$scratch/curl.argv"
cat >"$scratch/curl.config"
url="\${!#}"
tag="\${url#*/git/ref/tags/}"
[[ "\${FIXTURE_API_MODE:-ok}" != fail ]] || exit 22
if [[ "\${FIXTURE_API_MODE:-ok}" == garbage ]]; then printf 'not json'; exit 0; fi
line="\$(git -C "$scratch/remote.git" for-each-ref --format='%(objectname) %(objecttype)' "refs/tags/\$tag")"
[[ -n "\$line" ]] || exit 22
sha="\${line%% *}" type="\${line##* }"
sha="\${FIXTURE_API_SHA:-\$sha}"
ref="refs/tags/\$tag"
[[ "\${FIXTURE_API_MODE:-ok}" != otherref ]] || ref="refs/tags/v9.9.9"
printf '{"ref":"%s","object":{"type":"%s","sha":"%s"}}' "\$ref" "\$type" "\$sha"
SH
chmod +x "$scratch/bin/curl"
export PATH="$scratch/bin:$PATH" GITHUB_TOKEN=fixture-job-token
unset GITHUB_ACTIONS
restore() { IPCPRIMS_RELEASE_TAG="$1" bash "$root/scripts/release-restore-tag-ref.sh" >"$scratch/out" 2>&1; }
restore_arg() { bash "$root/scripts/release-restore-tag-ref.sh" "$1" >"$scratch/out" 2>&1; }
run_env() { env "$@" bash "$root/scripts/release-restore-tag-ref.sh" >"$scratch/out" 2>&1; }
refused() {
	local reason="$1"
	shift
	if "$@"; then
		echo "error: accepted, expected: $reason" >&2
		cat "$scratch/out" >&2
		exit 1
	fi
	grep -q -- "$reason" "$scratch/out" || {
		echo "error: refused for another reason than '$reason'" >&2
		cat "$scratch/out" >&2
		exit 1
	}
}
cd "$scratch/checkout"
git config user.name 'Fixture Author'
git config user.email 'fixture@example.invalid'
git remote set-url origin https://github.com/3leaps/ipcprims.git
git config url."$scratch/remote.git".insteadOf https://github.com/3leaps/ipcprims.git
if bash ./guard.sh v1.2.3 >/dev/null 2>&1; then
	echo 'error: strict guard accepted the checkout peeled-ref rewrite' >&2
	exit 1
fi

# Both canonical and companion Go module tags repair cleanly from the API answer.
restore v1.2.3 || {
	cat "$scratch/out" >&2
	exit 1
}
[[ "$(git rev-parse refs/tags/v1.2.3)" == "$object" && "$(git cat-file -t refs/tags/v1.2.3)" == tag ]]
bash ./guard.sh v1.2.3 >/dev/null

restore_arg bindings/go/ipcprims/v1.2.3 || {
	cat "$scratch/out" >&2
	exit 1
}
[[ "$(git rev-parse refs/tags/bindings/go/ipcprims/v1.2.3)" == "$go_object" && "$(git cat-file -t refs/tags/bindings/go/ipcprims/v1.2.3)" == tag ]]
bash ./guard.sh bindings/go/ipcprims/v1.2.3 >/dev/null

# The token reached curl on its config (stdin), never in argv.
grep -q 'Authorization: Bearer fixture-job-token' "$scratch/curl.config"
! grep -q 'fixture-job-token' "$scratch/curl.argv" || {
	echo 'error: the token appeared in curl argv' >&2
	exit 1
}

refused 'GITHUB_TOKEN (the job token) is required' run_env -u GITHUB_TOKEN IPCPRIMS_RELEASE_TAG=v1.2.3
refused 'remote release tag is absent' restore v1.2.4
refused 'canonical or Go module release tag required' restore_arg go/other/v1.2.3
refused 'remote release tag is absent' run_env FIXTURE_API_MODE=fail IPCPRIMS_RELEASE_TAG=v1.2.3
refused 'invalid JSON' run_env FIXTURE_API_MODE=garbage IPCPRIMS_RELEASE_TAG=v1.2.3
refused 'named another ref' run_env FIXTURE_API_MODE=otherref IPCPRIMS_RELEASE_TAG=v1.2.3
refused 'must be reached over https' run_env IPCPRIMS_GITHUB_API=http://api.example.invalid IPCPRIMS_RELEASE_TAG=v1.2.3
refused 'not accepted under GitHub Actions' run_env GITHUB_ACTIONS=true IPCPRIMS_GITHUB_API=https://api.example.invalid IPCPRIMS_RELEASE_TAG=v1.2.3

git config --add remote.origin.fetch '+refs/tags/*:refs/tags/*'
git tag -a -m 'Local substitute' local-substitute HEAD
substitute="$(git rev-parse refs/tags/local-substitute)"
git update-ref refs/tags/v1.2.3 "$commit"
refused "origin's tag object differs from the API answer" run_env FIXTURE_API_SHA="$substitute" IPCPRIMS_RELEASE_TAG=v1.2.3
[[ "$(git rev-parse refs/tags/v1.2.3)" == "$commit" ]] || {
	echo 'error: a fetch mapping moved the local tag before the comparison' >&2
	exit 1
}
git tag -d local-substitute >/dev/null
restore v1.2.3 || {
	cat "$scratch/out" >&2
	exit 1
}
[[ "$(git rev-parse refs/tags/v1.2.3)" == "$object" ]]
git config --unset-all remote.origin.fetch '\+refs/tags/\*:refs/tags/\*'
git config --unset url."$scratch/remote.git".insteadOf
git config url."$scratch/absent.git".insteadOf https://github.com/3leaps/ipcprims.git
refused 'origin release tag could not be fetched' restore v1.2.3
git config --unset url."$scratch/absent.git".insteadOf
git config url."$scratch/remote.git".insteadOf https://github.com/3leaps/ipcprims.git
cd "$root"

git -C "$scratch/source" tag -fa -m 'Different signature fixture' v1.2.3
git -C "$scratch/source" push -q --force origin refs/tags/v1.2.3
(
	cd "$scratch/checkout"
	refused 'differs from validated object' run_env IPCPRIMS_EXPECTED_TAG_OBJECT="$object" IPCPRIMS_RELEASE_TAG=v1.2.3
	[[ "$(git rev-parse refs/tags/v1.2.3)" == "$object" ]]
)
git -C "$scratch/remote.git" update-ref refs/tags/v1.2.3 "$commit"
(
	cd "$scratch/checkout"
	refused 'must be annotated' restore v1.2.3
)
printf 'changed\n' >>"$scratch/source/file"
git -C "$scratch/source" add file
git -C "$scratch/source" commit -qm 'another fixture commit'
git -C "$scratch/source" tag -fa -m 'Other fixture release' v1.2.3
git -C "$scratch/source" push -q --force origin main refs/tags/v1.2.3
(
	cd "$scratch/checkout"
	refused 'not the remote annotated tag at HEAD' restore v1.2.3
)
echo '[ok] tag restore: job-token API lookup (token on stdin, never argv), canonical + Go module peeled-ref repair, and refusals'
