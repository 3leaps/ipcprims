#!/usr/bin/env bash
# SPDX-License-Identifier: MIT OR Apache-2.0
# ipcprims is a leaf: it imports no other prim and no fulmen library
# (rsfulmen or any other package whose name contains "fulmen"). The Go
# modules have no external require/replace directives, and the TypeScript
# package has no runtime dependencies in the committed tree.
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
cd "${root}"
fail=0

# The policy, shared by the checks below. A name is forbidden when it
# contains "fulmen" anywhere (any case, any script; no exemption), or when it
# names a prim (a "prims" segment) other than this repository's own packages.
# An own package name is accepted only from its own directory in this
# repository: a path or workspace dependency, never a registry or git one.
policy='
import os, re
OWN = {
    "ipcprims-transport": "crates/ipcprims-transport",
    "ipcprims-frame": "crates/ipcprims-frame",
    "ipcprims-schema": "crates/ipcprims-schema",
    "ipcprims-peer": "crates/ipcprims-peer",
    "ipcprims-ffi": "crates/ipcprims-ffi",
    "ipcprims": "crates/ipcprims",
    "ipcprims-napi": "bindings/typescript",
}
def canon(path):
    return os.path.normcase(os.path.realpath(path))
ROOT = canon(os.getcwd())
def forbidden(name):
    n = name.casefold()
    if "fulmen" in n:
        return True
    if n in OWN:
        return False
    return re.search(r"prims(?:$|[-_])", n) is not None
def own_dir(name):
    d = OWN.get(name.casefold())
    return None if d is None else os.path.normcase(os.path.normpath(os.path.join(ROOT, *d.split("/"))))
'

