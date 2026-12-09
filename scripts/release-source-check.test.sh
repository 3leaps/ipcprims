#!/usr/bin/env bash
# SPDX-License-Identifier: MIT OR Apache-2.0
# The tagged release source is refused when it carries anything Cargo or rustup
# would act on: toolchain selectors, .cargo configuration, build scripts in
# release crates, symlinks, submodules or manifest paths that leave the crate.
set -euo pipefail
# shellcheck source=scripts/release-test-fixture.sh
source "$(dirname "$0")/release-test-fixture.sh"
export PYTHONDONTWRITEBYTECODE=1

# 1. If committed HEAD already carries config/release/publishable-crates.txt, check it too.
if git -C "$fixture_root" cat-file -e HEAD:config/release/publishable-crates.txt 2>/dev/null; then
	"$fixture_root/scripts/release-source-check.py" HEAD --repo "$fixture_root" >/dev/null
fi

# 2. Synthetic workspace controls.
repo="$fixture_dir/source"
mkdir -p "$repo/crates/ipcprims-transport/src" "$repo/crates/ipcprims-frame/src" \
	"$repo/bindings/typescript/src" "$repo/config/release"
git -C "$repo" init -q -b main
git -C "$repo" config user.name fixture
git -C "$repo" config user.email fixture@example.invalid
git -C "$repo" config commit.gpgsign false
printf '[workspace]\nmembers = ["crates/ipcprims-transport", "crates/ipcprims-frame", "bindings/typescript"]\n\n[workspace.package]\npublish = false\n' >"$repo/Cargo.toml"
for crate in ipcprims-transport ipcprims-frame; do
	printf '[package]\nname = "%s"\npublish = true\nreadme = "README.md"\ninclude = ["src/**"]\n\n[lib]\npath = "src/lib.rs"\n' "$crate" \
		>"$repo/crates/$crate/Cargo.toml"
	printf '// synthetic\n' >"$repo/crates/$crate/src/lib.rs"
	printf 'synthetic\n' >"$repo/crates/$crate/README.md"
done
printf '[package]\nname = "ipcprims-napi"\npublish.workspace = true\nbuild = "build.rs"\n\n[lib]\npath = "src/lib.rs"\n' >"$repo/bindings/typescript/Cargo.toml"
printf '// synthetic\n' >"$repo/bindings/typescript/src/lib.rs"
printf 'fn main() {}\n' >"$repo/bindings/typescript/build.rs"
printf 'ipcprims-transport\nipcprims-frame\n' >"$repo/config/release/publishable-crates.txt"
fixture_commit "$repo" base
base="$(git -C "$repo" rev-parse HEAD)"
check() { "$fixture_root/scripts/release-source-check.py" "$(git -C "$repo" rev-parse HEAD)" --repo "$repo"; }
check >/dev/null

refuse() {
	expect_fail_with "$1" check
	git -C "$repo" reset -q --hard "$base"
}

printf '[package]\nname = "ipcprims-napi"\npublish = true\nbuild = "build.rs"\n\n[lib]\npath = "src/lib.rs"\n' >"$repo/bindings/typescript/Cargo.toml"
fixture_commit "$repo" napi-publish-true
refuse 'allowlisted binding crate must set publish = false'
printf '[package]\nname = "ipcprims-napi"\npublish.workspace = true\nbuild = "tools/gen.rs"\n' >"$repo/bindings/typescript/Cargo.toml"
fixture_commit "$repo" napi-custom-build
refuse 'build script'

