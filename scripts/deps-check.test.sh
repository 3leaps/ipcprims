#!/usr/bin/env bash
# SPDX-License-Identifier: MIT OR Apache-2.0
# The leaf-dependency guard refuses another *prims crate or a fulmen crate
# (any name containing "fulmen") however it is declared, and accepts the
# workspace's own crates. The Go modules must have no require/replace
# directives, and the TypeScript package has no runtime dependencies.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd -P)"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
git -C "$root" archive HEAD Cargo.toml Cargo.lock crates go.mod \
	bindings/go/ipcprims/go.mod \
	bindings/typescript/Cargo.toml bindings/typescript/build.rs bindings/typescript/src \
	bindings/typescript/package.json bindings/typescript/package-lock.json \
	bindings/typescript/npm | tar -x -C "$scratch"
mkdir -p "$scratch/scripts"
cp "$root/scripts/deps-check.sh" "$scratch/scripts/"
chmod +x "$scratch/scripts/deps-check.sh"
manifest="$scratch/crates/ipcprims-frame/Cargo.toml"
cp "$manifest" "$scratch/frame.toml"
check() { (cd "$scratch" && scripts/deps-check.sh) >"$scratch/out" 2>&1; }
check || {
	cat "$scratch/out" >&2
	echo 'error: pristine tree refused' >&2
	exit 1
}
refused() {
	cp "$scratch/frame.toml" "$manifest"
	printf '%s\n' "$1" >>"$manifest"
	if check; then
		echo "error: accepted: $1" >&2
		exit 1
	fi
	grep -q 'depends on another prim or on a fulmen crate' "$scratch/out" || {
		echo "error: refused for another reason: $1" >&2
		cat "$scratch/out" >&2
		exit 1
	}
}
refused $'[dev-dependencies.rsfulmen]\nversion = "1" # : ipcprims-'
refused $'[dev-dependencies.other-prims]\nversion = "1"'
refused $'[dev-dependencies.other_prims]\nversion = "1"'
refused $'[dev-dependencies.x]\npackage = "sysprims"\nversion = "1"'
refused $'[build-dependencies.examplprims-core]\nversion = "1"'
refused $'[target.\'cfg(unix)\'.dependencies.someprims]\nversion = "1"'
refused $'[dev_dependencies.other-prims]\nversion = "1"'
refused $'[build_dependencies.rsfulmen]\nversion = "1"'
refused $'[target.\'cfg(unix)\'.dev_dependencies.someprims]\nversion = "1"'
refused $'[dependencies.fulmen-core]\nversion = "1"'
refused $'[dev-dependencies.gofulmen_bridge]\nversion = "1"'
refused $'[dependencies.x]\npackage = "rsfulmen-sys"\nversion = "1"'
refused $'[build-dependencies.myfulmenlib]\nversion = "1"'
refused $'[dependencies.ipcprims-fulmen]\npath = "../ipcprims-fulmen"'
refused $'[dependencies."fulmen-\xce\xbb"]\nversion = "1"'
refused $'[dependencies.FulMen]\nversion = "1"'
refused $'[dependencies."\xce\xbbprims"]\nversion = "1"'
refused $'[dev-dependencies.ipcprims-transport]\nversion = "0.1"'
refused $'[dev-dependencies.x]\npackage = "ipcprims-transport"\npath = "../../vendor/ipcprims-transport"'
refused $'[dev-dependencies.x]\npackage = "ipcprims-transport"\ngit = "https://example.invalid/ipcprims"'

# TypeScript package controls
cp "$scratch/frame.toml" "$manifest"
pkg_refused() {
	local file="$scratch/$1" edit="$2" expect="$3"
	cp "$file" "$scratch/pkg.orig"
	python3 -I -c "$edit" "$file"
	if check; then
		echo "error: accepted: $1 after: $edit" >&2
		exit 1
	fi
	grep -qF "$expect" "$scratch/out" || {
		echo "error: $1 refused for another reason: $edit" >&2
		cat "$scratch/out" >&2
		exit 1
	}
	cp "$scratch/pkg.orig" "$file"
}
js_set='import json,sys; p=sys.argv[1]; d=json.load(open(p))'
for key in dependencies optionalDependencies peerDependencies bundleDependencies; do
	pkg_refused bindings/typescript/package.json "$js_set""; d['$key']={'left-pad':'1'}; json.dump(d,open(p,'w'))" "$key must be empty"