# No dependency of any kind (normal, dev, build, target-specific, workspace)
# on another prim or on a fulmen crate, by package name, in any manifest of
# the workspace.
manifests=(Cargo.toml crates/*/Cargo.toml bindings/typescript/Cargo.toml)
if ! python3 -I -c "${policy}"'
import sys, tomllib
KEYS = ("dependencies", "dev-dependencies", "dev_dependencies", "build-dependencies", "build_dependencies")
bad = []
def tables(doc):
    for key in KEYS:
        yield key, doc.get(key, {})
    for target, spec in doc.get("target", {}).items():
        for key in KEYS:
            yield f"target.{target}.{key}", spec.get(key, {})
for path in sys.argv[1:]:
    doc = tomllib.load(open(path, "rb"))
    sources = list(tables(doc)) + [(f"workspace.{k}", v) for k, v in tables(doc.get("workspace", {}))]
    for table, deps in sources:
        for alias, spec in deps.items():
            name = spec.get("package", alias) if isinstance(spec, dict) else alias
            if forbidden(name):
                bad.append(f"{path}: [{table}] {alias}")
                continue
            home = own_dir(name)
            if home is None:
                continue
            ok = isinstance(spec, dict) and (
                spec.get("workspace") is True
                or ("path" in spec and "git" not in spec and "registry" not in spec
                    and canon(os.path.join(os.path.dirname(path), spec["path"])) == home)
            )
            if not ok:
                bad.append(f"{path}: [{table}] {alias} (an own package from outside its directory)")
for line in bad:
    print(line)
sys.exit(1 if bad else 0)
' ${manifests[@]+"${manifests[@]}"}; then
	echo "deps-check: an ipcprims crate depends on another prim or on a fulmen crate" >&2
	fail=1
fi

# Every locked package of the workspace, and the resolved graph with all
# features: each package, and each dependency every package declares, active
# or not. Local path packages other than this repository's own are refused.
for manifest in Cargo.toml; do
	lock="$(dirname "$manifest")/Cargo.lock"
	if ! python3 -I -c "${policy}"'
import sys, tomllib
bad = []
for p in tomllib.load(open(sys.argv[1], "rb")).get("package", []):
    name = p["name"]
    if forbidden(name) or (own_dir(name) is not None and "source" in p):
        bad.append(name)
print("\n".join(bad))
sys.exit(1 if bad else 0)
' "$lock"; then
		echo "deps-check: a prim or a fulmen crate is locked in ${lock}, or the lockfile could not be read" >&2
		fail=1
	fi
	if ! metadata="$(cargo metadata --locked --all-features --format-version 1 --manifest-path "$manifest" 2>/dev/null)"; then
		echo "deps-check: cargo metadata failed for ${manifest}; its dependency graph was not checked" >&2
		fail=1
	elif ! printf '%s' "$metadata" | python3 -I -c "${policy}"'
import json, sys
bad = []
for p in json.load(sys.stdin)["packages"]:
    name = p["name"]
    if forbidden(name):
        bad.append(name)
    elif own_dir(name) is not None and (
        p.get("source") is not None
        or canon(os.path.dirname(p.get("manifest_path") or "/")) != own_dir(name)
    ):
        bad.append(f"{name} (an own package from outside its directory)")
    elif own_dir(name) is None and p.get("source") is None:
        bad.append(f"{name} (a local path package that is not a repository package)")
    for d in p.get("dependencies", []):
        dep = d.get("name", "")
        if forbidden(dep):
            bad.append(f"{name} declares {dep}")
        elif own_dir(dep) is not None and (
            d.get("source") is not None
            or canon(d.get("path") or "/") != own_dir(dep)
        ):
            bad.append(f"{name} declares {dep} (an own package from outside its directory)")
print("\n".join(sorted(bad)))
sys.exit(1 if bad else 0)'; then
		echo "deps-check: a prim or a fulmen crate appears in the resolved dependency graph of ${manifest}, or the graph could not be read" >&2
		fail=1
	fi
done

# TypeScript: no runtime dependency of any kind in the committed tree (root
# package or any native platform package), and no prim or fulmen package among
# devDependencies or package-lock.json.
if ! python3 -I -c "${policy}"'
import glob, json, sys
bad = []
ts_manifests = ["bindings/typescript/package.json"]
platform_manifests = sorted(glob.glob("bindings/typescript/npm/*/package.json"))
if not platform_manifests:
    bad.append("bindings/typescript/npm/*/package.json: no platform manifests found")
ts_manifests.extend(platform_manifests)
for mpath in ts_manifests:
    pkg = json.load(open(mpath))
    for key in ("dependencies", "optionalDependencies", "peerDependencies", "bundleDependencies", "bundledDependencies"):
        if pkg.get(key):
            bad.append(f"{mpath}: {key} must be empty")
    for name in pkg.get("devDependencies", {}):
        if forbidden(name):
            bad.append(f"{mpath}: devDependencies {name}")
lock = json.load(open("bindings/typescript/package-lock.json"))
for where, entry in lock.get("packages", {}).items():
    if not where:
        continue
    name = entry.get("name") or where.rsplit("node_modules/", 1)[-1]
    if forbidden(name):
        bad.append(f"bindings/typescript/package-lock.json: {where}")
for line in bad:
    print(line)
sys.exit(1 if bad else 0)
'; then
	echo "deps-check: the TypeScript package has a runtime dependency, or names a prim or a fulmen package" >&2
	fail=1
fi

# Go modules: neither the root placeholder go.mod nor the legacy nested cgo
# module (bindings/go/ipcprims/go.mod) may have require or replace directives.
for gomod in go.mod bindings/go/ipcprims/go.mod; do
	if [ ! -f "$gomod" ] || [ ! -r "$gomod" ]; then
		echo "deps-check: ${gomod} is missing or unreadable" >&2
		fail=1
		continue
	fi
	rc=0
	grep -nE '^[[:space:]]*(require|replace)\b' "$gomod" || rc=$?
	if [ "$rc" -eq 0 ]; then
		echo "deps-check: ${gomod} must have no require or replace directives" >&2
		fail=1
	elif [ "$rc" -ne 1 ]; then
		echo "deps-check: failed to inspect ${gomod} (grep exited ${rc})" >&2
		fail=1
	fi
done

exit "${fail}"