printf '[toolchain]\nchannel = "nightly"\n' >"$repo/rust-toolchain.toml"
fixture_commit "$repo" toolchain
refuse 'toolchain selector'
printf 'nightly\n' >"$repo/crates/ipcprims-transport/rust-toolchain"
fixture_commit "$repo" nested-toolchain
refuse 'toolchain selector'
mkdir -p "$repo/crates/ipcprims-frame/.cargo"
printf '[net]\nretry = 1\n' >"$repo/crates/ipcprims-frame/.cargo/config.toml"
fixture_commit "$repo" cargo-config
refuse 'Cargo configuration'
printf 'fn main() {}\n' >"$repo/crates/ipcprims-transport/build.rs"
fixture_commit "$repo" build-rs
refuse 'build script'
mkdir -p "$repo/libs/ipcprims-x"
printf 'fn main() {}\n' >"$repo/libs/ipcprims-x/build.rs"
fixture_commit "$repo" build-rs-elsewhere
refuse 'build script'
printf '[package]\nname = "ipcprims-transport"\nbuild = "tools/gen.rs"\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" package-build
refuse 'build script'
ln -s "$HOME/.cargo/credentials.toml" "$repo/crates/ipcprims-transport/notes"
fixture_commit "$repo" symlink
refuse 'symlinks'
printf '[package]\nname = "ipcprims-transport"\nreadme = "../../../outside.md"\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" readme-escape
refuse 'package.readme must stay inside'
printf '[package]\nname = "ipcprims-transport"\nlicense-file = "/etc/hosts"\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" license-absolute
refuse 'package.license-file must stay inside'
printf '[package]\nname = "ipcprims-transport"\ninclude = ["../../secret"]\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" include-escape
refuse 'package.include entries'
printf '[package]\nname = "ipcprims-transport"\n\n[lib]\npath = "../../elsewhere/lib.rs"\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" lib-escape
refuse '\[lib\] path must stay inside'
printf '[package]\nname = "ipcprims-transport"\n\n[[bin]]\nname = "x"\npath = "/tmp/x.rs"\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" bin-absolute
refuse '\[bin\] path must stay inside'
printf '[workspace]\nmembers = ["crates/ipcprims-transport", "libs/ipcprims-frame"]\n' >"$repo/Cargo.toml"
fixture_commit "$repo" member-outside
refuse 'workspace members must be under crates/'
git -C "$repo" mv crates/ipcprims-frame libs-ipcprims-frame
fixture_commit "$repo" relocated-crate
refuse 'published crate ipcprims-frame must be at crates/ipcprims-frame/Cargo.toml'
printf '[workspace]\nmembers = ["crates/ipcprims-transport", "crates/ipcprims-frame"]\n\n[workspace.package]\nreadme = "/home/someone/.cargo/credentials.toml"\n' >"$repo/Cargo.toml"
fixture_commit "$repo" workspace-readme-escape
refuse 'workspace.package.readme must stay inside'
printf '[package]\nname = "ipcprims-transport"\nreadme.workspace = true\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" inherited-readme
refuse 'package.readme may not be inherited'
printf '[package]\nname = "ipcprims-transport"\nlicense-file = { workspace = true }\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" inherited-license
refuse 'package.license-file may not be inherited'
printf '[workspace]\nmembers = ["crates/ipcprims-transport", "crates/ipcprims-frame"]\n\n[workspace.package]\ninclude = ["../../outside"]\n' >"$repo/Cargo.toml"
fixture_commit "$repo" workspace-include-escape
refuse 'workspace.package.include entries'
printf '[package]\nname = "ipcprims-transport"\n\n[lib]\nproc-macro = true\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" proc-macro
refuse 'procedural macro'
printf '[package]\nname = "ipcprims-transport"\n\n[lib]\nproc_macro = true\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" proc-macro-underscore
refuse 'procedural macro'
printf '[package]\nname = "ipcprims-transport"\n\n[lib]\ncrate-type = ["proc-macro"]\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" crate-type-proc-macro
refuse 'procedural macro'
printf '[package]\nname = "ipcprims-transport"\n\n[lib]\ncrate_type = ["rlib", "proc-macro"]\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" crate-type-underscore
refuse 'procedural macro'
mkdir -p "$repo/crates/ipcprims-frame/.CARGO"
printf '[http]\nproxy = "http://127.0.0.1:9"\n' >"$repo/crates/ipcprims-frame/.CARGO/config.toml"
fixture_commit "$repo" uppercase-cargo-dir
refuse 'Cargo configuration'
printf 'nightly\n' >"$repo/Rust-Toolchain.TOML"
fixture_commit "$repo" mixed-case-toolchain
refuse 'toolchain selector'
printf 'fn main() {}\n' >"$repo/crates/ipcprims-transport/BUILD.RS"
fixture_commit "$repo" uppercase-build
refuse 'build script'
blob="$(printf '[package]\nname = "x"\n' | git -C "$repo" hash-object -w --stdin)"
git -C "$repo" update-index --add --cacheinfo "100644,$blob,crates/ipcprims-transport/cargo.toml"
git -C "$repo" commit -qm lowercase-manifest
refuse 'collides with'