done
pkg_refused bindings/typescript/package.json "$js_set""; d.setdefault('devDependencies',{})['@fulmenhq/tsfulmen']='1'; json.dump(d,open(p,'w'))" 'devDependencies @fulmenhq/tsfulmen'
pkg_refused bindings/typescript/npm/linux-x64-gnu/package.json "$js_set""; d['dependencies']={'@3leaps/sysprims':'0.1.0'}; json.dump(d,open(p,'w'))" 'bindings/typescript/npm/linux-x64-gnu/package.json: dependencies must be empty'
pkg_refused bindings/typescript/npm/linux-x64-gnu/package.json "$js_set""; d.setdefault('devDependencies',{})['@fulmenhq/tsfulmen']='1'; json.dump(d,open(p,'w'))" 'bindings/typescript/npm/linux-x64-gnu/package.json: devDependencies @fulmenhq/tsfulmen'
pkg_refused bindings/typescript/package-lock.json "$js_set""; d['packages']['node_modules/@acme/jsonprims']={'version':'1.0.0'}; json.dump(d,open(p,'w'))" 'package-lock.json: node_modules/@acme/jsonprims'
check || {
	cat "$scratch/out" >&2
	echo 'error: pristine tree refused after the package controls' >&2
	exit 1
}

# Unreadable graph (lockfile mismatch) fails rather than skipping
cp "$scratch/frame.toml" "$manifest"
printf '%s\n' '[dev-dependencies.nonexistent_probe_crate]' 'version = "1"' >>"$manifest"
if check; then
	echo 'error: accepted with an unreadable dependency graph' >&2
	exit 1
fi
grep -q 'cargo metadata failed' "$scratch/out" || {
	echo 'error: graph failure not reported' >&2
	cat "$scratch/out" >&2
	exit 1
}
cp "$scratch/frame.toml" "$manifest"

# Stubbed cargo metadata controls
mkdir -p "$scratch/bin"
real_cargo="$(command -v cargo)"
core="{\"name\":\"ipcprims-transport\",\"source\":null,\"manifest_path\":\"$scratch/crates/ipcprims-transport/Cargo.toml\"}"
# shellcheck disable=SC2016 # expands in the stub
printf '#!/bin/bash\nif [[ "$1" == metadata ]]; then echo %q; exit 0; fi\nexec %q "$@"\n' \
	"{\"packages\":[$core,{\"name\":\"other-prims\"}]}" "$real_cargo" >"$scratch/bin/cargo"
chmod +x "$scratch/bin/cargo"
if (cd "$scratch" && PATH="$scratch/bin:$PATH" scripts/deps-check.sh) >"$scratch/out" 2>&1; then
	echo 'error: accepted a forbidden package in the resolved graph' >&2
	exit 1
fi
grep -q 'appears in the resolved dependency graph' "$scratch/out" || {
	echo 'error: graph refusal not reported' >&2
	cat "$scratch/out" >&2
	exit 1
}
# shellcheck disable=SC2016 # expands in the stub
printf '#!/bin/bash\nif [[ "$1" == metadata ]]; then echo %q; exit 0; fi\nexec %q "$@"\n' \
	"{\"packages\":[$core,{\"name\":\"serde\",\"source\":\"registry+https://github.com/rust-lang/crates.io-index\",\"manifest_path\":\"/registry/serde/Cargo.toml\"}]}" "$real_cargo" >"$scratch/bin/cargo"
(cd "$scratch" && PATH="$scratch/bin:$PATH" scripts/deps-check.sh) >"$scratch/out" 2>&1 || {
	echo 'error: refused a clean graph' >&2
	cat "$scratch/out" >&2
	exit 1
}
for impostor in \
	'{"name":"ipcprims-transport","source":"registry+https://github.com/rust-lang/crates.io-index","manifest_path":"/registry/ipcprims-transport/Cargo.toml"}' \
	"{\"name\":\"ipcprims-transport\",\"source\":null,\"manifest_path\":\"$scratch/vendor/ipcprims-transport/Cargo.toml\"}" \
	'{"name":"ipcprims-transport","source":null}'; do
	# shellcheck disable=SC2016 # expands in the stub
	printf '#!/bin/bash\nif [[ "$1" == metadata ]]; then echo %q; exit 0; fi\nexec %q "$@"\n' \
		"{\"packages\":[$impostor]}" "$real_cargo" >"$scratch/bin/cargo"
	if (cd "$scratch" && PATH="$scratch/bin:$PATH" scripts/deps-check.sh) >"$scratch/out" 2>&1; then
		echo "error: accepted an impostor own package: $impostor" >&2
		exit 1
	fi
	grep -q 'ipcprims-transport (an own package from outside its directory)' "$scratch/out" || {
		echo 'error: impostor refusal not reported' >&2
		cat "$scratch/out" >&2
		exit 1
	}
done
rm "$scratch/bin/cargo"

# Locked optional forbidden package
lockfile="$scratch/Cargo.lock"
cp "$lockfile" "$scratch/lock.orig"
printf '\n[[package]]\nname = "fulmen-hidden"\nversion = "1.0.0"\nsource = "registry+https://github.com/rust-lang/crates.io-index"\n' >>"$lockfile"
if check; then
	echo 'error: accepted a locked fulmen crate' >&2
	exit 1
fi
grep -q 'is locked in ./Cargo.lock' "$scratch/out" || {
	echo 'error: lockfile refusal not reported' >&2
	cat "$scratch/out" >&2
	exit 1
}
cp "$scratch/lock.orig" "$lockfile"

