#!/usr/bin/env bash
# SPDX-License-Identifier: MIT OR Apache-2.0
# Build the bare-name npm redirector tarball (`ipcprims-<version>.tgz`) that
# re-exports `@3leaps/ipcprims` at the exact same version so `npm install ipcprims`
# resolves to the scoped package and reserves the unscoped name against squatting.
#
# Usage: pack-npm-redirector.sh [out-dir] [version]
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd -P)"
out_dir="${1:-$root/dist/npm-redirector}"
version="${2:-$(tr -d ' \t\r\n' <"$root/VERSION")}"

die() {
	echo "error: $*" >&2
	exit 1
}

[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "version ($version) must be X.Y.Z"
command -v npm >/dev/null 2>&1 || die "npm is required to pack the redirector package"

work="$(mktemp -d "${TMPDIR:-/tmp}/ipcprims-npm-redirector.XXXXXX")"
trap 'rm -rf "$work"' EXIT
chmod 700 "$work"

cat >"$work/package.json" <<EOF
{
  "name": "ipcprims",
  "version": "${version}",
  "description": "Cross-platform inter-process communication primitives — forwards to @3leaps/ipcprims",
  "license": "MIT OR Apache-2.0",
  "repository": {
    "type": "git",
    "url": "git+https://github.com/3leaps/ipcprims.git"
  },
  "homepage": "https://github.com/3leaps/ipcprims",
  "bugs": {
    "url": "https://github.com/3leaps/ipcprims/issues"
  },
  "type": "module",
  "main": "./index.cjs",
  "module": "./index.js",
  "types": "./index.d.ts",
  "exports": {
    ".": {
      "types": "./index.d.ts",
      "import": "./index.js",
      "require": "./index.cjs"
    }
  },
  "files": [
    "index.js",
    "index.cjs",
    "index.d.ts",
    "README.md",
    "LICENSE-MIT",
    "LICENSE-APACHE"
  ],
  "dependencies": {
    "@3leaps/ipcprims": "${version}"
  },
  "engines": {
    "node": ">=18"
  }
}
EOF

cat >"$work/index.js" <<'EOF'
export * from "@3leaps/ipcprims";
EOF

cat >"$work/index.cjs" <<'EOF'
"use strict";
module.exports = require("@3leaps/ipcprims");
EOF

cat >"$work/index.d.ts" <<'EOF'
export * from "@3leaps/ipcprims";
EOF

cat >"$work/README.md" <<'EOF'
# ipcprims

This package forwards to [`@3leaps/ipcprims`](https://www.npmjs.com/package/@3leaps/ipcprims), the official scoped package for 3 Leaps `ipcprims` (cross-platform inter-process communication primitives).

For new projects, depend on `@3leaps/ipcprims` directly:
EOF
printf '\n```bash\n%s %s @3leaps/ipcprims\n```\n' npm install >>"$work/README.md"

cp "$root/LICENSE-MIT" "$work/LICENSE-MIT"
cp "$root/LICENSE-APACHE" "$work/LICENSE-APACHE"
[[ ! -f "$root/NOTICE" ]] || cp "$root/NOTICE" "$work/NOTICE"

mkdir -p "$out_dir"
out_abs="$(cd "$out_dir" && pwd -P)"
(
	cd "$work"
	npm pack --ignore-scripts --pack-destination "$out_abs" >/dev/null
)

tgz="$out_abs/ipcprims-${version}.tgz"
[[ -s "$tgz" ]] || die "expected $tgz was not produced"
echo "[ok] packed bare-name redirector $tgz (-> @3leaps/ipcprims@${version})"