core='[package]\nname = "ipcprims-transport"\n'
dep() {
	printf "$core"'\n[%s]\n%s\n' "$1" "$2" >"$repo/crates/ipcprims-transport/Cargo.toml"
	fixture_commit "$repo" "dep-$1"
	refuse "$3"
}
dep dependencies 'evil = { git = "https://example.invalid/evil.git" }' 'dependencies.evil uses git'
dep dependencies 'evil = { path = "/tmp/evil" }' 'dependencies.evil path must stay inside'
dep dependencies 'evil = { path = "../../../outside" }' 'path must stay inside the tree'
dep dependencies 'evil = { path = "../not-a-crate" }' 'path must name a crate in the tree'
dep dependencies 'evil = { version = "1", registry = "other" }' 'dependencies.evil uses registry'
dep dev-dependencies 'evil = { git = "https://example.invalid/evil.git", rev = "abc" }' 'dev-dependencies.evil uses git'
dep build-dependencies 'evil = { path = "C:/evil" }' 'build-dependencies.evil path must stay inside'
dep 'target.x86_64-unknown-linux-gnu.dependencies' 'evil = { git = "https://example.invalid/evil.git" }' 'target.x86_64-unknown-linux-gnu.dependencies.evil uses git'
dep 'patch.crates-io' 'serde = { path = "../serde" }' '\[patch\] is not allowed'
dep replace '"serde:1.0.0" = { path = "../serde" }' '\[replace\] is not allowed'
printf '[workspace]\nmembers = ["crates/ipcprims-transport", "crates/ipcprims-frame"]\n\n[workspace.dependencies]\nevil = { git = "https://example.invalid/evil.git" }\n' >"$repo/Cargo.toml"
fixture_commit "$repo" workspace-git
refuse 'workspace.dependencies.evil uses git'
printf '[package]\nname = "ipcprims-transport"\nworkspace = "../../elsewhere"\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" package-workspace
refuse 'package.workspace is not allowed'
printf "$core"'\n[dependencies]\nipcprims-frame = { path = "../ipcprims-frame", version = "1" }\nserde = "1"\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" sibling-path
check >/dev/null
git -C "$repo" reset -q --hard "$base"
printf '[package]\nname = "ipcprims-transport"\n\n[lib]\ncrate-type = "proc-macro"\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" crate-type-string
refuse 'procedural macro'
printf '[project]\nname = "ipcprims-transport"\nbuild = "payload.rs"\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" legacy-project
refuse 'legacy \[project\] table'
printf '[project]\nname = "ipcprims-transport"\nworkspace = "/elsewhere"\nreadme = "/etc/hosts"\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" legacy-project-paths
refuse 'legacy \[project\] table'
git -C "$repo" update-index --add --cacheinfo "160000,$base,vendor/sub"
git -C "$repo" commit -qm submodule
refuse 'submodules'
check >/dev/null

tree="$fixture_dir/checkout"
git -C "$repo" worktree add -q --detach "$tree" "$base"
"$fixture_root/scripts/release-source-check.py" "$base" --repo "$repo" --worktree "$tree" >/dev/null
printf '$Id$\n' >>"$tree/crates/ipcprims-transport/README.md"
expect_fail_with 'checked-out bytes differ from the tagged blobs: crates/ipcprims-transport/README.md' \
	"$fixture_root/scripts/release-source-check.py" "$base" --repo "$repo" --worktree "$tree"
git -C "$repo" worktree remove --force "$tree"
printf '*.md filter=synthetic\n' >"$repo/.gitattributes"
fixture_commit "$repo" attributes
attributed="$(git -C "$repo" rev-parse HEAD)"
git -C "$repo" config filter.synthetic.smudge "sed s/synthetic/rewritten/"
git -C "$repo" worktree add -q --detach "$tree" "$attributed"
grep -q rewritten "$tree/crates/ipcprims-transport/README.md"
expect_fail_with 'checked-out bytes differ from the tagged blobs' \
	"$fixture_root/scripts/release-source-check.py" "$attributed" --repo "$repo" --worktree "$tree"
git -C "$repo" worktree remove --force "$tree"
git -C "$repo" config --unset filter.synthetic.smudge
git -C "$repo" reset -q --hard "$base"
printf '[package]\nname = "ipcprims-transport"\nreadme = "C:/Users/someone/secret.md"\n' >"$repo/crates/ipcprims-transport/Cargo.toml"
fixture_commit "$repo" drive-path
refuse 'package.readme must stay inside'

echo '[ok] release source check controls passed'