# Real Cargo fixtures: inactive transitive fulmen dependency, feature-gated foreign path, symlinked own dir
vendor="$(mktemp -d)"
trap 'rm -rf "$scratch" "$vendor"' EXIT
cp "$scratch/Cargo.lock" "$scratch/Cargo.lock.orig"
crate() {
	mkdir -p "$vendor/$1/src"
	: >"$vendor/$1/src/lib.rs"
	printf '[package]\nname = "%s"\nversion = "0.1.0"\nedition = "2021"\n%s' "$2" "$3" >"$vendor/$1/Cargo.toml"
}
relock() {
	(cd "$scratch" && CARGO_NET_OFFLINE=true cargo metadata --format-version 1 --manifest-path Cargo.toml >/dev/null 2>&1) || {
		echo "error: could not relock Cargo.toml for a fixture" >&2
		exit 1
	}
}
restore() {
	cp "$scratch/frame.toml" "$manifest"
	cp "$scratch/Cargo.lock.orig" "$scratch/Cargo.lock"
}
crate hidden fulmen-hidden ''
crate bridge bridge $'\n[dependencies]\nghost = { package = "fulmen-hidden", path = "../hidden", optional = true }\n'
crate bridge2 bridge2 ''
printf '\n[dependencies.bridge]\npath = "%s"\n' "$vendor/bridge" >>"$manifest"
relock
if check; then
	echo 'error: accepted an inactive transitive fulmen dependency' >&2
	exit 1
fi
grep -q 'bridge declares fulmen-hidden' "$scratch/out" || {
	echo 'error: inactive declaration not reported' >&2
	cat "$scratch/out" >&2
	exit 1
}
grep -q 'bridge (a local path package that is not a repository package)' "$scratch/out" || {
	echo 'error: foreign path package not reported' >&2
	cat "$scratch/out" >&2
	exit 1
}
restore
printf '\n[dependencies.bridge2]\npath = "%s"\noptional = true\n' "$vendor/bridge2" >>"$manifest"
python3 -I -c 'import sys; p=sys.argv[1]; s=open(p).read(); open(p,"w").write(s.replace("[features]\n", "[features]\nextra = [\"dep:bridge2\"]\n", 1))' "$manifest"
relock
if check; then
	echo 'error: accepted a feature-gated foreign path package' >&2
	exit 1
fi
grep -q 'bridge2 (a local path package that is not a repository package)' "$scratch/out" || {
	echo 'error: feature-gated package not reported' >&2
	cat "$scratch/out" >&2
	exit 1
}
restore
mv "$scratch/crates/ipcprims-transport" "$vendor/transport-real"
ln -s "$vendor/transport-real" "$scratch/crates/ipcprims-transport"
if check; then
	echo 'error: accepted an own package through a symlinked directory' >&2
	exit 1
fi
grep -q 'ipcprims-transport (an own package from outside its directory)' "$scratch/out" || {
	echo 'error: symlinked own directory not reported' >&2
	cat "$scratch/out" >&2
	exit 1
}
rm "$scratch/crates/ipcprims-transport"
mv "$vendor/transport-real" "$scratch/crates/ipcprims-transport"
check || {
	cat "$scratch/out" >&2
	echo 'error: pristine tree refused after Cargo fixtures' >&2
	exit 1
}

# Go modules: require or replace refused in both root and nested go.mod
for gomod in go.mod bindings/go/ipcprims/go.mod; do
	cp "$scratch/$gomod" "$scratch/gomod.orig"
	printf 'require example.com/other v1.0.0\n' >>"$scratch/$gomod"
	if check; then
		echo "error: accepted a require in $gomod" >&2
		exit 1
	fi
	grep -q "${gomod} must have no require or replace directives" "$scratch/out" || {
		cat "$scratch/out" >&2
		exit 1
	}
	cp "$scratch/gomod.orig" "$scratch/$gomod"
	printf 'replace example.com/a => example.com/b v1.0.0\n' >>"$scratch/$gomod"
	if check; then
		echo "error: accepted a replace in $gomod" >&2
		exit 1
	fi
	grep -q "${gomod} must have no require or replace directives" "$scratch/out" || {
		cat "$scratch/out" >&2
		exit 1
	}
	cp "$scratch/gomod.orig" "$scratch/$gomod"
	rm "$scratch/$gomod"
	if check; then
		echo "error: accepted missing $gomod" >&2
		exit 1
	fi
	grep -q "${gomod} is missing or unreadable" "$scratch/out" || {
		cat "$scratch/out" >&2
		exit 1
	}
	cp "$scratch/gomod.orig" "$scratch/$gomod"
done

check || {
	cat "$scratch/out" >&2
	echo 'error: pristine tree refused after Go controls' >&2
	exit 1
}
echo '[ok] leaf-dependency guard: fulmen names, own-package provenance, locked/inactive/feature-gated declarations, foreign path packages, symlinked own directories, TypeScript runtime/dev/lockfile deps, and Go go.mod require/replace'
