#!/usr/bin/env python3
# SPDX-License-Identifier: MIT OR Apache-2.0
"""Synchronize and verify GitHub Actions runner labels, Rust toolchains, and workflow pins.

Compatible with Python 3.9+ (uses stdlib `tomllib` on 3.11+ with a strict TOML
subset parser fallback on 3.9/3.10 for stock macOS `/usr/bin/python3`).

`config/ci/pins.toml` is the single source of truth for:
  - `[runners.hosted]`: explicit GitHub-hosted runner images (`ubuntu-24.04`, etc.)
  - `[runners].estate_allowlist`: explicit estate-managed runner labels
  - `[rust]`: exact `X.Y.Z` Rust toolchain versions (`msrv`, `stable`)

`config/ci/reviewed-run-steps.toml` records:
  - `[files]`: raw UTF-8 SHA-256 digests of every workflow and composite action file
  - `[steps]`: raw unstripped SHA-256 digests of every `run:` step (shell + verbatim text)

Modes:
  sync             propagate `config/ci/pins.toml` to all `# pin:(runner|rust)=<key>`
                   lines across `.github/workflows/*.yml`, then validate structure
  bless-run-steps  validate structure and static shell grammar, then write
                   `config/ci/reviewed-run-steps.toml` (author-invoked; never run in CI)
  check            parse every workflow and local composite action with a fail-closed
                   block-YAML parser, validate structure, matrix/expression schemas,
                   tool-version pins, env allowlists, preceding governed Rust setup,
                   static shell/PowerShell grammar, and exact raw file + step digests
"""

from __future__ import annotations

import os
import sys

_untrusted = {
    os.path.realpath(p)
    for p in (os.path.dirname(os.path.abspath(__file__)), os.getcwd())
}
sys.path[:] = [
    p for p in sys.path if p not in ("", ".") and os.path.realpath(p) not in _untrusted
]

from dataclasses import dataclass  # noqa: E402
import hashlib  # noqa: E402
import json  # noqa: E402
import posixpath  # noqa: E402
import re  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

try:  # Python 3.11+
    import tomllib as _tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # Python 3.9 / 3.10 fallback
    _tomllib = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
PINS_PATH = ROOT / "config" / "ci" / "pins.toml"
REVIEWED_RUN_STEPS_PATH = ROOT / "config" / "ci" / "reviewed-run-steps.toml"
CARGO_TOML_PATH = ROOT / "Cargo.toml"
WORKFLOWS_DIR = ROOT / ".github" / "workflows"
ACTIONS_DIR = ROOT / ".github" / "actions"
SETUP_RUST_REL = ".github/actions/setup-rust"
ALLOWED_LOCAL_ACTIONS = frozenset({SETUP_RUST_REL})

REVIEWED_RUST_CONTAINER_IMAGES = frozenset(
    {
        "ghcr.io/fulmenhq/goneat-tools-runner-glibc:v0.5.17@sha256:4158bc8fd7af37c6cba5a8d88529e05528a83db89a2f51217a2f1576a45e87d6",
    }
)
ALLOWED_CONTAINER_IMAGES = frozenset(
    {
        "ghcr.io/fulmenhq/goneat-tools-runner-glibc:v0.5.17@sha256:4158bc8fd7af37c6cba5a8d88529e05528a83db89a2f51217a2f1576a45e87d6",
        "ghcr.io/fulmenhq/sbom-tools:v0.5.16@sha256:b873d97b18f9b6b06faff990009e5198379fdab16c1fbc8c1fe4b0c0e351ac1b",
        "node:22.23.4-alpine@sha256:fe4f6d74e20370acb04ad889077d14d0f64a9c8ea6a42bc60cddf1e844699914",
    }
)
ALLOWED_EXTERNAL_REUSABLE_WORKFLOWS: frozenset[str] = frozenset()
ALLOWED_WORKFLOW_TOP_KEYS = frozenset(
    {"defaults", "env", "jobs", "name", "on", "permissions"}
)
ALLOWED_NORMAL_JOB_KEYS = frozenset(
    {
        "container",
        "defaults",
        "env",
        "environment",
        "if",
        "name",
        "needs",
        "outputs",
        "permissions",
        "runs-on",
        "services",
        "steps",
        "strategy",
    }
)

SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
V_SEMVER_RE = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
MATRIX_VALUE_RE = re.compile(r"^[A-Za-z0-9_.-]*$")
SAFE_RUN_GHA_EXPR_RE = re.compile(
    r"^(?:matrix\.[A-Za-z0-9_-]+|needs\.[A-Za-z0-9_-]+\.result)$"
)
PROTECTED_SHELL_ENV_NAME_RE = re.compile(
    r"^(?:RUST.*|CARGO.*|CC|CXX|CPP|AR|AS|LD|NM|RANLIB|STRIP|OBJCOPY"
    r"|LD_.*|DYLD_.*|PATH|HOME|USERPROFILE|ZIG.*|GO.*|CGO_.*"
    r"|PKG_CONFIG.*|MSYSTEM.*|MINGW.*|VCINSTALLDIR|VCTOOLS.*"
    r"|NPM_CONFIG_PREFIX|NODE_OPTIONS|PYTHONPATH|PYTHONHOME|PYTHONSTARTUP)$",
    re.IGNORECASE,
)
ALLOWED_GITHUB_ENV_WRITE_KEYS = frozenset({"version", "tag", "head_sha"})
ENV_VAR_REF_RE = re.compile(
    r"^(?:\$([A-Za-z_][A-Za-z0-9_]*)|\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$env:([A-Za-z_][A-Za-z0-9_]*))$"
)
SYNC_LINE_RE = re.compile(
    r"^(?P<prefix>.*?(?:[:=]\s*|-\s+))"
    r"(?P<token>(?P<quote>['\"]?)(?P<val>[A-Za-z0-9._-]+)(?P=quote))"
    r"(?P<ws>\s+)#\s*pin:(?P<kind>runner|rust)=(?P<key>[A-Za-z0-9_-]+)\s*$"
)
PIN_COMMENT_RE = re.compile(r"^pin:(runner|rust)=([A-Za-z0-9_-]+)$")
MARKER_ANY_RE = re.compile(r"#\s*pin:")
KEY_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
EXT_ACTION_RE = re.compile(r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+)@([0-9a-f]{40})$")
EXT_REUSABLE_WF_RE = re.compile(
    r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/\.github/workflows/[A-Za-z0-9_.-]+\.(?:yml|yaml))@([0-9a-f]{40})$"
)
LOCAL_WF_FILENAME_RE = re.compile(r"^[A-Za-z0-9_.-]+\.(?:yml|yaml)$")
ALLOWED_REUSABLE_JOB_KEYS = frozenset({"name", "needs", "permissions", "uses"})
DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
CONTAINER_OPTIONS_RE = re.compile(r"^--user\s+(?:root|[0-9]+(?::[0-9]+)?)$")
MATRIX_EXPR_RE = re.compile(r"^\$\{\{\s*matrix\.([A-Za-z0-9_-]+)\s*\}\}$")
GHA_EXPR_RE = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
LITERAL_BLOCK_RE = re.compile(r"^\|[+-]?$")
FOLDED_BLOCK_RE = re.compile(r"^>.*$")
ALLOWED_CARGO_INSTALL_CRATES = frozenset({"cargo-audit", "cbindgen"})
ALLOWED_GO_INSTALL_MODULES = frozenset(
    {
        "github.com/rhysd/actionlint/cmd/actionlint",
        "golang.org/x/vuln/cmd/govulncheck",
        "mvdan.cc/sh/v3/cmd/shfmt",
    }
)
ALLOWED_GLOBAL_NPM_PACKAGES = frozenset({"npm"})

FLOATING_RUST_RE = re.compile(
    r"(?:dtolnay/rust-toolchain|https?://sh\.rustup\.rs\b|"
    r"--default-toolchain(?:\s+|=)['\"]?(?:stable|beta|nightly)(?:-[A-Za-z0-9._-]+)?\b|"
    r"\brustup\s+(?:toolchain\s+install|default|install|run|update)\s+['\"]?(?:stable|beta|nightly)(?:-[A-Za-z0-9._-]+)?\b)",
    re.IGNORECASE,
)
RUST_PLUS_SELECTOR_RE = re.compile(
    r"(?:^|[\s;|&(/])(?:cargo|rustc|rustdoc|rustfmt|clippy-driver)(?:\.exe)?\s+\+[A-Za-z0-9._${}-]+",
    re.IGNORECASE,
)
RUST_TOKEN_DEOBF_RE = re.compile(r"""['"\\]""")
RUST_BINARIES = frozenset({"cargo", "rustc", "rustdoc", "rustfmt", "clippy-driver"})
RUST_DEPENDENT_COMMANDS = frozenset(
    {
        "cargo",
        "rustc",
        "rustdoc",
        "rustfmt",
        "clippy-driver",
        "cbindgen",
        "cargo-deny",
        "cargo-audit",
        "cargo-set-version",
    }
)
RUST_ALLOWED_FIRST_ARG_RE = re.compile(r"^(?:--?[A-Za-z0-9-]+|[a-z][a-z0-9-]*)$")
SHELL_BINARIES = frozenset({"bash", "sh", "dash", "zsh", "ksh"})
PYTHON_BINARIES = frozenset({"python", "python3"})
FORBIDDEN_INTERPRETERS_AND_WRAPPERS = frozenset(
    {
        "eval",
        "exec",
        "command",
        "builtin",
        "env",
        "timeout",
        "nice",
        "stdbuf",
        "setsid",
        "chrt",
        "ionice",
        "nohup",
        "xargs",
        "perl",
        "ruby",
        "pwsh",
        "powershell",
        "cmd",
        "wsl",
    }
)
COMMITTED_SCRIPT_ARG_RE = re.compile(r"^(?:\./)?scripts/[A-Za-z0-9_./-]+\.sh$")
COMMITTED_PY_SCRIPT_ARG_RE = re.compile(r"^(?:\./)?scripts/[A-Za-z0-9_./-]+\.py$")
SHELL_ASSIGN_PREFIX_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*\+?=")
SHELL_REDIR_TOKEN_RE = re.compile(r"^(?:[0-9]*(?:>>|>\|?|<<-?|<<<|<>|[<>]&)|&>>?)\S*$")
SHELL_REDIR_OP_ONLY = frozenset(
    {
        ">",
        ">>",
        "<",
        ">|",
        "<>",
        "&>",
        "&>>",
        "<<<",
        "<<",
        "<<-",
        "1>",
        "1>>",
        "2>",
        "2>>",
    }
)
GO_MOD_PATH_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+$")
NPM_PKG_NAME_RE = re.compile(r"^(?:@[a-z0-9_.-]+/[a-z0-9_.-]+|[a-z0-9_.-]+)$")
TAR_ARCHIVE_NAME_RE = re.compile(r"^ipcprims-(?:ffi-)?[A-Za-z0-9_.${}-]+\.tar\.gz$")
SAFE_PATH_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*$")
CMD_SUB_MARKER_RE = re.compile(r"__CMD_SUB_[0-9]+__")
ALL_SHELL_DOLLAR_RE = re.compile(
    r"\$(?:\{[^}]*\}|[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!-]|\S?)"
)
ALLOWED_STEP_WORKDIRS = frozenset({"bindings/typescript"})
ALLOWED_CD_RAW_TARGETS = frozenset(
    {"bindings/typescript", "bindings/go/ipcprims", '"$dir"'}
)
ALLOWED_CD_FULL_LINES = frozenset(
    {
        "cd bindings/go/ipcprims",
        "cd bindings/go/ipcprims && go build ./...",
        "cd bindings/go/ipcprims && go test ./...",
        "cd bindings/typescript && npm install",
        "cd bindings/typescript && npm run build:native",
        "cd bindings/typescript && npm test",
        "cd bindings/typescript && npm run typecheck",
        '(cd "$dir" && npm publish --access public --dry-run)',
        "(cd bindings/typescript && npm publish --access public --dry-run)",
        'if out=$(cd "$dir" && npm publish --access public 2>&1); then',
    }
)
ALLOWED_TS_CD_FULL_LINES = frozenset(
    {
        "cd bindings/typescript && npm install",
        "cd bindings/typescript && npm run build:native",
        "cd bindings/typescript && npm test",
        "cd bindings/typescript && npm run typecheck",
        "(cd bindings/typescript && npm publish --access public --dry-run)",
    }
)
ALLOWED_DYNAMIC_PUBLISH_CD_FULL_LINES = frozenset(
    {
        '(cd "$dir" && npm publish --access public --dry-run)',
        'if out=$(cd "$dir" && npm publish --access public 2>&1); then',
    }
)
ALLOWED_EXACT_OUTPUT_REDIR_CLAUSES = frozenset(
    {
        ("echo", '"version=$FILE_VERSION"', ">>", '"$GITHUB_OUTPUT"'),
        ("echo", '"run_id=${RUN_ID}"', ">>", '"$GITHUB_OUTPUT"'),
        ("}", ">>", '"$GITHUB_ENV"'),
        (
            "printf",
            "'%s\\n'",
            "'registry=https://registry.npmjs.org/'",
            "'always-auth=false'",
            ">",
            '"$NPM_CONFIG_USERCONFIG"',
        ),
        (
            "syft",
            "dir:.",
            "-o",
            "cyclonedx-json",
            ">",
            '"sbom-${RELEASE_VERSION}.cdx.json"',
        ),
        ("echo", '"$VERSION"', ">", "bundle/VERSION"),
        ("cat", ">", "bundle/MANIFEST.json"),
    }
)
ALLOWED_CI_MAKE_TARGETS = frozenset(
    {"fmt-check", "msrv", "ffi-header", "go-bindings-sync"}
)
ALLOWED_TS_PACKAGE_SCRIPTS: dict[str, str] = {
    "build:native": "napi build --cargo-cwd . --release --platform --js false --strip",
    "postbuild:native": "node scripts/augment-types.mjs",
    "test": "npm run build:native && tsc -p tsconfig.test.json && node --test .tmp-test/ipcprims.test.js && node scripts/check-export-drift.mjs && node scripts/check-pack.mjs",
    "typecheck": "tsc --noEmit && tsc -p tsconfig.consumer.json",
}
ALLOWED_CP_MV_DYNAMIC_SOURCES = frozenset(
    {
        '"$HEADER_PATH"',
        '"$dir"/*',
        '"$dir/ipcprims_ffi.dll"',
        '"$dir/ipcprims_ffi.dll.lib"',
        '"$dir/ipcprims_ffi.lib"',
        '"$dir/libipcprims_ffi.a"',
        '"$f"',
        '"$gnu_dir/ipcprims_ffi.dll"',
        '"$gnu_dir/libipcprims_ffi.dll.a"',
        '"$msvc_dir/ipcprims_ffi.dll.lib"',
        '"$msvc_dir/ipcprims_ffi.lib"',
        '"$src"',
        '"target/${TARGET_DIR}/release/ipcprims"',
        '"target/${TARGET_DIR}/release/libipcprims_ffi.a"',
        '"target/${TARGET_DIR}/release/libipcprims_ffi.so"',
        '"target/${TARGET_DIR_SHARED}/release/libipcprims_ffi.so"',
    }
)
ALLOWED_SHELL_FUNCTION_CALL_ARGS: dict[str, frozenset[tuple[str, ...]]] = {
    "copy_shared_darwin": frozenset({("darwin-amd64",), ("darwin-arm64",)}),
    "copy_shared_linux": frozenset({("linux-amd64",), ("linux-arm64",)}),
    "copy_shared_windows_amd64": frozenset({()}),
    "copy_shared_windows_arm64": frozenset({()}),
    "copy_static": frozenset(
        {
            ("darwin-amd64",),
            ("darwin-arm64",),
            ("linux-amd64",),
            ("linux-amd64-musl",),
            ("linux-arm64",),
            ("linux-arm64-musl",),
            ("windows-amd64",),
        }
    ),
    "copy_static_windows_msvc": frozenset({("windows-arm64",)}),
    "require_file": frozenset(
        {
            ('"$dir/ipcprims_ffi.dll"',),
            ('"$gnu_dir/ipcprims_ffi.dll"',),
            ('"$gnu_dir/libipcprims_ffi.dll.a"',),
            ('"$src"',),
            ('"ffi-shared-libs/ffi-shared-darwin-amd64/libipcprims_ffi.dylib"',),
            ('"ffi-shared-libs/ffi-shared-darwin-arm64/libipcprims_ffi.dylib"',),
            ('"ffi-shared-libs/ffi-shared-linux-amd64/libipcprims_ffi.so"',),
            ('"ffi-shared-libs/ffi-shared-linux-arm64/libipcprims_ffi.so"',),
            ('"ffi-shared-libs/ffi-shared-windows-amd64-msvc/ipcprims_ffi.dll"',),
            ('"ffi-shared-libs/ffi-shared-windows-arm64/ipcprims_ffi.dll"',),
            ("ffi-libs/ipcprims.h",),
        }
    ),
    "resolve_target": frozenset(
        {("ipcprims",), ("libipcprims_ffi.a",), ("libipcprims_ffi.so",)}
    ),
}
ALLOWED_COMMAND_SUBSTITUTIONS = frozenset(
    {
        'basename "$dir"',
        'basename "$f"',
        "cat VERSION",
        'cd "$dir" && npm publish --access public 2>&1',
        "find ffi-libs -maxdepth 2 -name ipcprims.h | head -n 1",
        "find ffi-shared-libs -maxdepth 2 -type d -name 'ffi-shared-*-musl' -print",
        "gh release view \"$tag\" --json isDraft --jq '.isDraft'",
        "gh run list --workflow=typescript-napi-prebuilds.yml --status=success --limit=50 --json databaseId,headSha | jq -r --arg sha \"$head_sha\" '.[] | select(.headSha == $sha) | .databaseId' | head -n 1",
        "gh run view \"${RUN_ID}\" --json headSha --jq '.headSha'",
        "git rev-parse HEAD",
        "ls -A npm-packages 2>/dev/null",
        """node -p "JSON.parse(require('fs').readFileSync(process.argv[1])).version" bindings/typescript/package.json""",
        """node -p "JSON.parse(require('fs').readFileSync(process.argv[1])).version" "$PKG_JSON\"""",
        "npm --version",
        "npm publish --access public 2>&1",
        "resolve_target ipcprims",
        "resolve_target libipcprims_ffi.a",
        "resolve_target libipcprims_ffi.so",
        "rustc -vV | awk '/^host:/{print $2}'",
    }
)
ALLOWED_VAR_CMD_SUB_MAP: dict[str, frozenset[str]] = {
    "DRAFT": frozenset({"gh release view \"$tag\" --json isDraft --jq '.isDraft'"}),
    "FILE_VERSION": frozenset({"cat VERSION"}),
    "HEADER_PATH": frozenset(
        {"find ffi-libs -maxdepth 2 -name ipcprims.h | head -n 1"}
    ),
    "PKG_VERSION": frozenset(
        {
            """node -p "JSON.parse(require('fs').readFileSync(process.argv[1])).version" bindings/typescript/package.json""",
            """node -p "JSON.parse(require('fs').readFileSync(process.argv[1])).version" "$PKG_JSON\"""",
        }
    ),
    "RUN_ID": frozenset(
        {
            "gh run list --workflow=typescript-napi-prebuilds.yml --status=success --limit=50 --json databaseId,headSha | jq -r --arg sha \"$head_sha\" '.[] | select(.headSha == $sha) | .databaseId' | head -n 1"
        }
    ),
    "RUN_SHA": frozenset({"gh run view \"${RUN_ID}\" --json headSha --jq '.headSha'"}),
    "TARGET_DIR": frozenset(
        {
            "resolve_target ipcprims",
            "resolve_target libipcprims_ffi.a",
            "resolve_target libipcprims_ffi.so",
        }
    ),
    "TARGET_DIR_SHARED": frozenset({"resolve_target libipcprims_ffi.so"}),
    "VERSION_FILE": frozenset({"cat VERSION"}),
    "artifact": frozenset({'basename "$dir"'}),
    "base": frozenset({'basename "$dir"', 'basename "$f"'}),
    "out": frozenset(
        {
            'cd "$dir" && npm publish --access public 2>&1',
            "npm publish --access public 2>&1",
        }
    ),
    "pkg": frozenset({'basename "$dir"'}),
}
CMD_SUB_ASSIGNABLE_VARS = frozenset(ALLOWED_VAR_CMD_SUB_MAP.keys())
EXACT_SHELL_VAR_RHS_ALLOWLIST: dict[str, frozenset[str]] = {
    "DRAFT": frozenset({"__CMD_SUB__"}),
    "FILE_VERSION": frozenset({"__CMD_SUB__"}),
    "HEADER_PATH": frozenset({'"__CMD_SUB__"'}),
    "PKG_JSON": frozenset({'"npm-packages/${plat}/package.json"'}),
    "PKG_VERSION": frozenset({"__CMD_SUB__"}),
    "PLATFORMS": frozenset(),
    "RUN_ID": frozenset(
        {'"$PREBUILDS_RUN_ID"', '"${INPUT_PREBUILDS_RUN_ID}"', "__CMD_SUB__"}
    ),
    "RUN_SHA": frozenset({"__CMD_SUB__"}),
    "RUSTFLAGS": frozenset({'"-C target-feature=-crt-static"', '"-Dwarnings"'}),
    "TAG": frozenset({'"${GITHUB_REF_NAME}"', '"${INPUT_TAG}"'}),
    "TAG_VERSION": frozenset({"${GITHUB_REF_NAME#v}"}),
    "TARGET_DIR": frozenset({'"__CMD_SUB__"'}),
    "TARGET_DIR_SHARED": frozenset({'"__CMD_SUB__"'}),
    "VERSION": frozenset({'"$RELEASE_VERSION"', '"$version"'}),
    "VERSION_FILE": frozenset({"__CMD_SUB__"}),
    "VERSION_FROM_TAG": frozenset({'"${TAG#v}"'}),
    "artifact": frozenset({"__CMD_SUB__"}),
    "base": frozenset({'"__CMD_SUB__"', "__CMD_SUB__"}),
    "c": frozenset(),
    "candidates": frozenset(),
    "dir": frozenset({'"ffi-libs/ffi-shared-windows-arm64"'}),
    "f": frozenset(),
    "file": frozenset({'"$1"'}),
    "glibc": frozenset({'"GHA_EXPR_VAL"'}),
    "gnu_dir": frozenset({'"ffi-libs/ffi-shared-windows-amd64-gnu"'}),
    "msvc_dir": frozenset({'"ffi-libs/ffi-shared-windows-amd64-msvc"'}),
    "out": frozenset({"__CMD_SUB__"}),
    "path": frozenset(
        {
            '"$1"',
            '"bindings/go/ipcprims/lib/${platform}/libipcprims_ffi.a"',
        }
    ),
    "pkg": frozenset({"__CMD_SUB__"}),
    "plat": frozenset({'"${base#ipcprims.}"', '"${plat%.node}"'}),
    "platform": frozenset(
        {
            '"$1"',
            "${artifact#ffi-shared-}",
            "${artifact#ffi-}",
        }
    ),
    "rc": frozenset({"$?"}),
    "src": frozenset(
        {
            '"ffi-libs/ffi-${platform}/ipcprims_ffi.lib"',
            '"ffi-libs/ffi-${platform}/libipcprims_ffi.a"',
            '"ffi-libs/ffi-shared-${platform}/libipcprims_ffi.dylib"',
            '"ffi-libs/ffi-shared-${platform}/libipcprims_ffi.so"',
        }
    ),
    "target": frozenset({'"GHA_EXPR_VAL"'}),
}
STATIC_EXEC_NAME_RE = re.compile(r"^(?:[A-Za-z0-9_./:@-]+|\[{1,2}|:|\.)$")
FUNC_DEF_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*\(\)$")
SAFE_RUSTFLAGS_RE = re.compile(r"^-[A-Za-z0-9_.,= -]+$")

PWSH_FORBIDDEN_RE = re.compile(
    r"(?:(?:^|[;|({])\s*[.&]\s*\S"
    r"|\b(?:Invoke-Expression|iex|Invoke-Command|icm|Start-Process|saps|start"
    r"|pwsh(?:\.exe)?|powershell(?:\.exe)?|cmd(?:\.exe)?|wsl(?:\.exe)?|python3?(?:\.exe)?)\b)",
    re.IGNORECASE,
)

SHELL_PREFIX_KEYWORDS = frozenset({"if", "then", "elif", "else", "do"})
SHELL_CLOSING_TOKENS = frozenset({"fi", "done", "esac", "{", "}", ")", ";;"})

ALLOWED_SHELL_FUNCTIONS = frozenset(
    {
        "copy_shared_darwin",
        "copy_shared_linux",
        "copy_shared_windows_amd64",
        "copy_shared_windows_arm64",
        "copy_static",
        "copy_static_windows_msvc",
        "require_file",
        "resolve_target",
    }
)
ALLOWED_SHELL_ASSIGN_VARS = frozenset(
    {
        "DRAFT",
        "FILE_VERSION",
        "HEADER_PATH",
        "PKG_JSON",
        "PKG_VERSION",
        "PLATFORMS",
        "RUN_ID",
        "RUN_SHA",
        "RUSTFLAGS",
        "TAG",
        "TAG_VERSION",
        "TARGET_DIR",
        "TARGET_DIR_SHARED",
        "VERSION",
        "VERSION_FILE",
        "VERSION_FROM_TAG",
        "artifact",
        "base",
        "c",
        "candidates",
        "dir",
        "f",
        "file",
        "glibc",
        "gnu_dir",
        "msvc_dir",
        "out",
        "path",
        "pkg",
        "plat",
        "platform",
        "rc",
        "src",
        "target",
    }
)
ALLOWED_GENERAL_COMMANDS = frozenset(
    {
        ".",
        "[",
        "[[",
        "apk",
        "apt-get",
        "awk",
        "basename",
        "bash",
        "break",
        "cargo",
        "cat",
        "cbindgen",
        "cc",
        "cd",
        "continue",
        "cp",
        "echo",
        "exit",
        "find",
        "gh",
        "git",
        "go",
        "goneat",
        "grep",
        "head",
        "install_name_tool",
        "jq",
        "local",
        "ls",
        "make",
        "mkdir",
        "mv",
        "node",
        "npm",
        "npx",
        "printf",
        "python3",
        "return",
        "rm",
        "rustc",
        "set",
        "shopt",
        "sleep",
        "sudo",
        "syft",
        "tar",
        "test",
        "true",
        "unset",
    }
)
ALLOWED_CARGO_FIRST_ARGS = frozenset(
    {
        "--version",
        "-V",
        "audit",
        "build",
        "check",
        "clippy",
        "deny",
        "install",
        "package",
        "test",
        "zigbuild",
    }
)
ALLOWED_GO_SUBCOMMANDS = frozenset({"build", "install", "test"})
ALLOWED_NPM_OPTIONS = frozenset(
    {"-g", "--global", "--omit=optional", "--access", "--dry-run", "--version", "-v"}
)
SAFE_CARGO_PLAIN_ARG_RE = re.compile(r"^[A-Za-z0-9_.,:/=-]+$")
SAFE_MAKE_TARGET_RE = re.compile(r"^[a-z][a-z0-9-]*$")
SAFE_PWSH_ARG_RE = re.compile(r"^['\"]?[A-Za-z0-9_.*:/\\${}-]+['\"]?$")
ALLOWED_PARAM_EXPANSION_RE = re.compile(
    r"^\$\{[A-Za-z_][A-Za-z0-9_]*(?::-(?:<unset>)?|#v|#ffi-shared-|#ffi-|#ipcprims\.|%\.node|\[\*\]|\[@\])?\}$"
)
ALLOWED_CP_MV_DEST_PREFIXES = (
    "dist/",
    "bundle/",
    "prebuilds/",
    "bindings/go/ipcprims/",
    "release/",
    "npm/",
)
ALLOWED_SINGLE_LINE_ARRAYS = frozenset(
    {
        'local candidates=("${target}")',
        'candidates=("${target}")',
        'candidates+=("${target}.${glibc}")',
    }
)
ALLOWED_MULTILINE_ARRAY_ITEM_RE = re.compile(r'^"[a-z0-9-]+"$')
ALLOWED_OUTPUT_REDIR_RAW_TARGETS = frozenset(
    {
        '"$GITHUB_OUTPUT"',
        '"$GITHUB_ENV"',
        '"$NPM_CONFIG_USERCONFIG"',
        '"sbom-${RELEASE_VERSION}.cdx.json"',
        "bundle/VERSION",
        "bundle/MANIFEST.json",
    }
)
REVIEWED_DELEGATED_SCRIPTS: dict[str, bool] = {
    "scripts/check-ci-pins.py": False,
    "scripts/check-npm-publish-prereqs.sh": False,
    "scripts/check-planning-hygiene.sh": False,
    "scripts/check-version.sh": False,
    "scripts/dogfood/cli-matrix.sh": True,
    "scripts/strip-ffi-bitcode.sh": True,
}
HASHED_DELEGATED_SCRIPTS: tuple[str, ...] = (
    "Makefile",
    "VERSION",
    "bindings/typescript/package.json",
    "bindings/typescript/scripts/augment-types.mjs",
    "bindings/typescript/scripts/check-export-drift.mjs",
    "bindings/typescript/scripts/check-pack.mjs",
    "scripts/check-npm-publish-prereqs.sh",
    "scripts/check-planning-hygiene.sh",
    "scripts/check-version.sh",
    "scripts/dogfood/cli-matrix.sh",
    "scripts/strip-ffi-bitcode.sh",
)
EXACT_ENV_VALUE_RULES: dict[str, frozenset[str]] = {
    "CARGO_TERM_COLOR": frozenset({"always"}),
    "DEFAULT_BRANCH": frozenset({"${{ github.event.repository.default_branch }}"}),
    "GH_TOKEN": frozenset({"${{ github.token }}", "${{ secrets.GITHUB_TOKEN }}"}),
    "GOFLAGS": frozenset({"-buildvcs=false"}),
    "INPUT_PREBUILDS_RUN_ID": frozenset({"${{ inputs.prebuilds_run_id }}"}),
    "INPUT_TAG": frozenset({"${{ inputs.tag }}"}),
    "INPUT_VERSION": frozenset({"${{ inputs.version }}"}),
    "PREBUILDS_RUN_ID": frozenset({"${{ steps.find-run.outputs.run_id }}"}),
    "RELEASE_VERSION": frozenset(
        {
            "${{ needs.validate.outputs.version }}",
            "${{ needs.validate-version.outputs.version }}",
        }
    ),
    "RUSTFLAGS": frozenset({"-Dwarnings", "-C target-feature=-crt-static"}),
}
ALLOWED_NPM_SUBCOMMANDS = frozenset(
    {
        "--version",
        "-v",
        "ci",
        "i",
        "install",
        "pack",
        "publish",
        "run",
        "run-script",
        "t",
        "test",
        "tst",
        "view",
    }
)
ALLOWED_PWSH_CMDLETS = frozenset(
    {
        "Compress-Archive",
        "Copy-Item",
        "Move-Item",
        "New-Item",
        "Remove-Item",
    }
)
PWSH_IF_TEST_PATH_RE = re.compile(r"^if\s*\(\s*Test-Path\s+[A-Za-z0-9_./-]+\s*\)$")
ALLOWED_RUSTFLAGS_VALUES = frozenset({"-Dwarnings", "-C target-feature=-crt-static"})
ALLOWED_GOFLAGS_VALUES = frozenset({"-buildvcs=false"})
MACOSX_TARGET_RE = re.compile(r"^[0-9]+\.[0-9]+$")

ALLOWED_SHELLS = frozenset({"bash", "sh", "pwsh", "msys2 {0}"})
# Reject `volumes`, `ports`, and `env` on containers so host toolcaches cannot overlay image toolchains.
ALLOWED_CONTAINER_KEYS = frozenset({"image", "options"})
ALLOWED_DOWNLOAD_ARTIFACT_PATHS = frozenset(
    {
        "downloaded-prebuilds",
        "ffi-libs",
        "ffi-shared-libs",
        "release-cli",
        "release-ffi",
        "release-header",
        "release-sbom",
    }
)
ALLOWED_UPLOAD_ARTIFACT_WITH_KEYS = frozenset({"name", "path"})
ALLOWED_UPLOAD_ARTIFACT_PATHS = frozenset(
    {
        "bindings/typescript/npm",
        "bindings/typescript/prebuilds/*.node",
        "dist/ffi/${{ matrix.artifact_suffix }}",
        "dist/ffi-shared/${{ matrix.artifact_suffix }}",
        "dist/ffi-shared/darwin-amd64",
        "dist/ffi-shared/darwin-arm64",
        "dist/ffi-shared/windows-amd64",
        "dist/ffi-shared/windows-amd64-gnu",
        "dist/ffi-shared/windows-amd64-msvc",
        "dist/ffi-shared/windows-arm64",
        "dist/ffi/darwin-amd64",
        "dist/ffi/darwin-arm64",
        "dist/ffi/windows-amd64",
        "dist/ffi/windows-arm64",
        "ipcprims-${{ needs.validate-version.outputs.version }}-${{ matrix.artifact_suffix }}.tar.gz",
        "ipcprims-${{ needs.validate-version.outputs.version }}-darwin-amd64.tar.gz",
        "ipcprims-${{ needs.validate-version.outputs.version }}-darwin-arm64.tar.gz",
        "ipcprims-${{ needs.validate-version.outputs.version }}-windows-amd64.zip",
        "ipcprims-${{ needs.validate-version.outputs.version }}-windows-arm64.zip",
        "ipcprims-ffi-${{ needs.validate-version.outputs.version }}-libs.tar.gz",
        "ipcprims.h",
        "sbom-${{ needs.validate-version.outputs.version }}.cdx.json",
    }
)
ALLOWED_OR_LINES = frozenset(
    {
        'find target -maxdepth 4 -path "*/release/${file}" -print || true',
        "ls -la bindings/go/ipcprims/lib-shared/*/ || true",
        "find ffi-shared-libs -type f -maxdepth 4 -print || true",
        "find ffi-shared-libs -maxdepth 2 -type d -name 'ffi-shared-*-musl' -print >&2 || true",
        "rm -f ipcprims.*.node || true",
        'npm view "@3leaps/ipcprims@${VERSION}" version || {',
        'if [ ! -d "npm-packages" ] || [ -z "$(ls -A npm-packages 2>/dev/null)" ]; then',
    }
)
ALLOWED_COMMAND_IF_LINES = frozenset(
    {
        'if gh run download "${RUN_ID}" --name ts-npm-dir --dir npm-packages; then',
        'if out=$(cd "$dir" && npm publish --access public 2>&1); then',
        "if out=$(npm publish --access public 2>&1); then",
        'elif grep -q "cannot publish over the previously published versions" <<< "$out"; then',
    }
)
REVIEWED_MANIFEST_HEREDOC_LINES: tuple[str, ...] = (
    "{",
    '  "name": "ipcprims-ffi",',
    '  "version": "$VERSION",',
    '  "platforms": [',
    '    "linux-amd64",',
    '    "linux-amd64-musl",',
    '    "linux-arm64",',
    '    "linux-arm64-musl",',
    '    "darwin-amd64",',
    '    "darwin-arm64",',
    '    "windows-amd64",',
    '    "windows-arm64"',
    "  ],",
    '  "notes": {',
    '    "windows-arm64": "Go bindings not supported (MinGW lacks arm64 support)"',
    "  }",
    "}",
)
ALLOWED_CHECKOUT_WITH_KEYS = frozenset({"fetch-depth", "persist-credentials", "ref"})
ALLOWED_MSYS2_WITH_KEYS = frozenset({"install", "msystem", "path-type", "update"})
ALLOWED_STEP_IF_EXPRESSIONS = frozenset(
    {
        "${{ matrix.glibc != '' }}",
        "${{ inputs.dry_run }}",
        "${{ !inputs.dry_run }}",
    }
)
SETUP_RUST_COMP_TOKEN_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9_]+)*$")
SETUP_RUST_TARGET_TOKEN_RE = re.compile(r"^[a-z0-9_]+(-[a-z0-9_.-]+)+$")
ALLOWED_SETUP_RUST_CALLER_KEYS = frozenset({"name", "id", "uses", "with"})
ALLOWED_SETUP_RUST_WITH_KEYS = frozenset({"toolchain", "targets", "components"})

SEMVER_PINNED_ENV_KEYS = frozenset({"CARGO_AUDIT_VERSION", "CBINDGEN_VERSION"})
ALLOWED_GENERAL_ENV_KEYS = frozenset(
    {
        "CARGO_AUDIT_VERSION",
        "CARGO_TERM_COLOR",
        "CBINDGEN_VERSION",
        "DEFAULT_BRANCH",
        "GH_TOKEN",
        "GOFLAGS",
        "INPUT_PREBUILDS_RUN_ID",
        "INPUT_TAG",
        "INPUT_VERSION",
        "MACOSX_DEPLOYMENT_TARGET",
        "PREBUILDS_RUN_ID",
        "RELEASE_VERSION",
        "RUSTFLAGS",
    }
)
ALLOWED_INLINE_BOOTSTRAP_ENV_KEYS = frozenset(
    {
        "RUST_TOOLCHAIN",
        "RUSTUP_VERSION",
        "RUSTUP_INIT_SHA256",
    }
)

ALLOWED_NODE_CLAUSES = frozenset(
    {
        """node -p "JSON.parse(require('fs').readFileSync(process.argv[1])).version" bindings/typescript/package.json""",
        """node -p "JSON.parse(require('fs').readFileSync(process.argv[1])).version" "$PKG_JSON\"""",
    }
)
ALLOWED_AWK_CLAUSES = frozenset(
    {
        "awk '/^host:/{print $2}'",
    }
)

REVIEWED_GITHUB_ENV_STEP_RAW_LINES: tuple[str, ...] = (
    "set -euo pipefail",
    'TAG="${INPUT_TAG}"',
    'if [ -z "$TAG" ]; then',
    '  TAG="${GITHUB_REF_NAME}"',
    "fi",
    "",
    'VERSION_FROM_TAG="${TAG#v}"',
    "VERSION_FILE=$(cat VERSION)",
    'if [ "$TAG" != "v${VERSION_FILE}" ] || [ "$VERSION_FILE" != "$VERSION_FROM_TAG" ]; then',
    '  echo "::error::VERSION file does not match tag"',
    '  echo "VERSION=$VERSION_FILE"',
    '  echo "tag=$TAG"',
    "  exit 1",
    "fi",
    "",
    """PKG_VERSION=$(node -p "JSON.parse(require('fs').readFileSync(process.argv[1])).version" \\""",
    "  bindings/typescript/package.json)",
    'if [ "$PKG_VERSION" != "$VERSION_FROM_TAG" ]; then',
    '  echo "::error::bindings/typescript/package.json version does not match tag"',
    '  echo "package.json=$PKG_VERSION"',
    '  echo "tag=$TAG"',
    "  exit 1",
    "fi",
    "",
    "{",
    '  echo "version=${VERSION_FROM_TAG}"',
    '  echo "tag=${TAG}"',
    '  echo "head_sha=$(git rev-parse HEAD)"',
    '} >> "$GITHUB_ENV"',
    'echo "Validated tag/version: ${TAG}"',
)

# Exact raw unstripped lines (preserving comments and blank lines verbatim).
REVIEWED_INLINE_RUSTUP_RAW_LINES: tuple[str, ...] = (
    "set -euo pipefail",
    "# Self-contained rustup setup so release recovery (inputs.tag) still",
    "# works when checking out historical tags created before setup-rust.",
    'cargo_bin="${CARGO_HOME:-$HOME/.cargo}/bin"',
    'export PATH="${cargo_bin}:$PATH"',
    'echo "${cargo_bin}" >> "$GITHUB_PATH"',
    'rustup toolchain install "$RUST_TOOLCHAIN" --profile minimal --no-self-update',
    'rustup default "$RUST_TOOLCHAIN"',
    'echo "RUSTUP_TOOLCHAIN=${RUST_TOOLCHAIN}" >> "$GITHUB_ENV"',
    'actual_rustc="$(rustc --version)"',
    'echo "$actual_rustc"',
    "cargo --version",
    'if [[ "$actual_rustc" != "rustc ${RUST_TOOLCHAIN} "* ]]; then',
    '  echo "error: expected rustc ${RUST_TOOLCHAIN}, got: ${actual_rustc}" >&2',
    "  exit 1",
    "fi",
)

REVIEWED_INLINE_MUSL_RUSTUP_INIT_RAW_LINES: tuple[str, ...] = (
    "set -euo pipefail",
    'tmp_dir="$(mktemp -d)"',
    "trap 'rm -rf \"$tmp_dir\"' EXIT",
    "curl --proto '=https' --tlsv1.2 -fsSL \\",
    '  "https://static.rust-lang.org/rustup/archive/${RUSTUP_VERSION}/x86_64-unknown-linux-musl/rustup-init" \\',
    '  -o "${tmp_dir}/rustup-init"',
    'printf \'%s  %s\\n\' "$RUSTUP_INIT_SHA256" "${tmp_dir}/rustup-init" | sha256sum -c -',
    'chmod +x "${tmp_dir}/rustup-init"',
    '"${tmp_dir}/rustup-init" -y --no-modify-path --profile minimal --default-toolchain "$RUST_TOOLCHAIN"',
    '. "$HOME/.cargo/env"',
    'actual_rustc="$(rustc --version)"',
    'echo "$actual_rustc"',
    "cargo -V",
    'if [[ "$actual_rustc" != "rustc ${RUST_TOOLCHAIN} "* ]]; then',
    '  echo "error: expected rustc ${RUST_TOOLCHAIN}, got: ${actual_rustc}" >&2',
    "  exit 1",
    "fi",
)

REVIEWED_MUSL_RUSTUP_VERSION = "1.28.2"
REVIEWED_MUSL_RUSTUP_SHA256 = (
    "e6599a1c7be58a2d8eaca66a80e0dc006d87bbcf780a58b7343d6e14c1605cb2"
)

REVIEWED_SETUP_RUST_ACTION_RAW_LINES: tuple[str, ...] = (
    "set -euo pipefail",
    "semver_re='^(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)\\.(0|[1-9][0-9]*)$'",
    "if [[ \"$INPUT_TOOLCHAIN\" == *$'\\n'* || \"$INPUT_TOOLCHAIN\" == *$'\\r'* ]] \\",
    '  || [[ ! "$INPUT_TOOLCHAIN" =~ $semver_re ]]; then',
    '  echo "error: invalid X.Y.Z toolchain: ${INPUT_TOOLCHAIN}" >&2',
    "  exit 1",
    "fi",
    'if [[ ! "$INPUT_COMPONENTS" =~ ^[A-Za-z0-9_.,[:space:]-]*$ ]]; then',
    '  echo "error: setup-rust components contain invalid characters: ${INPUT_COMPONENTS}" >&2',
    "  exit 1",
    "fi",
    'if [[ ! "$INPUT_TARGETS" =~ ^[A-Za-z0-9_.,[:space:]-]*$ ]]; then',
    '  echo "error: setup-rust targets contain invalid characters: ${INPUT_TARGETS}" >&2',
    "  exit 1",
    "fi",
    "",
    "filtered_comps=()",
    "norm_comps=\"${INPUT_COMPONENTS//[,$'\\r\\n\\t']/ }\"",
    'if [[ -n "${norm_comps// /}" ]]; then',
    '  read -r -a raw_comps <<< "$norm_comps"',
    '  for c in "${raw_comps[@]}"; do',
    '    [[ -z "$c" ]] && continue',
    '    if [[ ! "$c" =~ ^[a-z0-9]+(-[a-z0-9_]+)*$ ]]; then',
    '      echo "error: invalid rustup component token: ${c}" >&2',
    "      exit 1",
    "    fi",
    '    filtered_comps+=("$c")',
    "  done",
    "fi",
    "",
    "filtered_tgts=()",
    "norm_tgts=\"${INPUT_TARGETS//[,$'\\r\\n\\t']/ }\"",
    'if [[ -n "${norm_tgts// /}" ]]; then',
    '  read -r -a raw_tgts <<< "$norm_tgts"',
    '  for t in "${raw_tgts[@]}"; do',
    '    [[ -z "$t" ]] && continue',
    '    if [[ ! "$t" =~ ^[a-z0-9_]+(-[a-z0-9_.-]+)+$ ]]; then',
    '      echo "error: invalid Rust target triple token: ${t}" >&2',
    "      exit 1",
    "    fi",
    '    filtered_tgts+=("$t")',
    "  done",
    "fi",
    "",
    'cargo_bin="${CARGO_HOME:-$HOME/.cargo}/bin"',
    'export PATH="${cargo_bin}:$PATH"',
    'echo "${cargo_bin}" >> "$GITHUB_PATH"',
    "",
    'rustup toolchain install "$INPUT_TOOLCHAIN" --profile minimal --no-self-update',
    'rustup default "$INPUT_TOOLCHAIN"',
    'echo "RUSTUP_TOOLCHAIN=${INPUT_TOOLCHAIN}" >> "$GITHUB_ENV"',
    "",
    'if [[ "${#filtered_comps[@]}" -gt 0 ]]; then',
    '  rustup component add --toolchain "$INPUT_TOOLCHAIN" "${filtered_comps[@]}"',
    "fi",
    "",
    'if [[ "${#filtered_tgts[@]}" -gt 0 ]]; then',
    '  rustup target add --toolchain "$INPUT_TOOLCHAIN" "${filtered_tgts[@]}"',
    "fi",
    "",
    'actual_rustc="$(rustc --version)"',
    'echo "$actual_rustc"',
    "cargo --version",
    'if [[ "$actual_rustc" != "rustc ${INPUT_TOOLCHAIN} "* ]]; then',
    '  echo "error: expected rustc ${INPUT_TOOLCHAIN}, got: ${actual_rustc}" >&2',
    "  exit 1",
    "fi",
)

DISALLOWED_RUNNER_LABELS = {
    "ubuntu-latest",
    "macos-latest",
    "macos-13",
    "macos-14",
    "windows-latest",
}


class PinCheckError(Exception):
    pass


def _loads_toml_fallback(text: str) -> dict[str, Any]:
    """Strict TOML subset parser for Python 3.9/3.10 covering pins.toml, Cargo.toml, and reviewed-run-steps.toml."""
    if "\r" in text:
        for idx, ch in enumerate(text):
            if ch == "\r" and (idx + 1 >= len(text) or text[idx + 1] != "\n"):
                raise PinCheckError("bare carriage return in TOML input")

    bare_key_re = re.compile(r"^[A-Za-z0-9_-]+$")
    valid_esc = frozenset({"b", "t", "n", "f", "r", '"', "\\"})
    n = len(text)
    pos = 0

    def skip_ws_and_comments(allow_newlines: bool) -> None:
        nonlocal pos
        while pos < n:
            ch = text[pos]
            if ch in (" ", "\t") or (
                allow_newlines and (ch == "\n" or text.startswith("\r\n", pos))
            ):
                pos += 2 if text.startswith("\r\n", pos) else 1
            elif ch == "#":
                while pos < n and text[pos] not in ("\n", "\r"):
                    if (ord(text[pos]) < 0x20 and text[pos] != "\t") or ord(
                        text[pos]
                    ) == 0x7F:
                        raise PinCheckError("invalid control character in TOML comment")
                    pos += 1
            else:
                break

    def parse_string() -> str:
        nonlocal pos
        if pos >= n or text[pos] != '"':
            raise PinCheckError("expected double-quoted TOML string")
        pos += 1
        buf: list[str] = []
        while pos < n:
            ch = text[pos]
            if (
                ch == "\n"
                or ch == "\r"
                or (ord(ch) < 0x20 and ch != "\t")
                or ord(ch) == 0x7F
            ):
                raise PinCheckError("unterminated or control-bearing TOML string")
            if ch == '"':
                pos += 1
                return "".join(buf)
            if ch == "\\":
                pos += 1
                if pos >= n or text[pos] not in valid_esc:
                    raise PinCheckError("unsupported escape sequence in TOML string")
                esc_map = {
                    "b": "\b",
                    "t": "\t",
                    "n": "\n",
                    "f": "\f",
                    "r": "\r",
                    '"': '"',
                    "\\": "\\",
                }
                buf.append(esc_map[text[pos]])
                pos += 1
            else:
                buf.append(ch)
                pos += 1
        raise PinCheckError("unterminated TOML string")

    def parse_key_segment() -> str:
        nonlocal pos
        skip_ws_and_comments(False)
        if pos < n and text[pos] == '"':
            return parse_string()
        start = pos
        while (
            pos < n
            and text[pos]
            in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-"
        ):
            pos += 1
        seg = text[start:pos]
        if not seg or not bare_key_re.match(seg):
            raise PinCheckError(f"invalid TOML key segment at offset {start}")
        return seg

    def parse_dotted_key() -> list[str]:
        nonlocal pos
        parts = [parse_key_segment()]
        while True:
            skip_ws_and_comments(False)
            if pos < n and text[pos] == ".":
                pos += 1
                parts.append(parse_key_segment())
            else:
                break
        return parts

    def parse_value() -> Any:
        nonlocal pos
        skip_ws_and_comments(False)
        if pos >= n:
            raise PinCheckError("unexpected EOF expecting TOML value")
        ch = text[pos]
        if ch == '"':
            return parse_string()
        if text.startswith("true", pos) and (
            pos + 4 >= n or text[pos + 4] in (" ", "\t", "\r", "\n", ",", "]", "}", "#")
        ):
            pos += 4
            return True
        if text.startswith("false", pos) and (
            pos + 5 >= n or text[pos + 5] in (" ", "\t", "\r", "\n", ",", "]", "}", "#")
        ):
            pos += 5
            return False
        if ch == "[":
            pos += 1
            arr: list[Any] = []
            while True:
                skip_ws_and_comments(True)
                if pos >= n:
                    raise PinCheckError("unterminated TOML array")
                if text[pos] == "]":
                    pos += 1
                    return arr
                arr.append(parse_value())
                skip_ws_and_comments(True)
                if pos < n and text[pos] == ",":
                    pos += 1
                    continue
                if pos < n and text[pos] == "]":
                    pos += 1
                    return arr
                raise PinCheckError(
                    f"expected `,` or `]` in TOML array at offset {pos}"
                )
        if ch == "{":
            pos += 1
            inline_tbl: dict[str, Any] = {}
            defined_inline: set[tuple[str, ...]] = set()
            inline_tables: set[tuple[str, ...]] = set()
            skip_ws_and_comments(False)
            if pos < n and text[pos] == "}":
                pos += 1
                return inline_tbl
            while True:
                kparts = parse_dotted_key()
                skip_ws_and_comments(False)
                if pos >= n or text[pos] != "=":
                    raise PinCheckError("expected `=` inside TOML inline table")
                pos += 1
                val = parse_value()
                assign_dotted(
                    inline_tbl, (), kparts, val, defined_inline, inline_tables, True
                )
                skip_ws_and_comments(False)
                if pos < n and text[pos] == ",":
                    pos += 1
                    skip_ws_and_comments(False)
                    if pos < n and text[pos] == "}":
                        raise PinCheckError(
                            "trailing comma in TOML inline table is invalid"
                        )
                    continue
                if pos < n and text[pos] == "}":
                    pos += 1
                    return inline_tbl
                raise PinCheckError(
                    f"expected `,` or `}}` in TOML inline table at offset {pos}"
                )
        raise PinCheckError(f"unsupported or malformed TOML value at offset {pos}")

    def assign_dotted(
        base_tbl: dict[str, Any],
        prefix: tuple[str, ...],
        kparts: list[str],
        val: Any,
        explicit_tables: set[tuple[str, ...]],
        closed_inline: set[tuple[str, ...]],
        is_inline: bool,
    ) -> None:
        cur_t = base_tbl
        cur_path = prefix
        for seg in kparts[:-1]:
            cur_path = cur_path + (seg,)
            if cur_path in closed_inline or (
                not is_inline and cur_path in explicit_tables
            ):
                raise PinCheckError(
                    f"cannot extend closed TOML table {'.'.join(cur_path)}"
                )
            if seg not in cur_t:
                cur_t[seg] = {}
            elif not isinstance(cur_t[seg], dict):
                raise PinCheckError(f"TOML key conflict at {'.'.join(cur_path)}")
            cur_t = cur_t[seg]
        leaf = kparts[-1]
        leaf_path = cur_path + (leaf,)
        if leaf in cur_t:
            raise PinCheckError(f"duplicate TOML key {'.'.join(leaf_path)}")
        cur_t[leaf] = val
        if isinstance(val, dict):
            closed_inline.add(leaf_path)

    root: dict[str, Any] = {}
    cur = root
    cur_prefix: tuple[str, ...] = ()
    explicit_tables: set[tuple[str, ...]] = set()
    dotted_implicit_tables: set[tuple[str, ...]] = set()
    closed_inline_tables: set[tuple[str, ...]] = set()

    while True:
        skip_ws_and_comments(True)
        if pos >= n:
            break
        if text[pos] == "[":
            if text.startswith("[[", pos):
                raise PinCheckError(
                    "TOML array-of-tables `[[...]]` is not supported in fallback parser"
                )
            pos += 1
            sec_parts = parse_dotted_key()
            skip_ws_and_comments(False)
            if pos >= n or text[pos] != "]":
                raise PinCheckError("unclosed TOML `[table]` header")
            pos += 1
            sec_tuple = tuple(sec_parts)
            if (
                sec_tuple in explicit_tables
                or sec_tuple in dotted_implicit_tables
                or sec_tuple in closed_inline_tables
            ):
                raise PinCheckError(
                    f"duplicate or conflicting TOML table [{'.'.join(sec_parts)}]"
                )
            explicit_tables.add(sec_tuple)
            cur = root
            walk_p: tuple[str, ...] = ()
            for part in sec_parts:
                walk_p = walk_p + (part,)
                if walk_p in closed_inline_tables:
                    raise PinCheckError(
                        f"cannot reopen inline TOML table {'.'.join(walk_p)}"
                    )
                if part not in cur:
                    cur[part] = {}
                elif not isinstance(cur[part], dict):
                    raise PinCheckError(
                        f"TOML table conflicts with scalar key {'.'.join(walk_p)}"
                    )
                cur = cur[part]
            cur_prefix = sec_tuple
        else:
            kparts = parse_dotted_key()
            skip_ws_and_comments(False)
            if pos >= n or text[pos] != "=":
                raise PinCheckError(f"expected `=` after TOML key at offset {pos}")
            pos += 1
            val = parse_value()
            walk_d = cur_prefix
            for seg in kparts[:-1]:
                walk_d = walk_d + (seg,)
                dotted_implicit_tables.add(walk_d)
            assign_dotted(
                cur,
                cur_prefix,
                kparts,
                val,
                explicit_tables,
                closed_inline_tables,
                False,
            )
        skip_ws_and_comments(False)
        if pos < n:
            if text.startswith("\r\n", pos):
                pos += 2
            elif text[pos] == "\n":
                pos += 1
            else:
                raise PinCheckError(
                    f"unexpected trailing characters on TOML line at offset {pos}"
                )
    return root


def loads_toml(text: str) -> dict[str, Any]:
    if _tomllib is not None:
        return _tomllib.loads(text)
    return _loads_toml_fallback(text)


@dataclass(frozen=True)
class ScalarNode:
    value: str
    line: int
    comment: str = ""

    @property
    def pin_marker(self) -> tuple[str, str] | None:
        c = self.comment.strip()
        if not c:
            return None
        m = PIN_COMMENT_RE.match(c)
        if m:
            return m.group(1), m.group(2)
        return None


def _raw_script_lines(script: str) -> tuple[str, ...]:
    """Return verbatim script lines (preserving comments, indentation, and inner blank lines)."""
    return tuple(line.rstrip() for line in script.strip("\n").splitlines())


def _hash_run_step(effective_shell: str, script: str) -> str:
    """Hash complete unstripped `run` script text (including comments and whitespace) + effective shell."""
    payload = f"shell={effective_shell}\n{script}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _hash_raw_file(raw_bytes: bytes) -> str:
    return hashlib.sha256(raw_bytes).hexdigest()


def load_reviewed_manifest() -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    if not REVIEWED_RUN_STEPS_PATH.is_file():
        raise PinCheckError(
            f"missing {REVIEWED_RUN_STEPS_PATH.relative_to(ROOT)} (run `python3 -I -B scripts/check-ci-pins.py bless-run-steps`)"
        )
    data = loads_toml(REVIEWED_RUN_STEPS_PATH.read_bytes().decode("utf-8"))
    files = data.get("files", {})
    steps = data.get("steps", {})
    delegated = data.get("delegated_scripts", {})
    hex64 = re.compile(r"^[0-9a-f]{64}$")
    if (
        not isinstance(files, dict)
        or not files
        or not all(
            isinstance(k, str) and isinstance(v, str) and hex64.match(v)
            for k, v in files.items()
        )
    ):
        raise PinCheckError(
            "config/ci/reviewed-run-steps.toml: [files] must map workflow/action paths to 64-hex SHA-256 digests"
        )
    if (
        not isinstance(steps, dict)
        or not steps
        or not all(
            isinstance(k, str) and isinstance(v, str) and hex64.match(v)
            for k, v in steps.items()
        )
    ):
        raise PinCheckError(
            "config/ci/reviewed-run-steps.toml: [steps] must map step IDs to 64-hex SHA-256 digests"
        )
    if (
        not isinstance(delegated, dict)
        or set(delegated.keys()) != set(HASHED_DELEGATED_SCRIPTS)
        or not all(
            isinstance(k, str) and isinstance(v, str) and hex64.match(v)
            for k, v in delegated.items()
        )
    ):
        raise PinCheckError(
            f"config/ci/reviewed-run-steps.toml: [delegated_scripts] must map {list(HASHED_DELEGATED_SCRIPTS)} to 64-hex SHA-256 digests"
        )
    return dict(files), dict(steps), dict(delegated)


def _split_value_and_comment(raw: str, rel: Path, line_no: int) -> tuple[str, str]:
    in_single = False
    in_double = False
    for i, ch in enumerate(raw):
        if in_double:
            if ch == "\\":
                raise PinCheckError(
                    f"{rel}:{line_no}: backslash escape sequences inside double-quoted YAML scalars are not permitted"
                )
            if ch == '"':
                in_double = False
        elif in_single:
            if ch == "'":
                in_single = False
        else:
            if ch == '"':
                in_double = True
            elif ch == "'":
                in_single = True
            elif ch == "#" and (i == 0 or raw[i - 1] in (" ", "\t")):
                return raw[:i].strip(" \t"), raw[i + 1 :].strip(" \t")
    if in_single or in_double:
        raise PinCheckError(f"{rel}:{line_no}: unclosed quote in YAML scalar")
    return raw.strip(), ""


def _unquote_scalar(val: str, rel: Path, line_no: int) -> str:
    if not val:
        return ""
    scrubbed = GHA_EXPR_RE.sub("EXPR", val)
    if val[0] in ("&", "*", "!"):
        raise PinCheckError(
            f"{rel}:{line_no}: YAML anchors/aliases/tags are not permitted: {val}"
        )
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        inner = val[1:-1]
        if "\\" in inner or '"' in inner:
            raise PinCheckError(
                f"{rel}:{line_no}: complex double-quoted YAML scalar is not permitted: {val}"
            )
        return inner
    if len(val) >= 2 and val[0] == "'" and val[-1] == "'":
        inner = val[1:-1]
        if "'" in inner.replace("''", ""):
            raise PinCheckError(
                f"{rel}:{line_no}: malformed single-quoted YAML scalar: {val}"
            )
        return inner.replace("''", "'")
    if scrubbed.startswith("{") or scrubbed.startswith("["):
        raise PinCheckError(
            f"{rel}:{line_no}: YAML flow collections are not permitted: {val}"
        )
    return val


def _parse_inline_value(raw_val: str, comment: str, rel: Path, line_no: int) -> Any:
    if raw_val.startswith("{"):
        scrubbed = GHA_EXPR_RE.sub("EXPR", raw_val)
        if scrubbed.startswith("{"):
            raise PinCheckError(
                f"{rel}:{line_no}: YAML flow mappings are not permitted: {raw_val}"
            )
    if raw_val.startswith("["):
        if not raw_val.endswith("]"):
            raise PinCheckError(
                f"{rel}:{line_no}: multi-line flow sequences are not permitted"
            )
        inner = raw_val[1:-1].strip()
        if not inner:
            return []
        items: list[ScalarNode] = []
        for part in inner.split(","):
            p = part.strip()
            if not p or "[" in p or "]" in p or ":" in GHA_EXPR_RE.sub("EXPR", p):
                raise PinCheckError(
                    f"{rel}:{line_no}: complex flow sequence item is not permitted: {raw_val}"
                )
            items.append(ScalarNode(_unquote_scalar(p, rel, line_no), line_no, comment))
        return items
    return ScalarNode(_unquote_scalar(raw_val, rel, line_no), line_no, comment)


def _split_mapping_entry(content: str, rel: Path, line_no: int) -> tuple[str, str]:
    if content.startswith(('"', "'", "{", "[")):
        raise PinCheckError(
            f"{rel}:{line_no}: quoted or complex YAML mapping keys are not permitted"
        )
    colon = content.find(":")
    if colon == -1:
        raise PinCheckError(
            f"{rel}:{line_no}: expected YAML mapping entry `key: value`, got: {content}"
        )
    raw_key = content[:colon]
    after = content[colon + 1 :]
    if after and after[0] not in (" ", "\t"):
        raise PinCheckError(
            f"{rel}:{line_no}: invalid YAML mapping syntax near colon: {content}"
        )
    if raw_key != raw_key.strip() or not KEY_RE.match(raw_key):
        raise PinCheckError(
            f"{rel}:{line_no}: invalid or spaced YAML mapping key {raw_key!r} (must match [A-Za-z0-9_.-]+ without spaces)"
        )
    return raw_key, after.strip()


def parse_strict_yaml(text: str, rel: Path) -> dict[str, Any]:
    """Parse strict block-YAML used by repository GitHub workflows/actions, failing closed on exotic syntax."""
    raw_lines = text.splitlines()
    tokens: list[tuple[int, int, str]] = []
    idx = 0
    total = len(raw_lines)

    while idx < total:
        line = raw_lines[idx]
        line_no = idx + 1
        if "\t" in line:
            raise PinCheckError(
                f"{rel}:{line_no}: tab characters are not permitted in YAML"
            )
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue
        if stripped in ("---", "..."):
            raise PinCheckError(
                f"{rel}:{line_no}: multi-document YAML directives are not permitted"
            )
        indent = len(line) - len(line.lstrip(" "))
        content = line[indent:]

        probe = (
            content[2:].lstrip(" ")
            if (content == "-" or content.startswith("- "))
            else content
        )
        if ":" in probe and not probe.startswith(('"', "'", "{", "[")):
            cpos = probe.find(":")
            after = probe[cpos + 1 :]
            if not after or after[0] in (" ", "\t"):
                val_part, comment_part = _split_value_and_comment(
                    after.strip(), rel, line_no
                )
                if FOLDED_BLOCK_RE.match(val_part):
                    raise PinCheckError(
                        f"{rel}:{line_no}: folded YAML block scalars (`>`) are not permitted; use literal `|` instead"
                    )
                if val_part.startswith("|") and not LITERAL_BLOCK_RE.match(val_part):
                    raise PinCheckError(
                        f"{rel}:{line_no}: numeric YAML block scalar indentation indicators (`{val_part}`) are not permitted; use plain `|` or `|-`"
                    )
                if LITERAL_BLOCK_RE.match(val_part):
                    idx += 1
                    b_lines: list[str] = []
                    b_indent: int | None = None
                    while idx < total:
                        b_raw = raw_lines[idx]
                        if not b_raw.strip():
                            if b_indent is None and b_raw != "":
                                raise PinCheckError(
                                    f"{rel}:{idx + 1}: leading whitespace-only blank line before block scalar content is not permitted"
                                )
                            b_lines.append(
                                ""
                                if b_indent is None
                                else b_raw[min(len(b_raw), b_indent) :]
                            )
                            idx += 1
                            continue
                        cur_ind = len(b_raw) - len(b_raw.lstrip(" "))
                        if cur_ind <= indent:
                            break
                        if b_indent is None:
                            b_indent = cur_ind
                        elif cur_ind < b_indent:
                            raise PinCheckError(
                                f"{rel}:{idx + 1}: inconsistent indentation inside block scalar"
                            )
                        b_lines.append(b_raw[b_indent:])
                        idx += 1
                    key_prefix = content[: content.find(":") + 1]
                    tokens.append(
                        (
                            indent,
                            line_no,
                            f"__BLOCK__\x00{key_prefix}\x00{comment_part}\x00"
                            + "\n".join(b_lines),
                        )
                    )
                    continue

        tokens.append((indent, line_no, content))
        idx += 1

    if not tokens:
        raise PinCheckError(f"{rel}:1: empty YAML file")

    def parse_node(pos: int, min_indent: int) -> tuple[Any, int]:
        indent, line_no, content = tokens[pos]
        if indent < min_indent:
            raise PinCheckError(f"{rel}:{line_no}: unexpected YAML dedent")
        if (
            content == "-"
            or content.startswith("- ")
            or content.startswith("__BLOCK__\x00-")
        ):
            return parse_seq(pos, indent)
        return parse_map(pos, indent)

    def parse_seq(pos: int, seq_indent: int) -> tuple[list[Any], int]:
        items: list[Any] = []
        while pos < len(tokens):
            indent, line_no, content = tokens[pos]
            if indent < seq_indent:
                break
            if indent > seq_indent:
                raise PinCheckError(
                    f"{rel}:{line_no}: unexpected indentation inside YAML sequence"
                )
            if content.startswith("__BLOCK__\x00"):
                _, key_prefix, comment_part, body = content.split("\x00", 3)
                if not key_prefix.startswith("- "):
                    break
                inner_key = key_prefix[2:].lstrip(" ")
                item_indent = seq_indent + 2 + (len(key_prefix[2:]) - len(inner_key))
                k, _ = _split_mapping_entry(inner_key, rel, line_no)
                item_map: dict[str, Any] = {k: ScalarNode(body, line_no, comment_part)}
                pos += 1
                if pos < len(tokens) and tokens[pos][0] >= item_indent:
                    extra, pos = parse_map(pos, item_indent)
                    for ek, ev in extra.items():
                        if ek in item_map:
                            raise PinCheckError(
                                f"{rel}:{line_no}: duplicate YAML key {ek!r}"
                            )
                        item_map[ek] = ev
                items.append(item_map)
                continue

            if not (content == "-" or content.startswith("- ")):
                break
            rest = content[1:]
            if not rest.strip():
                pos += 1
                if pos >= len(tokens) or tokens[pos][0] <= seq_indent:
                    items.append(ScalarNode("", line_no))
                else:
                    child, pos = parse_node(pos, tokens[pos][0])
                    items.append(child)
                continue

            lead_spaces = len(rest) - len(rest.lstrip(" "))
            item_content = rest.lstrip(" ")
            item_indent = seq_indent + 1 + lead_spaces

            is_map_item = False
            if not item_content.startswith(('"', "'", "[", "{")):
                cpos = item_content.find(":")
                if cpos != -1:
                    after = item_content[cpos + 1 :]
                    if not after or after[0] in (" ", "\t"):
                        is_map_item = True

            if is_map_item:
                k, after_str = _split_mapping_entry(item_content, rel, line_no)
                val_str, comment_str = _split_value_and_comment(after_str, rel, line_no)
                pos += 1
                item_map = {}
                if val_str:
                    item_map[k] = _parse_inline_value(
                        val_str, comment_str, rel, line_no
                    )
                else:
                    if pos < len(tokens) and tokens[pos][0] > item_indent:
                        child, pos = parse_node(pos, tokens[pos][0])
                        item_map[k] = child
                    else:
                        item_map[k] = ScalarNode("", line_no, comment_str)
                if pos < len(tokens) and tokens[pos][0] == item_indent:
                    extra, pos = parse_map(pos, item_indent)
                    for ek, ev in extra.items():
                        if ek in item_map:
                            raise PinCheckError(
                                f"{rel}:{line_no}: duplicate YAML key {ek!r}"
                            )
                        item_map[ek] = ev
                elif pos < len(tokens) and tokens[pos][0] > item_indent:
                    raise PinCheckError(
                        f"{rel}:{tokens[pos][1]}: misaligned YAML mapping key under sequence item"
                    )
                items.append(item_map)
            else:
                val_str, comment_str = _split_value_and_comment(
                    item_content, rel, line_no
                )
                items.append(_parse_inline_value(val_str, comment_str, rel, line_no))
                pos += 1
        return items, pos

    def parse_map(pos: int, map_indent: int) -> tuple[dict[str, Any], int]:
        mapping: dict[str, Any] = {}
        while pos < len(tokens):
            indent, line_no, content = tokens[pos]
            if indent < map_indent:
                break
            if indent > map_indent:
                raise PinCheckError(
                    f"{rel}:{line_no}: unexpected indentation inside YAML mapping"
                )
            if content == "-" or content.startswith("- "):
                break
            if content.startswith("__BLOCK__\x00"):
                _, key_prefix, comment_part, body = content.split("\x00", 3)
                if key_prefix.startswith("- "):
                    break
                k, _ = _split_mapping_entry(key_prefix, rel, line_no)
                if k in mapping:
                    raise PinCheckError(f"{rel}:{line_no}: duplicate YAML key {k!r}")
                mapping[k] = ScalarNode(body, line_no, comment_part)
                pos += 1
                continue

            k, after_str = _split_mapping_entry(content, rel, line_no)
            if k in mapping:
                raise PinCheckError(f"{rel}:{line_no}: duplicate YAML key {k!r}")
            val_str, comment_str = _split_value_and_comment(after_str, rel, line_no)
            pos += 1
            if val_str:
                mapping[k] = _parse_inline_value(val_str, comment_str, rel, line_no)
            else:
                if pos < len(tokens) and tokens[pos][0] > map_indent:
                    child, pos = parse_node(pos, tokens[pos][0])
                    mapping[k] = child
                else:
                    mapping[k] = ScalarNode("", line_no, comment_str)
        return mapping, pos

    root, end_pos = parse_map(0, tokens[0][0])
    if end_pos != len(tokens):
        raise PinCheckError(
            f"{rel}:{tokens[end_pos][1]}: trailing unparsed YAML content"
        )
    return root


def load_pins() -> tuple[dict[str, str], set[str], dict[str, str]]:
    if not PINS_PATH.is_file():
        raise PinCheckError(f"missing {PINS_PATH.relative_to(ROOT)}")
    data = loads_toml(PINS_PATH.read_text(encoding="utf-8"))
    runners = data.get("runners", {})
    hosted = runners.get("hosted", {})
    allowlist = set(runners.get("estate_allowlist", []))
    rust = data.get("rust", {})

    if not hosted or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in hosted.items()
    ):
        raise PinCheckError(
            "config/ci/pins.toml: [runners.hosted] must map keys to runner strings"
        )
    for key, val in hosted.items():
        if val in DISALLOWED_RUNNER_LABELS:
            raise PinCheckError(
                f"config/ci/pins.toml: hosted runner {key}={val!r} uses floating/retired label"
            )
    for k in ("msrv", "stable"):
        v = rust.get(k)
        if not isinstance(v, str) or not SEMVER_RE.match(v):
            raise PinCheckError(
                f"config/ci/pins.toml: [rust].{k}={v!r} must be exact X.Y.Z semver"
            )

    cargo_data = loads_toml(CARGO_TOML_PATH.read_text(encoding="utf-8"))
    cargo_msrv = cargo_data.get("workspace", {}).get("package", {}).get("rust-version")
    if cargo_msrv != rust["msrv"]:
        raise PinCheckError(
            f"Cargo.toml workspace.package.rust-version ({cargo_msrv!r}) != config/ci/pins.toml [rust].msrv ({rust['msrv']!r})"
        )

    return dict(hosted), allowlist, {k: str(v) for k, v in rust.items()}


def _canonicalize_local_action(target: str, rel: Path, line_no: int) -> str:
    if "\\" in target:
        raise PinCheckError(
            f"{rel}:{line_no}: backslash in local action path is not permitted: {target}"
        )
    raw_sub = target[2:]
    raw_parts = raw_sub.split("/")
    if ".." in raw_parts:
        raise PinCheckError(
            f"{rel}:{line_no}: parent traversal `..` in local action path is not permitted: {target}"
        )
    parts = [p for p in raw_parts if p and p != "."]
    norm_rel = "/".join(parts)
    if not norm_rel:
        raise PinCheckError(f"{rel}:{line_no}: empty local action path: {target}")
    if norm_rel not in ALLOWED_LOCAL_ACTIONS:
        raise PinCheckError(
            f"{rel}:{line_no}: local action `./{norm_rel}` is not in the reviewed local-action allowlist {sorted(ALLOWED_LOCAL_ACTIONS)}"
        )
    return norm_rel


def _canonicalize_local_reusable_workflow(target: str, rel: Path, line_no: int) -> str:
    if "\\" in target:
        raise PinCheckError(
            f"{rel}:{line_no}: backslash in local reusable workflow path is not permitted: {target}"
        )
    if "@" in target:
        raise PinCheckError(
            f"{rel}:{line_no}: `@ref` suffix on local reusable workflow path is not permitted: {target}"
        )
    if "${{" in target:
        raise PinCheckError(
            f"{rel}:{line_no}: expression interpolation in local reusable workflow path is not permitted: {target}"
        )
    if not target.startswith("./"):
        raise PinCheckError(
            f"{rel}:{line_no}: local reusable workflow path must start with `./.github/workflows/`: {target}"
        )
    raw_parts = target[2:].split("/")
    if any(p in ("", ".", "..") for p in raw_parts):
        raise PinCheckError(
            f"{rel}:{line_no}: non-canonical segment or traversal in local reusable workflow path is not permitted: {target}"
        )
    if (
        len(raw_parts) != 3
        or raw_parts[0] != ".github"
        or raw_parts[1] != "workflows"
        or not LOCAL_WF_FILENAME_RE.match(raw_parts[2])
    ):
        raise PinCheckError(
            f"{rel}:{line_no}: local reusable workflow must be canonical `./.github/workflows/<name>.yml`: {target}"
        )
    return "/".join(raw_parts)


def _check_shell_node(
    node: Any, rel: Path, ctx_line: int, field_label: str, errors: list[str]
) -> str | None:
    if not isinstance(node, ScalarNode) or node.value not in ALLOWED_SHELLS:
        line_no = node.line if isinstance(node, ScalarNode) else ctx_line
        got = node.value if isinstance(node, ScalarNode) else type(node).__name__
        errors.append(
            f"{rel}:{line_no}: `{field_label}` must be one of {sorted(ALLOWED_SHELLS)}, got {got!r}"
        )
        return None
    return node.value


def _check_defaults_block(
    defaults_obj: Any, rel: Path, ctx_line: int, errors: list[str]
) -> tuple[str | None, str]:
    if defaults_obj is None:
        return None, ""
    if not isinstance(defaults_obj, dict):
        line_no = (
            defaults_obj.line if isinstance(defaults_obj, ScalarNode) else ctx_line
        )
        errors.append(f"{rel}:{line_no}: `defaults` must be a mapping")
        return None, ""
    extra = set(defaults_obj.keys()) - {"run"}
    if extra:
        errors.append(f"{rel}:{ctx_line}: unsupported `defaults` keys: {sorted(extra)}")
    run_def = defaults_obj.get("run")
    if run_def is None:
        return None, ""
    if not isinstance(run_def, dict):
        line_no = run_def.line if isinstance(run_def, ScalarNode) else ctx_line
        errors.append(f"{rel}:{line_no}: `defaults.run` must be a mapping")
        return None, ""
    extra_run = set(run_def.keys()) - {"shell", "working-directory"}
    if extra_run:
        errors.append(
            f"{rel}:{ctx_line}: unsupported `defaults.run` keys: {sorted(extra_run)}"
        )
    def_shell: str | None = None
    def_workdir = ""
    if "shell" in run_def:
        def_shell = _check_shell_node(
            run_def["shell"], rel, ctx_line, "defaults.run.shell", errors
        )
    if "working-directory" in run_def:
        wd_node = run_def["working-directory"]
        if (
            not isinstance(wd_node, ScalarNode)
            or wd_node.value not in ALLOWED_STEP_WORKDIRS
        ):
            wd_line = wd_node.line if isinstance(wd_node, ScalarNode) else ctx_line
            errors.append(
                f"{rel}:{wd_line}: `defaults.run.working-directory` must be in {sorted(ALLOWED_STEP_WORKDIRS)}"
            )
        else:
            def_workdir = wd_node.value
    return def_shell, def_workdir


def _is_valid_matrix_scalar(val: str, key_name: str = "") -> bool:
    if not MATRIX_VALUE_RE.match(val):
        return False
    if ".." in val or val.startswith((".", "-")) or val.endswith("."):
        return False
    if key_name == "target" and not SETUP_RUST_TARGET_TOKEN_RE.match(val):
        return False
    return True


def _validate_matrix_scalars(
    mat_obj: Any, rel: Path, ctx_line: int, errors: list[str]
) -> None:
    """Ensure `strategy.matrix` is a static YAML mapping whose scalars are plain tokens without `.` traversal."""
    if not isinstance(mat_obj, dict) or not mat_obj:
        line_no = mat_obj.line if isinstance(mat_obj, ScalarNode) else ctx_line
        errors.append(
            f"{rel}:{line_no}: `strategy.matrix` must be a non-empty static YAML mapping (dynamic `fromJSON(...)` expressions are prohibited)"
        )
        return
    for mk, mv in mat_obj.items():
        if isinstance(mv, list):
            for entry in mv:
                if isinstance(entry, ScalarNode):
                    if not _is_valid_matrix_scalar(entry.value, mk):
                        errors.append(
                            f"{rel}:{entry.line}: unsafe `strategy.matrix.{mk}` value {entry.value!r}"
                        )
                elif isinstance(entry, dict):
                    for rk, rv in entry.items():
                        if isinstance(rv, ScalarNode):
                            if not _is_valid_matrix_scalar(rv.value, rk):
                                errors.append(
                                    f"{rel}:{rv.line}: unsafe `strategy.matrix.{mk}.{rk}` value {rv.value!r}"
                                )
                        else:
                            errors.append(
                                f"{rel}:{ctx_line}: `strategy.matrix.{mk}.{rk}` must be a scalar"
                            )
                else:
                    errors.append(
                        f"{rel}:{ctx_line}: unsupported `strategy.matrix.{mk}` entry type"
                    )
        else:
            errors.append(
                f"{rel}:{ctx_line}: `strategy.matrix.{mk}` must be a sequence"
            )


def _check_runner_node(
    node: Any,
    rel: Path,
    ctx_line: int,
    hosted: dict[str, str],
    allowlist: set[str],
    errors: list[str],
) -> None:
    if not isinstance(node, ScalarNode):
        errors.append(
            f"{rel}:{ctx_line}: runner label must be a scalar string (not list/mapping)"
        )
        return
    rval = node.value
    if rval in DISALLOWED_RUNNER_LABELS:
        errors.append(
            f"{rel}:{node.line}: disallowed floating/retired runner label {rval!r}"
        )
        return
    if rval in allowlist:
        if node.pin_marker is not None:
            errors.append(
                f"{rel}:{node.line}: estate allowlist runner {rval!r} must not carry a hosted pin marker"
            )
        return
    marker = node.pin_marker
    if marker is None or marker[0] != "runner":
        errors.append(
            f"{rel}:{node.line}: hosted runner {rval!r} must carry `# pin:runner=<key>`"
        )
        return
    key = marker[1]
    if key not in hosted:
        errors.append(
            f"{rel}:{node.line}: unknown `# pin:runner={key}` (not in config/ci/pins.toml)"
        )
    elif hosted[key] != rval:
        errors.append(
            f"{rel}:{node.line}: runner {rval!r} does not match config/ci/pins.toml {key}={hosted[key]!r}"
        )


def _check_rust_pin_node(
    node: Any,
    rel: Path,
    ctx_line: int,
    rust: dict[str, str],
    errors: list[str],
    label: str,
) -> bool:
    if not isinstance(node, ScalarNode):
        errors.append(f"{rel}:{ctx_line}: {label} must be a scalar string")
        return False
    marker = node.pin_marker
    if marker is None or marker[0] != "rust":
        errors.append(
            f"{rel}:{node.line}: {label}={node.value!r} must carry `# pin:rust=<msrv|stable>`"
        )
        return False
    key = marker[1]
    if key not in rust:
        errors.append(
            f"{rel}:{node.line}: unknown `# pin:rust={key}` (not in config/ci/pins.toml)"
        )
        return False
    if rust[key] != node.value:
        errors.append(
            f"{rel}:{node.line}: {label}={node.value!r} != config/ci/pins.toml [rust].{key}={rust[key]!r}"
        )
        return False
    return True


def _check_container_spec(
    spec: Any,
    rel: Path,
    ctx_line: int,
    field_name: str,
    errors: list[str],
) -> str:
    """Validate a container/service spec (only `image` and `--user` `options` allowed; no volume mounts or env overrides)."""
    if not isinstance(spec, dict):
        line_no = spec.line if isinstance(spec, ScalarNode) else ctx_line
        errors.append(
            f"{rel}:{line_no}: `{field_name}` must be a mapping with a digest-pinned `image:` key (string shorthand is refused)"
        )
        return ""
    unknown_keys = set(spec.keys()) - ALLOWED_CONTAINER_KEYS
    if unknown_keys:
        errors.append(
            f"{rel}:{ctx_line}: `{field_name}` contains unsupported keys {sorted(unknown_keys)} (only `image` and `options` are permitted)"
        )
    img_val = ""
    img_node = spec.get("image")
    if not isinstance(img_node, ScalarNode) or not img_node.value:
        errors.append(
            f"{rel}:{ctx_line}: `{field_name}` mapping is missing scalar `image:`"
        )
    else:
        img_val = img_node.value
        if ":latest" in img_val or not DIGEST_RE.search(img_val):
            errors.append(
                f"{rel}:{img_node.line}: container image must carry `@sha256:<64-hex>` and no `:latest`: {img_val}"
            )
        elif img_val not in ALLOWED_CONTAINER_IMAGES:
            errors.append(
                f"{rel}:{img_node.line}: `{field_name}.image` `{img_val}` is not in `ALLOWED_CONTAINER_IMAGES`"
            )
    if "options" in spec:
        opt_node = spec["options"]
        if not isinstance(opt_node, ScalarNode) or (
            opt_node.value and not CONTAINER_OPTIONS_RE.match(opt_node.value.strip())
        ):
            opt_line = opt_node.line if isinstance(opt_node, ScalarNode) else ctx_line
            errors.append(
                f"{rel}:{opt_line}: `{field_name}.options` may only specify `--user <root|uid[:gid]>`"
            )
    return img_val


def _check_env_map(
    env_obj: Any,
    rel: Path,
    ctx_line: int,
    rust: dict[str, str],
    allow_rust_bootstrap_keys: bool,
    errors: list[str],
) -> bool:
    """Validate an env block against the explicit allowlist and exact tool-version semver pins."""
    if env_obj is None or (isinstance(env_obj, ScalarNode) and env_obj.value == ""):
        return False
    if not isinstance(env_obj, dict):
        line_no = env_obj.line if isinstance(env_obj, ScalarNode) else ctx_line
        errors.append(f"{rel}:{line_no}: `env` must be a mapping")
        return False

    allowed = set(ALLOWED_GENERAL_ENV_KEYS)
    if allow_rust_bootstrap_keys:
        allowed |= ALLOWED_INLINE_BOOTSTRAP_ENV_KEYS

    seen_upper: set[str] = set()
    has_governed_rust = False
    for ek, ev in env_obj.items():
        ev_line = ev.line if isinstance(ev, ScalarNode) else ctx_line
        ek_up = ek.upper()
        if ek_up in seen_upper:
            errors.append(f"{rel}:{ev_line}: case-colliding duplicate `env` key {ek!r}")
            continue
        seen_upper.add(ek_up)

        if ek not in allowed:
            errors.append(
                f"{rel}:{ev_line}: `env.{ek}` is not in the permitted workflow environment allowlist {sorted(ALLOWED_GENERAL_ENV_KEYS)}"
            )
            continue

        if ek == "RUST_TOOLCHAIN":
            if _check_rust_pin_node(
                ev, rel, ctx_line, rust, errors, "env.RUST_TOOLCHAIN"
            ):
                has_governed_rust = True
        elif ek in SEMVER_PINNED_ENV_KEYS:
            if not isinstance(ev, ScalarNode) or not SEMVER_RE.match(ev.value):
                got = ev.value if isinstance(ev, ScalarNode) else type(ev).__name__
                errors.append(
                    f"{rel}:{ev_line}: `env.{ek}` must be an exact X.Y.Z semver version pin, got {got!r}"
                )
        elif ek in EXACT_ENV_VALUE_RULES:
            allowed_vals = EXACT_ENV_VALUE_RULES[ek]
            if not isinstance(ev, ScalarNode) or ev.value not in allowed_vals:
                got = ev.value if isinstance(ev, ScalarNode) else type(ev).__name__
                errors.append(
                    f"{rel}:{ev_line}: `env.{ek}` must be one of {sorted(allowed_vals)}, got {got!r}"
                )
        elif ek == "MACOSX_DEPLOYMENT_TARGET":
            if not isinstance(ev, ScalarNode) or not MACOSX_TARGET_RE.match(ev.value):
                got = ev.value if isinstance(ev, ScalarNode) else type(ev).__name__
                errors.append(
                    f"{rel}:{ev_line}: `env.MACOSX_DEPLOYMENT_TARGET` must match X.Y, got {got!r}"
                )
        elif isinstance(ev, ScalarNode):
            deobf = RUST_TOKEN_DEOBF_RE.sub("", ev.value)
            if FLOATING_RUST_RE.search(ev.value) or FLOATING_RUST_RE.search(deobf):
                errors.append(
                    f"{rel}:{ev.line}: floating Rust reference in env.{ek}: {ev.value}"
                )
    return has_governed_rust


def _normalize_action_slug(action_slug: str) -> str:
    return "/".join(
        p
        for p in action_slug.strip("/").lower().split("/")
        if p and p not in (".", "..")
    )


def _extract_scalar_env_dict(env_obj: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    if isinstance(env_obj, dict):
        for k, v in env_obj.items():
            if isinstance(k, str) and isinstance(v, ScalarNode):
                out[k] = v.value
    return out


def _resolve_version_token(raw_tok: str, effective_env: dict[str, str]) -> str | None:
    tok = raw_tok.strip().strip("'\"")
    if not tok:
        return None
    m_ref = ENV_VAR_REF_RE.match(tok)
    if m_ref:
        key = m_ref.group(1) or m_ref.group(2) or m_ref.group(3) or ""
        val = effective_env.get(key)
        if val is None and "$" in raw_tok and key.lower() != key:
            for ek, ev in effective_env.items():
                if ek.lower() == key.lower():
                    return None
        if val is None or "${{" in val or "$" in val:
            return None
        return val
    if "$" in tok or "`" in tok:
        return None
    return tok


def _check_external_action_inputs(
    action_slug: str,
    with_obj: Any,
    rel: Path,
    line_no: int,
    errors: list[str],
    allowed_matrix_keys: set[str] | None = None,
) -> None:
    """Enforce exact allowlisted external actions and complete `with:` input schemas (case-insensitive)."""
    slug_norm = _normalize_action_slug(action_slug)
    if with_obj is not None and not isinstance(with_obj, dict):
        errors.append(
            f"{rel}:{line_no}: `{action_slug}` `with` block must be a YAML mapping"
        )
        return
    with_ci: dict[str, Any] = {}
    if isinstance(with_obj, dict):
        for wk, wv in with_obj.items():
            if not isinstance(wk, str) or not isinstance(wv, ScalarNode):
                errors.append(
                    f"{rel}:{line_no}: `{action_slug}` `with` entries must be scalar key/value pairs"
                )
                return
            lk = wk.lower()
            if lk in with_ci:
                errors.append(
                    f"{rel}:{line_no}: duplicate case-insensitive `with.{lk}` input on `{action_slug}`"
                )
                return
            for m_mref in re.finditer(
                r"\$\{\{\s*matrix\.([A-Za-z0-9_-]+)\s*\}\}", wv.value
            ):
                if (
                    allowed_matrix_keys is not None
                    and m_mref.group(1) not in allowed_matrix_keys
                ):
                    errors.append(
                        f"{rel}:{line_no}: `{action_slug}` `with.{lk}` references undefined `matrix.{m_mref.group(1)}`"
                    )
            with_ci[lk] = wv

    if slug_norm == "actions/setup-go":
        extra_go = set(with_ci.keys()) - {"go-version"}
        if extra_go:
            errors.append(
                f"{rel}:{line_no}: unsupported `actions/setup-go` inputs {sorted(extra_go)} (only `go-version` is permitted)"
            )
        gv = with_ci.get("go-version")
        if not isinstance(gv, ScalarNode) or not SEMVER_RE.match(gv.value):
            got = gv.value if isinstance(gv, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `actions/setup-go` `go-version` must be exact X.Y.Z semver, got {got!r}"
            )
    elif slug_norm == "actions/setup-node":
        extra_nd = set(with_ci.keys()) - {"node-version", "registry-url"}
        if extra_nd:
            errors.append(
                f"{rel}:{line_no}: unsupported `actions/setup-node` inputs {sorted(extra_nd)} (only `node-version` and `registry-url` are permitted)"
            )
        nv = with_ci.get("node-version")
        if not isinstance(nv, ScalarNode) or not SEMVER_RE.match(nv.value):
            got = nv.value if isinstance(nv, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `actions/setup-node` `node-version` must be exact X.Y.Z semver, got {got!r}"
            )
        reg = with_ci.get("registry-url")
        if reg is not None and reg.value.strip() != "https://registry.npmjs.org":
            errors.append(
                f"{rel}:{line_no}: `actions/setup-node` `registry-url` must be `https://registry.npmjs.org`, got {reg.value!r}"
            )
    elif slug_norm == "golangci/golangci-lint-action":
        extra_gl = set(with_ci.keys()) - {"args", "version", "working-directory"}
        if extra_gl:
            errors.append(
                f"{rel}:{line_no}: unsupported `golangci/golangci-lint-action` inputs: {sorted(extra_gl)}"
            )
        lv = with_ci.get("version")
        if not isinstance(lv, ScalarNode) or not V_SEMVER_RE.match(lv.value):
            got = lv.value if isinstance(lv, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `golangci/golangci-lint-action` `version` must be exact vX.Y.Z semver, got {got!r}"
            )
        gargs = with_ci.get("args")
        if gargs is not None and gargs.value.strip() != "./...":
            errors.append(
                f"{rel}:{line_no}: `golangci/golangci-lint-action` `args` must be `./...`, got {gargs.value!r}"
            )
        gwd = with_ci.get("working-directory")
        if (
            not isinstance(gwd, ScalarNode)
            or gwd.value.strip() != "bindings/go/ipcprims"
        ):
            got_wd = gwd.value if isinstance(gwd, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `golangci/golangci-lint-action` `working-directory` must be `bindings/go/ipcprims`, got {got_wd!r}"
            )
    elif slug_norm == "goto-bus-stop/setup-zig":
        extra_zg = set(with_ci.keys()) - {"version"}
        if extra_zg:
            errors.append(
                f"{rel}:{line_no}: unsupported `goto-bus-stop/setup-zig` inputs: {sorted(extra_zg)}"
            )
        zv = with_ci.get("version")
        if not isinstance(zv, ScalarNode) or not SEMVER_RE.match(zv.value):
            got = zv.value if isinstance(zv, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `goto-bus-stop/setup-zig` `version` must be exact X.Y.Z semver, got {got!r}"
            )
    elif slug_norm == "actions/download-artifact":
        extra_da = set(with_ci.keys()) - {"name", "path", "pattern"}
        if extra_da:
            errors.append(
                f"{rel}:{line_no}: unsupported `actions/download-artifact` inputs: {sorted(extra_da)}"
            )
        pnode = with_ci.get("path")
        if (
            not isinstance(pnode, ScalarNode)
            or pnode.value not in ALLOWED_DOWNLOAD_ARTIFACT_PATHS
            or not _has_clean_path_segments(pnode.value)
        ):
            got_p = pnode.value if isinstance(pnode, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `actions/download-artifact` requires `with.path` in {sorted(ALLOWED_DOWNLOAD_ARTIFACT_PATHS)}, got {got_p!r}"
            )
        dname = with_ci.get("name")
        dpat = with_ci.get("pattern")
        if (dname is None) == (dpat is None):
            errors.append(
                f"{rel}:{line_no}: `actions/download-artifact` must set exactly one of `with.name` or `with.pattern`"
            )
        elif dname is not None and dname.value not in (
            "c-header",
            "ffi-bundle",
            "sbom",
        ):
            errors.append(
                f"{rel}:{line_no}: unreviewed `actions/download-artifact` `with.name` {dname.value!r}"
            )
        elif dpat is not None and dpat.value not in (
            "cli-*",
            "ffi-*",
            "ffi-shared-*",
            "ts-prebuilds-*",
        ):
            errors.append(
                f"{rel}:{line_no}: unreviewed `actions/download-artifact` `with.pattern` {dpat.value!r}"
            )
    elif slug_norm == "actions/checkout":
        extra_co = set(with_ci.keys()) - ALLOWED_CHECKOUT_WITH_KEYS
        if extra_co:
            errors.append(
                f"{rel}:{line_no}: unsupported `actions/checkout` inputs {sorted(extra_co)} (`path`, `repository`, and `ssh-key` are refused)"
            )
        pcred = with_ci.get("persist-credentials")
        if not isinstance(pcred, ScalarNode) or pcred.value.strip().lower() != "false":
            got_pc = pcred.value if isinstance(pcred, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `actions/checkout` must explicitly set `with.persist-credentials: false` (got {got_pc!r})"
            )
        fdepth = with_ci.get("fetch-depth")
        if fdepth is not None and fdepth.value.strip() not in ("0", "1"):
            errors.append(
                f"{rel}:{line_no}: `actions/checkout` `with.fetch-depth` must be `0` or `1`, got {fdepth.value!r}"
            )
        cref = with_ci.get("ref")
        if cref is not None and (
            cref.value.strip() != "${{ inputs.tag || github.ref }}"
            or rel.as_posix() != ".github/workflows/typescript-publish-npm.yml"
        ):
            errors.append(
                f"{rel}:{line_no}: `actions/checkout` `with.ref` is only permitted as `${{{{ inputs.tag || github.ref }}}}` in `typescript-publish-npm.yml`, got {cref.value!r}"
            )
    elif slug_norm == "actions/upload-artifact":
        extra_ua = set(with_ci.keys()) - ALLOWED_UPLOAD_ARTIFACT_WITH_KEYS
        if extra_ua:
            errors.append(
                f"{rel}:{line_no}: unsupported `actions/upload-artifact` inputs: {sorted(extra_ua)}"
            )
        allowed_upload_names = {
            "c-header",
            "cli-${{ matrix.artifact_suffix }}",
            "cli-darwin-amd64",
            "cli-darwin-arm64",
            "cli-windows-amd64",
            "cli-windows-arm64",
            "ffi-${{ matrix.artifact_suffix }}",
            "ffi-bundle",
            "ffi-darwin-amd64",
            "ffi-darwin-arm64",
            "ffi-shared-${{ matrix.artifact_suffix }}",
            "ffi-shared-darwin-amd64",
            "ffi-shared-darwin-arm64",
            "ffi-shared-windows-amd64",
            "ffi-shared-windows-amd64-gnu",
            "ffi-shared-windows-amd64-msvc",
            "ffi-shared-windows-arm64",
            "ffi-windows-amd64",
            "ffi-windows-arm64",
            "sbom",
            "ts-npm-dir",
            "ts-prebuilds-darwin-arm64",
            "ts-prebuilds-linux",
            "ts-prebuilds-linux-arm64-gnu-native",
            "ts-prebuilds-win32-x64-msvc",
        }
        unode = with_ci.get("name")
        upath = with_ci.get("path")
        if not isinstance(unode, ScalarNode) or unode.value not in allowed_upload_names:
            got_un = unode.value if isinstance(unode, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `actions/upload-artifact` `with.name` must be in the reviewed artifact-name allowlist, got {got_un!r}"
            )
        if (
            not isinstance(upath, ScalarNode)
            or upath.value not in ALLOWED_UPLOAD_ARTIFACT_PATHS
        ):
            got_up = upath.value if isinstance(upath, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `actions/upload-artifact` `with.path` must be in `ALLOWED_UPLOAD_ARTIFACT_PATHS`, got {got_up!r}"
            )
    elif slug_norm == "msys2/setup-msys2":
        extra_ms = set(with_ci.keys()) - ALLOWED_MSYS2_WITH_KEYS
        if extra_ms:
            errors.append(
                f"{rel}:{line_no}: unsupported `msys2/setup-msys2` inputs: {sorted(extra_ms)}"
            )
        inst_node = with_ci.get("install")
        msys_node = with_ci.get("msystem")
        ptype_node = with_ci.get("path-type")
        upd_node = with_ci.get("update")
        if (
            not isinstance(inst_node, ScalarNode)
            or inst_node.value.strip() != "mingw-w64-x86_64-gcc"
        ):
            got_inst = inst_node.value if isinstance(inst_node, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `msys2/setup-msys2` `with.install` must be `mingw-w64-x86_64-gcc`, got {got_inst!r}"
            )
        if (
            not isinstance(msys_node, ScalarNode)
            or msys_node.value.strip() != "MINGW64"
        ):
            got_ms = msys_node.value if isinstance(msys_node, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `msys2/setup-msys2` `with.msystem` must be `MINGW64`, got {got_ms!r}"
            )
        if (
            not isinstance(ptype_node, ScalarNode)
            or ptype_node.value.strip() != "inherit"
        ):
            got_pt = ptype_node.value if isinstance(ptype_node, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `msys2/setup-msys2` `with.path-type` must be `inherit`, got {got_pt!r}"
            )
        if not isinstance(
            upd_node, ScalarNode
        ) or upd_node.value.strip().lower() not in ("true", "false"):
            got_up = upd_node.value if isinstance(upd_node, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `msys2/setup-msys2` `with.update` must be `true` or `false`, got {got_up!r}"
            )
    elif slug_norm == "peter-evans/create-pull-request":
        reviewed_pr_body = (
            "## Go Bindings Update\n\n"
            "This PR updates the prebuilt FFI libraries for the Go bindings to:\n"
            "v${{ needs.validate.outputs.version }}\n\n"
            "Merge this PR BEFORE tagging so the release tag includes prebuilt libs and `go get` works.\n\n"
            "### Platforms Updated\n"
            "- linux-amd64 (glibc)\n"
            "- linux-amd64-musl\n"
            "- linux-arm64 (glibc)\n"
            "- linux-arm64-musl\n"
            "- darwin-amd64\n"
            "- darwin-arm64\n"
            "- windows-amd64\n\n"
            "### Shared Libraries (opt-in)\n"
            "Prebuilt shared libraries for the `ipcprims_shared` build tag:\n\n"
            "- linux-amd64 (glibc): libipcprims_ffi.so\n"
            "- linux-arm64 (glibc): libipcprims_ffi.so\n"
            "- linux-amd64-musl: libipcprims_ffi.so\n"
            "- linux-arm64-musl: libipcprims_ffi.so\n"
            "- darwin-amd64: libipcprims_ffi.dylib (install_name: @rpath/...)\n"
            "- darwin-arm64: libipcprims_ffi.dylib (install_name: @rpath/...)\n"
            "- windows-amd64: ipcprims_ffi.dll + libipcprims_ffi.dll.a\n\n"
            "### Testing\n"
            "After merging:\n"
            "```bash\n"
            "cd bindings/go/ipcprims\n"
            "go test -v ./...\n"
            "```\n"
            "---\n"
            "Auto-generated by Go bindings prep workflow for v${{ needs.validate.outputs.version }}"
        )
        req_pr = {
            "base": "main",
            "body": reviewed_pr_body,
            "branch": "go-bindings/v${{ needs.validate.outputs.version }}",
            "commit-message": "feat(bindings): update Go prebuilt libs for v${{ needs.validate.outputs.version }}",
            "delete-branch": "true",
            "title": "feat(bindings): update Go prebuilt libs for v${{ needs.validate.outputs.version }}",
            "token": "${{ secrets.GITHUB_TOKEN }}",
        }
        extra_pr = set(with_ci.keys()) - set(req_pr.keys())
        if extra_pr:
            errors.append(
                f"{rel}:{line_no}: unsupported `peter-evans/create-pull-request` inputs: {sorted(extra_pr)}"
            )
        for pk, pv in req_pr.items():
            pn = with_ci.get(pk)
            if not isinstance(pn, ScalarNode) or pn.value.strip() != pv:
                got_pv = pn.value if isinstance(pn, ScalarNode) else None
                errors.append(
                    f"{rel}:{line_no}: `peter-evans/create-pull-request` `with.{pk}` does not match reviewed value (got {got_pv!r})"
                )
    elif slug_norm == "softprops/action-gh-release":
        reviewed_rel_body = (
            "## ipcprims v${{ needs.validate-version.outputs.version }}\n\n"
            "Reliable inter-process communication with permissive licensing.\n\n"
            "### Platform Matrix\n\n"
            "| Platform | CLI | FFI | Go Bindings |\n"
            "|----------|-----|-----|-------------|\n"
            "| Linux x64 (glibc 2.17+) | `ipcprims-*-linux-amd64.tar.gz` | In FFI bundle | Supported |\n"
            "| Linux x64 (musl) | `ipcprims-*-linux-amd64-musl.tar.gz` | In FFI bundle | Supported |\n"
            "| Linux arm64 (glibc 2.17+) | `ipcprims-*-linux-arm64.tar.gz` | In FFI bundle | Supported |\n"
            "| Linux arm64 (musl) | `ipcprims-*-linux-arm64-musl.tar.gz` | In FFI bundle | Supported |\n"
            "| macOS x64 | `ipcprims-*-darwin-amd64.tar.gz` | In FFI bundle | Supported |\n"
            "| macOS arm64 | `ipcprims-*-darwin-arm64.tar.gz` | In FFI bundle | Supported |\n"
            "| Windows x64 | `ipcprims-*-windows-amd64.zip` | In FFI bundle | Supported |\n"
            "| Windows arm64 | `ipcprims-*-windows-arm64.zip` | In FFI bundle | **Not supported** |\n\n"
            "Notes:\n"
            "- Windows CLI uses named pipe transport (v0.2.1+).\n"
            "- No Windows arm64 Go bindings (MinGW lacks arm64 support)."
        )
        extra_rel = set(with_ci.keys()) - {"body", "draft", "files"}
        if extra_rel:
            errors.append(
                f"{rel}:{line_no}: unsupported `softprops/action-gh-release` inputs: {sorted(extra_rel)}"
            )
        dr = with_ci.get("draft")
        fl = with_ci.get("files")
        bd = with_ci.get("body")
        if not isinstance(dr, ScalarNode) or dr.value.strip().lower() != "true":
            got_dr = dr.value if isinstance(dr, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `softprops/action-gh-release` `with.draft` must be `true`, got {got_dr!r}"
            )
        if not isinstance(fl, ScalarNode) or fl.value.strip() != "release/*":
            got_fl = fl.value if isinstance(fl, ScalarNode) else None
            errors.append(
                f"{rel}:{line_no}: `softprops/action-gh-release` `with.files` must be `release/*`, got {got_fl!r}"
            )
        if not isinstance(bd, ScalarNode) or bd.value.strip() != reviewed_rel_body:
            errors.append(
                f"{rel}:{line_no}: `softprops/action-gh-release` `with.body` does not match reviewed release body template"
            )
    else:
        errors.append(
            f"{rel}:{line_no}: external action `{action_slug}` is not in the reviewed external-action contract allowlist"
        )


def _check_inline_rust_bootstrap_step(
    step: dict[str, Any],
    rel: Path,
    step_line: int,
    step_own_governed_rust: bool,
    errors: list[str],
) -> bool:
    """Require any inline Rust bootstrap step to match one of the verbatim raw script templates with zero `${{`."""
    allowed_step_keys = {"name", "shell", "env", "run"}
    extra_keys = set(step.keys()) - allowed_step_keys
    if extra_keys:
        errors.append(
            f"{rel}:{step_line}: inline Rust setup step has unsupported keys: {sorted(extra_keys)}"
        )
    if not step_own_governed_rust:
        errors.append(
            f"{rel}:{step_line}: inline Rust setup step must declare `env.RUST_TOOLCHAIN` governed by `# pin:rust=<msrv|stable>`"
        )
    shell_node = step.get("shell")
    if not isinstance(shell_node, ScalarNode) or shell_node.value != "bash":
        errors.append(
            f"{rel}:{step_line}: inline Rust setup step must explicitly set `shell: bash`"
        )
    r_node = step.get("run")
    if not isinstance(r_node, ScalarNode):
        errors.append(
            f"{rel}:{step_line}: inline Rust setup step must have a scalar `run` script"
        )
        return False

    if "${{" in r_node.value:
        errors.append(
            f"{rel}:{r_node.line}: inline Rust setup script must not contain `${{{{ ... }}}}` expressions"
        )
        return False

    raw_lines = _raw_script_lines(r_node.value)
    env_map = step.get("env") if isinstance(step.get("env"), dict) else {}
    env_keys = set(env_map.keys())

    if raw_lines == REVIEWED_INLINE_RUSTUP_RAW_LINES:
        if env_keys != {"RUST_TOOLCHAIN"}:
            errors.append(
                f"{rel}:{r_node.line}: inline rustup setup step `env` must contain only `RUST_TOOLCHAIN`, got {sorted(env_keys)}"
            )
            return False
        return step_own_governed_rust and not extra_keys

    if raw_lines == REVIEWED_INLINE_MUSL_RUSTUP_INIT_RAW_LINES:
        expected_keys = {"RUST_TOOLCHAIN", "RUSTUP_VERSION", "RUSTUP_INIT_SHA256"}
        if env_keys != expected_keys:
            errors.append(
                f"{rel}:{r_node.line}: musl rustup-init setup step `env` must contain {sorted(expected_keys)}, got {sorted(env_keys)}"
            )
            return False
        rv = env_map["RUSTUP_VERSION"]
        rs = env_map["RUSTUP_INIT_SHA256"]
        ok = True
        if not isinstance(rv, ScalarNode) or rv.value != REVIEWED_MUSL_RUSTUP_VERSION:
            errors.append(
                f"{rel}:{r_node.line}: musl `RUSTUP_VERSION` must equal reviewed pin {REVIEWED_MUSL_RUSTUP_VERSION!r}"
            )
            ok = False
        if not isinstance(rs, ScalarNode) or rs.value != REVIEWED_MUSL_RUSTUP_SHA256:
            errors.append(
                f"{rel}:{r_node.line}: musl `RUSTUP_INIT_SHA256` must equal reviewed SHA-256"
            )
            ok = False
        return ok and step_own_governed_rust and not extra_keys

    errors.append(
        f"{rel}:{r_node.line}: inline Rust setup script does not match any complete verbatim reviewed template (use `./.github/actions/setup-rust`)"
    )
    return False


def _find_unquoted_heredoc_op(line: str) -> tuple[str, bool] | None:
    if line.lstrip(" \t").startswith("#"):
        return None
    in_s = False
    in_d = False
    esc = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if esc:
            esc = False
            i += 1
            continue
        if in_s:
            if ch == "'":
                in_s = False
            i += 1
            continue
        if in_d:
            if ch == "\\":
                esc = True
            elif ch == '"':
                in_d = False
            i += 1
            continue
        if ch == "\\":
            esc = True
            i += 1
            continue
        if ch == "'":
            in_s = True
            i += 1
            continue
        if ch == '"':
            in_d = True
            i += 1
            continue
        if ch == "<" and i + 1 < n and line[i + 1] == "<":
            if i + 2 < n and line[i + 2] == "<":
                i += 3
                continue
            j = i + 2
            if j < n and line[j] == "-":
                j += 1
            while j < n and line[j] in (" ", "\t"):
                j += 1
            rest = line[j:]
            m = re.match(r"^(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1", rest)
            if m:
                is_quoted = bool(m.group(1))
                return m.group(2), is_quoted
            return ("", False)
        i += 1
    return None


def _extract_command_substitutions(text: str) -> list[str]:
    subs: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "$" and i + 1 < n and text[i + 1] == "(":
            if i + 2 < n and text[i + 2] == "(":
                i += 3
                continue
            depth = 1
            j = i + 2
            while j < n and depth > 0:
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == "(":
                    depth += 1
                elif text[j] == ")":
                    depth -= 1
                j += 1
            subs.append(text[i + 2 : max(i + 2, j - 1)])
            i = j
            continue
        if text[i] == "`":
            j = i + 1
            while j < n and text[j] != "`":
                if text[j] == "\\":
                    j += 2
                    continue
                j += 1
            subs.append(text[i + 1 : j])
            i = j + 1
            continue
        i += 1
    return subs


def _find_matching_paren(text: str, start_after_open: int) -> int:
    depth = 1
    in_s = False
    in_d = False
    esc = False
    j = start_after_open
    n = len(text)
    while j < n and depth > 0:
        c = text[j]
        if esc:
            esc = False
            j += 1
            continue
        if in_s:
            if c == "'":
                in_s = False
            j += 1
            continue
        if c == "\\":
            esc = True
            j += 1
            continue
        if c == "'":
            in_s = True
            j += 1
            continue
        if c == '"':
            in_d = not in_d
            j += 1
            continue
        if not in_d:
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
        j += 1
    return j


def _has_unreviewed_top_level_parens(shell_line: str, line_norm: str) -> bool:
    if line_norm in (
        '(cd "$dir" && npm publish --access public --dry-run)',
        "(cd bindings/typescript && npm publish --access public --dry-run)",
    ):
        return False
    s_trim = shell_line.strip(" \t")
    if s_trim.endswith(" {") and FUNC_DEF_RE.match(s_trim[:-2].strip(" \t")):
        return False
    in_s = False
    in_d = False
    esc = False
    i = 0
    n = len(shell_line)
    while i < n:
        ch = shell_line[i]
        if esc:
            esc = False
            i += 1
            continue
        if in_s:
            if ch == "'":
                in_s = False
            i += 1
            continue
        if ch == "\\":
            esc = True
            i += 1
            continue
        if ch == "$" and i + 1 < n and shell_line[i + 1] == "(":
            if i + 2 < n and shell_line[i + 2] == "(":
                end_a = shell_line.find("))", i + 3)
                i = n if end_a == -1 else end_a + 2
                continue
            i = _find_matching_paren(shell_line, i + 2)
            continue
        if in_d:
            if ch == '"':
                in_d = False
            i += 1
            continue
        if ch == "'":
            in_s = True
        elif ch == '"':
            in_d = True
        elif ch in ("(", ")"):
            return True
        i += 1
    return False


def _scan_top_level_shell_ops(line: str) -> set[str]:
    ops: set[str] = set()
    in_s = False
    in_d = False
    esc = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if esc:
            esc = False
            i += 1
            continue
        if in_s:
            if ch == "'":
                in_s = False
            i += 1
            continue
        if ch == "\\":
            esc = True
            i += 1
            continue
        if ch == "$" and i + 1 < n and line[i + 1] == "(":
            if i + 2 < n and line[i + 2] == "(":
                end_a = line.find("))", i + 3)
                i = n if end_a == -1 else end_a + 2
                continue
            i = _find_matching_paren(line, i + 2)
            continue
        if in_d:
            if ch == '"':
                in_d = False
            i += 1
            continue
        if ch == "'":
            in_s = True
            i += 1
            continue
        if ch == '"':
            in_d = True
            i += 1
            continue
        if ch == "|":
            if i + 1 < n and line[i + 1] == "|":
                ops.add("||")
                i += 2
                continue
            ops.add("|")
            i += 1
            continue
        if ch == "&":
            if i + 1 < n and line[i + 1] == "&":
                ops.add("&&")
                i += 2
                continue
            if (i > 0 and line[i - 1] in (">", "<")) or (
                i + 1 < n and line[i + 1] == ">"
            ):
                i += 1
                continue
            ops.add("&")
            i += 1
            continue
        i += 1
    return ops


def _split_shell_clauses(
    line: str, cmd_sub_map: dict[str, str] | None = None
) -> list[str]:
    if cmd_sub_map is None:
        cmd_sub_map = {}
    line = GHA_EXPR_RE.sub("GHA_EXPR_VAL", line)
    clauses: list[str] = []
    sub_clauses: list[str] = []
    cur: list[str] = []
    in_s = False
    in_d = False
    esc = False
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if esc:
            cur.append(ch)
            esc = False
            i += 1
            continue
        if in_s:
            cur.append(ch)
            if ch == "'":
                in_s = False
            i += 1
            continue
        if ch == "\\":
            cur.append(ch)
            esc = True
            i += 1
            continue
        if ch == "$" and i + 1 < n and line[i + 1] == "(":
            if i + 2 < n and line[i + 2] == "(":
                end_arith = line.find("))", i + 3)
                if end_arith == -1:
                    sub_clauses.append("__INVALID_ARITH__")
                    i = n
                    continue
                arith_body = " ".join(line[i + 3 : end_arith].strip().split())
                if arith_body != "attempt * attempt":
                    sub_clauses.append(f"__DISALLOWED_ARITH__:{arith_body}")
                cur.append("0")
                i = min(n, end_arith + 2)
                continue
            end_sub = _find_matching_paren(line, i + 2)
            inner = line[i + 2 : max(i + 2, end_sub - 1)]
            marker = f"__CMD_SUB_{len(cmd_sub_map)}__"
            cmd_sub_map[marker] = " ".join(inner.strip().split())
            sub_clauses.extend(_split_shell_clauses(inner, cmd_sub_map))
            cur.append(marker)
            i = end_sub
            continue
        if not in_d and ch in ("<", ">") and i + 1 < n and line[i + 1] == "(":
            end_proc = _find_matching_paren(line, i + 2)
            inner_proc = line[i + 2 : max(i + 2, end_proc - 1)]
            sub_clauses.extend(_split_shell_clauses(inner_proc, cmd_sub_map))
            cur.append("__PROC_SUB__")
            i = end_proc
            continue
        if ch == "`":
            j = i + 1
            while j < n and line[j] != "`":
                if line[j] == "\\":
                    j += 2
                    continue
                j += 1
            inner = line[i + 1 : j]
            marker = f"__CMD_SUB_{len(cmd_sub_map)}__"
            cmd_sub_map[marker] = " ".join(inner.strip().split())
            sub_clauses.extend(_split_shell_clauses(inner, cmd_sub_map))
            cur.append(marker)
            i = min(n, j + 1)
            continue
        if in_d:
            cur.append(ch)
            if ch == '"':
                in_d = False
            i += 1
            continue
        if ch == "'":
            cur.append(ch)
            in_s = True
        elif ch == '"':
            cur.append(ch)
            in_d = True
        elif ch == "&" and (
            (i > 0 and line[i - 1] in (">", "<")) or (i + 1 < n and line[i + 1] == ">")
        ):
            cur.append(ch)
        elif ch in (";", "|", "&"):
            clauses.append("".join(cur))
            cur = []
        elif ch == "{" and (i + 1 >= n or line[i + 1] in (" ", "\t")):
            clauses.append("".join(cur))
            cur = []
        elif ch == "(" and "".join(cur).strip(" \t") == "":
            pass
        else:
            cur.append(ch)
        i += 1
    clauses.append("".join(cur))
    out: list[str] = []
    for raw_c in clauses + sub_clauses:
        s = raw_c.strip(" \t")
        while s.startswith("(") or (
            s.startswith("{") and (len(s) == 1 or s[1] in (" ", "\t"))
        ):
            s = s[1:].strip(" \t")
        while s.endswith(")") and s.count(")") > s.count("("):
            s = s[:-1].strip(" \t")
        if s:
            out.append(s)
    return out


def _tokenize_shell_words(clause: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    raw_buf: list[str] = []
    unq_buf: list[str] = []
    in_s = False
    in_d = False
    esc = False

    def flush() -> None:
        if raw_buf:
            tokens.append(("".join(raw_buf), "".join(unq_buf)))
            raw_buf.clear()
            unq_buf.clear()

    n = len(clause)
    pos = 0
    while pos < n:
        ch = clause[pos]
        if esc:
            raw_buf.append(ch)
            unq_buf.append(ch)
            esc = False
            pos += 1
            continue
        if in_s:
            raw_buf.append(ch)
            if ch == "'":
                in_s = False
            else:
                unq_buf.append(ch)
            pos += 1
            continue
        if in_d:
            raw_buf.append(ch)
            if ch == "\\":
                esc = True
            elif ch == '"':
                in_d = False
            else:
                unq_buf.append(ch)
            pos += 1
            continue
        if ch in (" ", "\t"):
            flush()
            pos += 1
        elif ch == "\\":
            raw_buf.append(ch)
            esc = True
            pos += 1
        elif ch == "'":
            raw_buf.append(ch)
            in_s = True
            pos += 1
        elif ch == '"':
            raw_buf.append(ch)
            in_d = True
            pos += 1
        elif ch == "&" and clause.startswith("&>>", pos):
            flush()
            tokens.append(("&>>", "&>>"))
            pos += 3
        elif ch == "&" and clause.startswith("&>", pos):
            flush()
            tokens.append(("&>", "&>"))
            pos += 2
        elif ch in ("<", ">"):
            raw_cur = "".join(raw_buf)
            if raw_cur and raw_cur == "".join(unq_buf) and raw_cur.isdigit():
                io_num = raw_cur
                raw_buf.clear()
                unq_buf.clear()
            else:
                flush()
                io_num = ""
            op = ch
            for cand in ("<<<", "<<-", "<<", "<>", "<&", ">>", ">|", ">&", "<", ">"):
                if clause.startswith(cand, pos):
                    op = cand
                    break
            pos += len(op)
            if op in (">&", "<&"):
                dup_target: list[str] = []
                while pos < n and (clause[pos].isdigit() or clause[pos] == "-"):
                    dup_target.append(clause[pos])
                    pos += 1
                tok_str = f"{io_num}{op}{''.join(dup_target)}"
                tokens.append((tok_str, tok_str))
            else:
                tok_str = f"{io_num}{op}"
                tokens.append((tok_str, tok_str))
        else:
            raw_buf.append(ch)
            unq_buf.append(ch)
            pos += 1
    flush()
    return tokens


def _tokenize_pwsh_words(clause: str) -> list[tuple[str, str]]:
    tokens: list[tuple[str, str]] = []
    raw_buf: list[str] = []
    unq_buf: list[str] = []
    in_s = False
    in_d = False

    def flush() -> None:
        if raw_buf:
            tokens.append(("".join(raw_buf), "".join(unq_buf)))
            raw_buf.clear()
            unq_buf.clear()

    n = len(clause)
    pos = 0
    while pos < n:
        ch = clause[pos]
        if in_s:
            raw_buf.append(ch)
            if ch == "'":
                if pos + 1 < n and clause[pos + 1] == "'":
                    raw_buf.append("'")
                    unq_buf.append("'")
                    pos += 2
                    continue
                in_s = False
            else:
                unq_buf.append(ch)
            pos += 1
            continue
        if in_d:
            raw_buf.append(ch)
            if ch == '"':
                in_d = False
            else:
                unq_buf.append(ch)
            pos += 1
            continue
        if ch in (" ", "\t"):
            flush()
            pos += 1
        elif ch == "'":
            raw_buf.append(ch)
            in_s = True
            pos += 1
        elif ch == '"':
            raw_buf.append(ch)
            in_d = True
            pos += 1
        else:
            raw_buf.append(ch)
            unq_buf.append(ch)
            pos += 1
    flush()
    return tokens


def _validate_run_gha_expressions(
    script: str,
    rel: Path,
    base_line: int,
    allowed_matrix_keys: set[str],
    allowed_needs_jobs: set[str],
    errors: list[str],
) -> None:
    """Validate `${{ ... }}` expressions inside `run:` blocks (only `matrix.<key>` and `needs.<job>.result`)."""
    for off, raw_l in enumerate(script.splitlines()):
        if raw_l.lstrip().startswith("#") and "${{" in raw_l:
            errors.append(
                f"{rel}:{base_line + off}: `${{{{ ... }}}}` expressions are prohibited on comment lines in `run`"
            )
    for m in GHA_EXPR_RE.finditer(script):
        expr = m.group(1).strip()
        if not SAFE_RUN_GHA_EXPR_RE.match(expr):
            errors.append(
                f"{rel}:{base_line}: disallowed inline `${{{{ {expr} }}}}` expression in `run` (pass values via `env:` and reference runtime shell variables)"
            )
        elif expr.startswith("matrix."):
            mkey = expr.split(".", 1)[1]
            if mkey not in allowed_matrix_keys:
                errors.append(
                    f"{rel}:{base_line}: inline `${{{{ {expr} }}}}` references undefined matrix key `{mkey}`"
                )
        elif expr.startswith("needs."):
            njob = expr.split(".", 2)[1]
            if njob not in allowed_needs_jobs:
                errors.append(
                    f"{rel}:{base_line}: inline `${{{{ {expr} }}}}` references undeclared `needs` job `{njob}`"
                )


def _check_allowed_shell_assignment(
    raw_assign: str,
    unq_assign: str,
    is_prefix_assign: bool,
    cmd_sub_map: dict[str, str],
    rel: Path,
    base_line: int,
    errors: list[str],
) -> None:
    eq_idx = unq_assign.find("=")
    if eq_idx != -1 and unq_assign[:eq_idx].endswith("+"):
        errors.append(
            f"{rel}:{base_line}: `+=` shell variable append is prohibited in `run`: {raw_assign}"
        )
        return
    var_name = unq_assign[:eq_idx] if eq_idx != -1 else unq_assign
    if var_name not in ALLOWED_SHELL_ASSIGN_VARS:
        errors.append(
            f"{rel}:{base_line}: shell variable `{var_name}` is not in `ALLOWED_SHELL_ASSIGN_VARS`: {raw_assign}"
        )
        return
    if eq_idx != -1:
        raw_rhs = raw_assign.split("=", 1)[1] if "=" in raw_assign else ""
        norm_raw_rhs = CMD_SUB_MARKER_RE.sub("__CMD_SUB__", raw_rhs)
        unq_rhs = unq_assign[eq_idx + 1 :]
        norm_rhs = unq_rhs.replace("\\", "/")
        rhs_lc = raw_rhs.lower()
        if "__PROC_SUB__" in raw_rhs:
            errors.append(
                f"{rel}:{base_line}: process substitution in assignment to `{var_name}` is prohibited: {raw_assign}"
            )
            return
        sub_markers = CMD_SUB_MARKER_RE.findall(raw_rhs)
        if sub_markers or "__CMD_SUB__" in norm_raw_rhs:
            if var_name not in CMD_SUB_ASSIGNABLE_VARS:
                errors.append(
                    f"{rel}:{base_line}: command substitution in assignment to `{var_name}` is prohibited: {raw_assign}"
                )
                return
            allowed_subs_for_var = ALLOWED_VAR_CMD_SUB_MAP.get(var_name, frozenset())
            for sm in sub_markers:
                actual_sub = cmd_sub_map.get(sm, "")
                if actual_sub not in allowed_subs_for_var:
                    errors.append(
                        f"{rel}:{base_line}: variable `{var_name}` cannot be assigned command substitution `$({actual_sub})`"
                    )
                    return
        if var_name in EXACT_SHELL_VAR_RHS_ALLOWLIST:
            if norm_raw_rhs not in EXACT_SHELL_VAR_RHS_ALLOWLIST[var_name]:
                errors.append(
                    f"{rel}:{base_line}: shell variable `{var_name}` assignment `{norm_raw_rhs}` is not in reviewed allowlist {sorted(EXACT_SHELL_VAR_RHS_ALLOWLIST[var_name])}"
                )
                return
        if (
            ".." in norm_rhs.split("/")
            or norm_rhs.startswith(("/", "~", ".cargo", "scripts", ".github", "config"))
            or "$home" in rhs_lc
            or "$userprofile" in rhs_lc
            or "$github_workspace" in rhs_lc
            or ".cargo" in rhs_lc
        ):
            errors.append(
                f"{rel}:{base_line}: shell variable `{var_name}` value `{raw_rhs}` touches a protected or disallowed path"
            )
            return
    if var_name == "RUSTFLAGS":
        raw_rhs = raw_assign.split("=", 1)[1] if "=" in raw_assign else ""
        unq_rhs = unq_assign[eq_idx + 1 :] if eq_idx != -1 else ""
        if (
            not is_prefix_assign
            or eq_idx == -1
            or "$" in raw_rhs
            or "`" in raw_rhs
            or unq_rhs not in ALLOWED_RUSTFLAGS_VALUES
        ):
            errors.append(
                f"{rel}:{base_line}: `RUSTFLAGS` assignment in `run` is only permitted as a static allowlisted prefix (`{sorted(ALLOWED_RUSTFLAGS_VALUES)}`): {raw_assign}"
            )


def _validate_tool_command_and_args(
    base_lc: str,
    rest_words: list[tuple[str, str]],
    has_governed_rust: bool,
    in_ts_dir: bool,
    at_repo_root: bool,
    has_dynamic_cd: bool,
    effective_env: dict[str, str],
    rel: Path,
    base_line: int,
    clause: str,
    errors: list[str],
) -> None:
    if base_lc in RUST_DEPENDENT_COMMANDS or base_lc in (
        "make",
        "gmake",
        "mingw32-make",
        "cc",
    ):
        if not has_governed_rust:
            errors.append(
                f"{rel}:{base_line}: `{base_lc}` executes before governed Rust toolchain setup in job: {clause}"
            )

    if base_lc in ("make", "gmake", "mingw32-make"):
        if not at_repo_root or has_dynamic_cd:
            errors.append(
                f"{rel}:{base_line}: `make` must execute from the repository root working directory without preceding `cd`: {clause}"
            )
            return
        if (
            len(rest_words) != 1
            or "$" in rest_words[0][0]
            or "`" in rest_words[0][0]
            or rest_words[0][1] not in ALLOWED_CI_MAKE_TARGETS
        ):
            errors.append(
                f"{rel}:{base_line}: `make` in `run` is restricted to reviewed root Makefile targets {sorted(ALLOWED_CI_MAKE_TARGETS)}: {clause}"
            )
        return

    if base_lc == "rustc":
        if (
            len(rest_words) != 1
            or "$" in rest_words[0][0]
            or "`" in rest_words[0][0]
            or rest_words[0][1] not in ("--version", "-vV")
        ):
            errors.append(
                f"{rel}:{base_line}: direct `rustc` in `run` is only permitted for `--version` or `-vV`: {clause}"
            )
        return

    if base_lc == "cargo":
        if not rest_words:
            errors.append(
                f"{rel}:{base_line}: `cargo` requires an explicit allowlisted subcommand: {clause}"
            )
            return
        sub_raw, sub_unq = rest_words[0]
        if "$" in sub_raw or "`" in sub_raw or sub_unq not in ALLOWED_CARGO_FIRST_ARGS:
            errors.append(
                f"{rel}:{base_line}: `cargo` first argument must be in {sorted(ALLOWED_CARGO_FIRST_ARGS)} (global options before subcommand are refused), got {sub_raw!r}: {clause}"
            )
            return
        if sub_unq in ("--version", "-V"):
            if len(rest_words) != 1:
                errors.append(
                    f"{rel}:{base_line}: `cargo {sub_unq}` does not accept additional arguments: {clause}"
                )
            return
        for rw, uw in rest_words[1:]:
            if "__CMD_SUB" in rw or "__PROC_SUB__" in rw or "`" in rw:
                errors.append(
                    f"{rel}:{base_line}: command/process substitution `{rw}` is prohibited in `cargo`: {clause}"
                )
                return

        tail_raw = [rw for rw, _ in rest_words[1:]]
        if sub_unq == "audit":
            if tail_raw:
                errors.append(
                    f"{rel}:{base_line}: `cargo audit` does not permit extra arguments or `--ignore` exclusions: {clause}"
                )
            return
        if sub_unq == "package":
            if tail_raw != ["--workspace"]:
                errors.append(
                    f"{rel}:{base_line}: `cargo package` is restricted to `cargo package --workspace` (`--no-verify` is prohibited): {clause}"
                )
            return
        if sub_unq == "deny":
            if tail_raw not in (["check", "advisories"], ["check", "licenses"]):
                errors.append(
                    f"{rel}:{base_line}: `cargo deny` is restricted to `cargo deny check advisories|licenses`: {clause}"
                )
            return
        if sub_unq == "clippy":
            if tail_raw != [
                "--workspace",
                "--all-targets",
                "--all-features",
                "--",
                "-D",
                "warnings",
            ]:
                errors.append(
                    f"{rel}:{base_line}: `cargo clippy` is restricted to `cargo clippy --workspace --all-targets --all-features -- -D warnings`: {clause}"
                )
            return
        if sub_unq in ("build", "check", "test", "zigbuild"):
            allowed_standalone = {
                "--workspace",
                "--all-targets",
                "--all-features",
                "--no-default-features",
            }
            if sub_unq in ("build", "zigbuild"):
                allowed_standalone.add("--release")
            allowed_crates = {
                "ipcprims",
                "ipcprims-ffi",
                "ipcprims-frame",
                "ipcprims-napi",
                "ipcprims-peer",
                "ipcprims-schema",
                "ipcprims-transport",
            }
            allowed_features = {
                "async",
                "cli",
                "async,schema",
                "peer,schema,async",
            }
            k = 1
            while k < len(rest_words):
                rw, uw = rest_words[k]
                if "$" not in rw and uw in allowed_standalone:
                    k += 1
                    continue
                if (
                    "$" not in rw
                    and uw in ("-p", "--exclude")
                    and k + 1 < len(rest_words)
                ):
                    cr_rw, cr_uw = rest_words[k + 1]
                    if "$" not in cr_rw and cr_uw in allowed_crates:
                        k += 2
                        continue
                if "$" not in rw and uw == "--features" and k + 1 < len(rest_words):
                    ft_rw, ft_uw = rest_words[k + 1]
                    if "$" not in ft_rw and ft_uw in allowed_features:
                        k += 2
                        continue
                if "$" not in rw and uw == "--target" and k + 1 < len(rest_words):
                    tg_rw, tg_uw = rest_words[k + 1]
                    if (
                        tg_rw in ('"$target"', '"${target}.${glibc}"', "GHA_EXPR_VAL")
                        or MATRIX_EXPR_RE.match(tg_rw)
                        or (
                            "$" not in tg_rw and SETUP_RUST_TARGET_TOKEN_RE.match(tg_uw)
                        )
                    ):
                        k += 2
                        continue
                errors.append(
                    f"{rel}:{base_line}: unreviewed option or operand `{rw}` on `cargo {sub_unq}` (no `--no-run`, `--`, or custom filters permitted): {clause}"
                )
                return
            return
        if sub_unq == "install":
            has_locked = False
            ver_raw: str | None = None
            crate_names: list[str] = []
            i = 1
            while i < len(rest_words):
                rw, uw = rest_words[i]
                if uw == "--locked":
                    has_locked = True
                elif uw == "--force":
                    pass
                elif uw == "--version":
                    if i + 1 < len(rest_words):
                        ver_raw = rest_words[i + 1][0]
                        i += 1
                    else:
                        ver_raw = ""
                elif uw.startswith("--version="):
                    ver_raw = rw.split("=", 1)[1]
                elif uw.startswith("-"):
                    errors.append(
                        f"{rel}:{base_line}: unsupported `cargo install` option `{rw}` (only `--locked`, `--force`, and `--version` are permitted): {clause}"
                    )
                    return
                else:
                    if (
                        "@" in uw
                        or "/" in uw
                        or "\\" in uw
                        or "$" in rw
                        or uw not in ALLOWED_CARGO_INSTALL_CRATES
                    ):
                        errors.append(
                            f"{rel}:{base_line}: `cargo install` crate argument `{rw}` must be a reviewed bare crate in {sorted(ALLOWED_CARGO_INSTALL_CRATES)} with `--version X.Y.Z`: {clause}"
                        )
                        return
                    crate_names.append(uw)
                i += 1
            resolved_ver = (
                _resolve_version_token(ver_raw, effective_env)
                if ver_raw is not None
                else None
            )
            if (
                not crate_names
                or not has_locked
                or resolved_ver is None
                or not SEMVER_RE.match(resolved_ver)
            ):
                errors.append(
                    f"{rel}:{base_line}: `cargo install` requires `--locked`, bare crate name, and exact X.Y.Z `--version` (resolved={resolved_ver!r}): {clause}"
                )
        return

    if base_lc in ("rustdoc", "rustfmt", "clippy-driver"):
        errors.append(
            f"{rel}:{base_line}: direct `{base_lc}` invocation is not permitted in workflow `run` steps: {clause}"
        )
        return

    if base_lc == "go":
        if (
            not rest_words
            or "$" in rest_words[0][0]
            or rest_words[0][1] not in ALLOWED_GO_SUBCOMMANDS
        ):
            errors.append(
                f"{rel}:{base_line}: `go` first argument must be in {sorted(ALLOWED_GO_SUBCOMMANDS)} (`go env -w` and leading global options are refused): {clause}"
            )
            return
        sub_unq = rest_words[0][1]
        if sub_unq in ("build", "test"):
            for rw, uw in rest_words[1:]:
                if "$" in rw or "`" in rw or uw not in ("./...", "-v", "-count=1"):
                    errors.append(
                        f"{rel}:{base_line}: unsupported `go {sub_unq}` argument `{rw}`: {clause}"
                    )
                    return
            return
        if sub_unq == "install":
            pkg_args: list[str] = []
            for rw, uw in rest_words[1:]:
                if "__CMD_SUB" in rw or "__PROC_SUB__" in rw or "`" in rw:
                    errors.append(
                        f"{rel}:{base_line}: command/process substitution `{rw}` is prohibited in `go install`: {clause}"
                    )
                    return
                if uw.startswith("-"):
                    errors.append(
                        f"{rel}:{base_line}: unsupported `go install` flag `{rw}`: {clause}"
                    )
                    return
                pkg_args.append(rw)
            if not pkg_args:
                errors.append(
                    f"{rel}:{base_line}: `go install` requires an explicit `<module>@vX.Y.Z` argument: {clause}"
                )
                return
            for rw in pkg_args:
                stripped = rw.strip("'\"")
                if stripped.count("@") != 1:
                    errors.append(
                        f"{rel}:{base_line}: `go install` package `{rw}` must specify exact `<module>@vX.Y.Z`: {clause}"
                    )
                    return
                mod_part, ver_part = stripped.split("@", 1)
                if (
                    "$" in mod_part
                    or not GO_MOD_PATH_RE.match(mod_part)
                    or mod_part not in ALLOWED_GO_INSTALL_MODULES
                ):
                    errors.append(
                        f"{rel}:{base_line}: `go install` module path `{mod_part}` must be in {sorted(ALLOWED_GO_INSTALL_MODULES)} without expansions: {clause}"
                    )
                    return
                resolved_ver = _resolve_version_token(ver_part, effective_env)
                if resolved_ver is None or not V_SEMVER_RE.match(resolved_ver):
                    errors.append(
                        f"{rel}:{base_line}: `go install` version `{ver_part}` must resolve to exact `vX.Y.Z` semver (resolved={resolved_ver!r}): {clause}"
                    )
                    return
        return

    if base_lc == "npx":
        if not in_ts_dir or has_dynamic_cd:
            errors.append(
                f"{rel}:{base_line}: `npx` is only permitted inside `bindings/typescript`: {clause}"
            )
            return
        if (
            len(rest_words) < 2
            or rest_words[0][1] != "napi"
            or any(
                "$" in rw or "`" in rw or "__CMD_SUB" in rw or "__PROC_SUB__" in rw
                for rw, _ in rest_words
            )
        ):
            errors.append(
                f"{rel}:{base_line}: `npx` in `run` is only permitted as static `npx napi ...`: {clause}"
            )
            return
        if not has_governed_rust:
            errors.append(
                f"{rel}:{base_line}: `npx napi` native build command executes before governed Rust toolchain setup: {clause}"
            )
            return
        unq_args = [uw for _, uw in rest_words[1:]]
        if unq_args == ["create-npm-dir", "-t", "."]:
            return
        if unq_args[0] != "build":
            errors.append(
                f"{rel}:{base_line}: unsupported `npx napi` subcommand `{unq_args[0]}`: {clause}"
            )
            return
        j = 1
        while j < len(unq_args):
            tok = unq_args[j]
            if tok in ("--release", "--platform", "--strip", "--zig"):
                j += 1
            elif (
                tok == "--cargo-cwd"
                and j + 1 < len(unq_args)
                and unq_args[j + 1] == "."
            ):
                j += 2
            elif tok == "--js" and j + 1 < len(unq_args) and unq_args[j + 1] == "false":
                j += 2
            elif (
                tok == "--target"
                and j + 1 < len(unq_args)
                and unq_args[j + 1]
                in ("x86_64-unknown-linux-gnu", "x86_64-unknown-linux-musl")
            ):
                j += 2
            elif (
                tok == "--zig-abi-suffix"
                and j + 1 < len(unq_args)
                and unq_args[j + 1] == "2.17"
            ):
                j += 2
            else:
                errors.append(
                    f"{rel}:{base_line}: unsupported `npx napi build` option `{tok}` (options like `--cargo-flags` or `--pipe` are refused): {clause}"
                )
                return
        return

    if base_lc == "npm":
        targets_ts = in_ts_dir
        clean_words: list[tuple[str, str]] = []
        for rw, uw in rest_words:
            if "__CMD_SUB" in rw or "__PROC_SUB__" in rw or "`" in rw:
                errors.append(
                    f"{rel}:{base_line}: command/process substitution `{rw}` is prohibited in `npm`: {clause}"
                )
                return
            if rw == "2>&1":
                continue
            if SHELL_REDIR_TOKEN_RE.match(rw) or uw in SHELL_REDIR_OP_ONLY:
                errors.append(
                    f"{rel}:{base_line}: redirection `{rw}` is prohibited on `npm`: {clause}"
                )
                return
            clean_words.append((rw, uw))

        if (
            not clean_words
            or "$" in clean_words[0][0]
            or clean_words[0][1] not in ALLOWED_NPM_SUBCOMMANDS
        ):
            got_sub = clean_words[0][1] if clean_words else None
            errors.append(
                f"{rel}:{base_line}: `npm` subcommand must be in {sorted(ALLOWED_NPM_SUBCOMMANDS)}, got {got_sub!r}: {clause}"
            )
            return

        sub_unq = clean_words[0][1]
        tail_words = clean_words[1:]
        tail_unq = [uw for _, uw in tail_words]
        tail_raw = [rw for rw, _ in tail_words]

        if sub_unq in ("--version", "-v"):
            if tail_words:
                errors.append(
                    f"{rel}:{base_line}: `npm {sub_unq}` must be standalone without extra flags or arguments: {clause}"
                )
            return

        if any(uw in ("--version", "-v", "--help", "-h") for uw in tail_unq):
            errors.append(
                f"{rel}:{base_line}: version/help query flag on `npm {sub_unq}` is prohibited (suppresses subcommand execution): {clause}"
            )
            return

        is_global = any(uw in ("-g", "--global") for uw in tail_unq)
        if is_global:
            if sub_unq not in ("install", "i"):
                errors.append(
                    f"{rel}:{base_line}: global `npm` flag is only permitted on `npm install -g <pkg>@X.Y.Z`: {clause}"
                )
                return
            pkg_args: list[str] = []
            for rw, uw in tail_words:
                if uw in ("-g", "--global"):
                    if "$" in rw:
                        errors.append(
                            f"{rel}:{base_line}: dynamic option `{rw}` is prohibited on `npm install`: {clause}"
                        )
                        return
                elif uw.startswith("-"):
                    errors.append(
                        f"{rel}:{base_line}: option `{rw}` is prohibited on global `npm install` (only `-g`/`--global` is permitted): {clause}"
                    )
                    return
                else:
                    pkg_args.append(rw)
            if not pkg_args:
                errors.append(
                    f"{rel}:{base_line}: global `npm install` requires explicit `<pkg>@X.Y.Z`: {clause}"
                )
                return
            for rw in pkg_args:
                stripped = rw.strip("'\"")
                at_pos = stripped.rfind("@")
                if at_pos <= 0:
                    errors.append(
                        f"{rel}:{base_line}: global `npm install` package `{rw}` must specify exact `@X.Y.Z`: {clause}"
                    )
                    return
                pkg_name = stripped[:at_pos]
                ver_part = stripped[at_pos + 1 :]
                if (
                    "$" in pkg_name
                    or not NPM_PKG_NAME_RE.match(pkg_name)
                    or pkg_name not in ALLOWED_GLOBAL_NPM_PACKAGES
                ):
                    errors.append(
                        f"{rel}:{base_line}: global `npm install` package name `{pkg_name}` must be in {sorted(ALLOWED_GLOBAL_NPM_PACKAGES)}: {clause}"
                    )
                    return
                resolved_ver = _resolve_version_token(ver_part, effective_env)
                if resolved_ver is None or not SEMVER_RE.match(resolved_ver):
                    errors.append(
                        f"{rel}:{base_line}: global `npm install` version `{ver_part}` must be exact `X.Y.Z` semver: {clause}"
                    )
                    return
            return

        if sub_unq in ("install", "i", "ci"):
            if not in_ts_dir or has_dynamic_cd:
                errors.append(
                    f"{rel}:{base_line}: local `npm {sub_unq}` is only permitted inside `bindings/typescript`: {clause}"
                )
                return
            if tail_raw not in ([], ["--omit=optional"]):
                errors.append(
                    f"{rel}:{base_line}: local `npm {sub_unq}` only permits optional `--omit=optional` (no positional args or `--dry-run`): {clause}"
                )
                return
        elif sub_unq in ("test", "t", "tst", "pack"):
            if not in_ts_dir or has_dynamic_cd:
                errors.append(
                    f"{rel}:{base_line}: local `npm {sub_unq}` is only permitted inside `bindings/typescript`: {clause}"
                )
                return
            if tail_words:
                errors.append(
                    f"{rel}:{base_line}: `npm {sub_unq}` does not accept extra flags or positional arguments: {clause}"
                )
                return
        elif sub_unq == "publish":
            if not (in_ts_dir or has_dynamic_cd) or tail_raw not in (
                ["--access", "public"],
                ["--access", "public", "--dry-run"],
            ):
                errors.append(
                    f"{rel}:{base_line}: `npm publish` is restricted to `--access public [--dry-run]` inside `bindings/typescript` or reviewed `npm-packages/*/`: {clause}"
                )
                return
        elif sub_unq in ("run", "run-script"):
            if not in_ts_dir or has_dynamic_cd:
                errors.append(
                    f"{rel}:{base_line}: `npm {sub_unq}` is only permitted inside `bindings/typescript`: {clause}"
                )
                return
            if (
                len(tail_words) != 1
                or "$" in tail_words[0][0]
                or tail_words[0][1] not in ALLOWED_TS_PACKAGE_SCRIPTS
            ):
                errors.append(
                    f"{rel}:{base_line}: `npm {sub_unq}` must take one reviewed script in {sorted(ALLOWED_TS_PACKAGE_SCRIPTS.keys())} without extra options: {clause}"
                )
                return
        elif sub_unq == "view":
            if tail_raw != ['"@3leaps/ipcprims@${VERSION}"', "version"]:
                errors.append(
                    f'{rel}:{base_line}: `npm view` is restricted to `"@3leaps/ipcprims@${{VERSION}}" version`: {clause}'
                )
                return

        if (
            targets_ts
            and sub_unq in ("test", "t", "tst", "run", "run-script", "pack", "publish")
            and not has_governed_rust
        ):
            errors.append(
                f"{rel}:{base_line}: TypeScript native build/test (`npm {sub_unq}`) executes before governed Rust toolchain setup: {clause}"
            )
        return

    raw_args = [rw for rw, _ in rest_words]
    if base_lc == "echo":
        for rw, uw in rest_words:
            if (
                rw in (">&2", "2>&1")
                or uw in (">", ">>")
                or rw in ALLOWED_OUTPUT_REDIR_RAW_TARGETS
            ):
                continue
            if not (rw.startswith(('"', "'")) and rw.endswith(('"', "'"))) and any(
                g in uw for g in ("*", "?", "[")
            ):
                errors.append(
                    f"{rel}:{base_line}: unquoted globbing in `echo` arguments is prohibited in `run`: {clause}"
                )
                return
        return

    if base_lc == "cat":
        if raw_args not in (["VERSION"], [">", "bundle/MANIFEST.json"]):
            errors.append(
                f"{rel}:{base_line}: `cat` in `run` is restricted to `cat VERSION` or `cat > bundle/MANIFEST.json`: {clause}"
            )
        return

    if base_lc == "head":
        if raw_args != ["-n", "1"]:
            errors.append(
                f"{rel}:{base_line}: `head` in `run` is restricted to `head -n 1`: {clause}"
            )
        return

    if base_lc == "ls":
        if raw_args not in (
            ["-A", "npm-packages", "2>/dev/null"],
            ["-A", "npm-packages", "2>", "/dev/null"],
            ["-la", "bindings/go/ipcprims/lib-shared/*/"],
            ["-la", "bindings/go/ipcprims/lib/*/"],
            ["-la", "npm-packages/"],
            ["-la", "release/"],
        ):
            errors.append(
                f"{rel}:{base_line}: `ls` in `run` is restricted to reviewed staging directory listings: {clause}"
            )
        return

    if base_lc == "basename":
        if raw_args not in (['"$dir"'], ['"$f"']):
            errors.append(
                f'{rel}:{base_line}: `basename` in `run` is restricted to `basename "$dir"` or `basename "$f"`: {clause}'
            )
        return

    if base_lc == "grep":
        if raw_args != [
            "-q",
            '"cannot publish over the previously published versions"',
            "<<<",
            '"$out"',
        ]:
            errors.append(
                f"{rel}:{base_line}: unreviewed `grep` invocation in `run`: {clause}"
            )
        return

    if base_lc == "jq":
        if raw_args != [
            "-r",
            "--arg",
            "sha",
            '"$head_sha"',
            "'.[] | select(.headSha == $sha) | .databaseId'",
        ]:
            errors.append(
                f"{rel}:{base_line}: unreviewed `jq` invocation in `run`: {clause}"
            )
        return

    if base_lc == "sleep":
        if raw_args not in (["0"], ["10"]):
            errors.append(
                f"{rel}:{base_line}: `sleep` in `run` is restricted to `sleep 10` or `sleep $((attempt * attempt))`: {clause}"
            )
        return

    if base_lc in ("break", "continue", "true"):
        if raw_args:
            errors.append(
                f"{rel}:{base_line}: `{base_lc}` does not accept arguments in `run`: {clause}"
            )
        return

    if base_lc in ("exit", "return"):
        if raw_args not in (["0"], ["1"]):
            errors.append(
                f"{rel}:{base_line}: `{base_lc}` in `run` is restricted to status `0` or `1`: {clause}"
            )
        return

    errors.append(
        f"{rel}:{base_line}: command `{base_lc}` lacks an explicit argument contract in `_validate_tool_command_and_args`: {clause}"
    )


def _has_clean_path_segments(path_after_vars: str) -> bool:
    trimmed = path_after_vars.rstrip("/")
    if not trimmed:
        return False
    for seg in trimmed.split("/"):
        if not seg or not SAFE_PATH_SEGMENT_RE.match(seg):
            return False
    return True


def _is_allowed_cp_mv_dest(raw_dest: str, unq_dest: str) -> bool:
    if "__CMD_SUB" in raw_dest or "__PROC_SUB__" in raw_dest or "`" in raw_dest:
        return False
    norm = unq_dest.replace("\\", "/")
    if norm.startswith(("/", "~")) or ".." in norm.split("/"):
        return False
    raw_no_gha = GHA_EXPR_RE.sub("GHA", raw_dest)
    if "$" in raw_no_gha:
        if not (raw_dest.startswith('"') and raw_dest.endswith('"')):
            return False
        for m_var in ALL_SHELL_DOLLAR_RE.finditer(raw_no_gha):
            if m_var.group(0) not in ("${platform}", "$platform", "${plat}", "${base}"):
                return False
    if not norm.startswith(ALLOWED_CP_MV_DEST_PREFIXES):
        return False
    seg_probe = GHA_EXPR_RE.sub("SLUG", norm)
    for v_tok in ("${platform}", "$platform", "${plat}", "${base}"):
        seg_probe = seg_probe.replace(v_tok, "SLUG")
    return _has_clean_path_segments(seg_probe)


def _check_delegated_script_call(
    script_arg_unq: str,
    extra_args: list[tuple[str, str]],
    has_governed_rust: bool,
    cur_workdir: str,
    has_dynamic_cd: bool,
    rel: Path,
    base_line: int,
    clause: str,
    errors: list[str],
) -> None:
    if cur_workdir != "." or has_dynamic_cd:
        errors.append(
            f"{rel}:{base_line}: delegated script `{script_arg_unq}` must execute from the repository root working directory (got `{cur_workdir}`): {clause}"
        )
        return
    norm_script = (
        script_arg_unq[2:] if script_arg_unq.startswith("./") else script_arg_unq
    )
    if norm_script not in REVIEWED_DELEGATED_SCRIPTS:
        errors.append(
            f"{rel}:{base_line}: delegated script `{script_arg_unq}` is not in `REVIEWED_DELEGATED_SCRIPTS` {sorted(REVIEWED_DELEGATED_SCRIPTS.keys())}: {clause}"
        )
        return
    if not (ROOT / norm_script).is_file():
        errors.append(
            f"{rel}:{base_line}: delegated script `{norm_script}` does not exist on disk: {clause}"
        )
        return
    if REVIEWED_DELEGATED_SCRIPTS[norm_script] and not has_governed_rust:
        errors.append(
            f"{rel}:{base_line}: delegated script `{norm_script}` requires preceding governed Rust toolchain setup: {clause}"
        )
        return
    if norm_script == "scripts/check-ci-pins.py":
        if [uw for _, uw in extra_args] != ["check"]:
            errors.append(
                f"{rel}:{base_line}: `scripts/check-ci-pins.py` in CI must be invoked with exact argument `check`: {clause}"
            )
    elif norm_script == "scripts/strip-ffi-bitcode.sh":
        if not extra_args:
            errors.append(
                f"{rel}:{base_line}: `scripts/strip-ffi-bitcode.sh` requires explicit archive path arguments: {clause}"
            )
            return
        for rw, uw in extra_args:
            if (
                "__CMD_SUB" in rw
                or "__PROC_SUB__" in rw
                or "$" in rw
                or not uw.startswith("dist/ffi/")
                or not uw.endswith("/libipcprims_ffi.a")
                or not _has_clean_path_segments(uw)
            ):
                errors.append(
                    f"{rel}:{base_line}: `scripts/strip-ffi-bitcode.sh` argument `{rw}` must be a static `dist/ffi/*/libipcprims_ffi.a` path: {clause}"
                )
                return
    elif extra_args:
        errors.append(
            f"{rel}:{base_line}: delegated script `{norm_script}` does not accept extra arguments in `run`: {clause}"
        )


def _check_output_redirections(
    words: list[tuple[str, str]],
    rel: Path,
    base_line: int,
    clause: str,
    errors: list[str],
) -> None:
    stripped_raw = [rw for rw, _ in words]
    while stripped_raw and stripped_raw[0] in ("then", "else", "elif"):
        stripped_raw.pop(0)
    i = 0
    while i < len(words):
        rw, uw = words[i]
        if rw in (">&2", "2>&1"):
            i += 1
            continue
        if uw == "2>":
            target_rw = words[i + 1][0] if i + 1 < len(words) else ""
            if target_rw != "/dev/null":
                errors.append(
                    f"{rel}:{base_line}: stderr redirection `2> {target_rw}` is only permitted to `/dev/null`: {clause}"
                )
            i += 2
            continue
        if uw == "<<<":
            target_rw = words[i + 1][0] if i + 1 < len(words) else ""
            if target_rw != '"$out"':
                errors.append(
                    f'{rel}:{base_line}: here-string `<<< {target_rw}` is only permitted as `<<< "$out"`: {clause}'
                )
            i += 2
            continue
        if uw in (">", ">>"):
            target_rw = words[i + 1][0] if i + 1 < len(words) else ""
            if target_rw not in ALLOWED_OUTPUT_REDIR_RAW_TARGETS:
                errors.append(
                    f"{rel}:{base_line}: output redirection `{uw} {target_rw}` is not in `ALLOWED_OUTPUT_REDIR_RAW_TARGETS`: {clause}"
                )
            elif tuple(stripped_raw) not in ALLOWED_EXACT_OUTPUT_REDIR_CLAUSES:
                errors.append(
                    f"{rel}:{base_line}: unreviewed producer or content for output redirection `{uw} {target_rw}`: {clause}"
                )
            i += 2
            continue
        if SHELL_REDIR_TOKEN_RE.match(rw) or uw in SHELL_REDIR_OP_ONLY:
            errors.append(
                f"{rel}:{base_line}: redirection `{rw}` is not permitted in `run`: {clause}"
            )
            i += 2 if uw in SHELL_REDIR_OP_ONLY else 1
            continue
        i += 1


def _check_physical_line_quotes(
    raw_l: str, effective_shell: str, rel: Path, line_no: int, errors: list[str]
) -> None:
    if effective_shell == "pwsh":
        if "<#" in raw_l or "#>" in raw_l:
            errors.append(
                f"{rel}:{line_no}: PowerShell `<# ... #>` block comments are prohibited in `run`"
            )
            return
        if raw_l.lstrip(" \t").startswith("#"):
            return
        if "`" in raw_l:
            errors.append(
                f"{rel}:{line_no}: PowerShell backtick escape / line continuation is prohibited in `run`"
            )
            return
        in_s = False
        in_d = False
        i = 0
        n = len(raw_l)
        while i < n:
            ch = raw_l[i]
            if in_s:
                if ch == "'":
                    if i + 1 < n and raw_l[i + 1] == "'":
                        i += 2
                        continue
                    in_s = False
            elif in_d:
                if ch == '"':
                    in_d = False
            else:
                if ch == "#":
                    errors.append(
                        f"{rel}:{line_no}: inline `#` comment or unquoted `#` is prohibited in PowerShell `run`; place comments on standalone `#` lines"
                    )
                elif ch == "'":
                    in_s = True
                elif ch == '"':
                    in_d = True
            i += 1
        if in_s or in_d:
            errors.append(
                f"{rel}:{line_no}: multiline quoted string spanning physical lines is prohibited in PowerShell `run`"
            )
        return

    if raw_l.lstrip(" \t").startswith("#"):
        return
    in_s = False
    in_d = False
    esc = False
    param_depth = 0
    prev_dollar = False
    for ch in raw_l:
        if esc:
            esc = False
            prev_dollar = False
            continue
        if in_s:
            if ch == "'":
                in_s = False
            prev_dollar = False
        elif in_d:
            if ch == "\\":
                esc = True
                prev_dollar = False
            elif ch == '"':
                in_d = False
                prev_dollar = False
            else:
                if prev_dollar and ch == "{":
                    param_depth += 1
                elif ch == "}" and param_depth > 0:
                    param_depth -= 1
                prev_dollar = ch == "$"
        else:
            if prev_dollar and ch == "{":
                param_depth += 1
                prev_dollar = False
                continue
            if ch == "}" and param_depth > 0:
                param_depth -= 1
                prev_dollar = False
                continue
            prev_dollar = ch == "$"
            if ch == "#" and param_depth == 0:
                errors.append(
                    f"{rel}:{line_no}: inline `#` comment or unquoted `#` is prohibited in `run`; place comments on standalone `#` lines"
                )
            elif ch == "\\":
                esc = True
            elif ch == "'":
                in_s = True
            elif ch == '"':
                in_d = True
    if in_s or in_d:
        errors.append(
            f"{rel}:{line_no}: multiline quoted string spanning physical lines is prohibited in `run`"
        )


def _lex_and_join_logical_lines(
    lines_without_heredocs: list[str],
    effective_shell: str,
    rel: Path,
    base_line: int,
    errors: list[str],
) -> str:
    if effective_shell == "pwsh":
        pw_lines: list[str] = []
        for l_raw in lines_without_heredocs:
            if l_raw.lstrip(" \t").startswith("#"):
                continue
            pw_lines.append(l_raw)
        return "\n".join(pw_lines)

    stream = "\n".join(lines_without_heredocs)
    out: list[str] = []
    in_s = False
    in_d = False
    in_comment = False
    esc = False
    at_line_only_ws = True
    just_continued = False
    param_depth = 0
    prev_dollar = False
    for ch in stream:
        if in_comment:
            if ch == "\n":
                out.append("\n")
                in_comment = False
                at_line_only_ws = True
            continue
        if in_s:
            out.append(ch)
            if ch == "'":
                in_s = False
            at_line_only_ws = False
            prev_dollar = False
            continue
        if in_d:
            if esc:
                if ch == "\n":
                    errors.append(
                        f"{rel}:{base_line}: line continuation inside double quotes is prohibited in `run`"
                    )
                else:
                    out.append("\\")
                    out.append(ch)
                esc = False
                prev_dollar = False
                continue
            if ch == "\\":
                esc = True
                prev_dollar = False
                continue
            out.append(ch)
            if ch == '"':
                in_d = False
                prev_dollar = False
            else:
                if prev_dollar and ch == "{":
                    param_depth += 1
                elif ch == "}" and param_depth > 0:
                    param_depth -= 1
                prev_dollar = ch == "$"
            at_line_only_ws = False
            continue
        if esc:
            if ch == "\n":
                just_continued = True
                at_line_only_ws = False
            elif ch in ("(", ")", ";"):
                out.append("\\")
                out.append(ch)
                at_line_only_ws = False
                just_continued = False
            else:
                errors.append(
                    f"{rel}:{base_line}: unreviewed unquoted backslash escape `\\{ch}` is prohibited in `run`"
                )
                out.append("\\")
                out.append(ch)
                at_line_only_ws = False
                just_continued = False
            esc = False
            prev_dollar = False
            continue
        if just_continued:
            if ch in (" ", "\t"):
                out.append(ch)
                continue
            if ch == "\n":
                errors.append(
                    f"{rel}:{base_line}: line continuation followed by blank line is prohibited in `run`"
                )
                out.append("\n")
                at_line_only_ws = True
                just_continued = False
                prev_dollar = False
                continue
            if ch == "#":
                errors.append(
                    f"{rel}:{base_line}: line continuation followed by `#` on next line is prohibited in `run`"
                )
                out.append("#")
                at_line_only_ws = False
                just_continued = False
                prev_dollar = False
                continue
            if ch == "\\":
                errors.append(
                    f"{rel}:{base_line}: empty line continuation is prohibited in `run`"
                )
                just_continued = False
                esc = True
                prev_dollar = False
                continue
            just_continued = False
        if ch == "\\":
            esc = True
            at_line_only_ws = False
            prev_dollar = False
            continue
        if ch == "'":
            in_s = True
            out.append(ch)
            at_line_only_ws = False
            prev_dollar = False
        elif ch == '"':
            in_d = True
            out.append(ch)
            at_line_only_ws = False
            prev_dollar = False
        elif ch == "#":
            prev_dollar = False
            if at_line_only_ws:
                in_comment = True
            else:
                if param_depth == 0:
                    errors.append(
                        f"{rel}:{base_line}: inline `#` comment or unquoted `#` is prohibited in `run`; place comments on standalone `#` lines"
                    )
                out.append("#")
                at_line_only_ws = False
        elif ch == "\n":
            out.append("\n")
            at_line_only_ws = True
            prev_dollar = False
            param_depth = 0
        elif ch in (" ", "\t"):
            out.append(ch)
            prev_dollar = False
        else:
            if prev_dollar and ch == "{":
                param_depth += 1
                prev_dollar = False
            elif ch == "}" and param_depth > 0:
                param_depth -= 1
                prev_dollar = False
            else:
                prev_dollar = ch == "$"
            out.append(ch)
            at_line_only_ws = False
    if esc:
        errors.append(
            f"{rel}:{base_line}: trailing unescaped backslash at end of `run` script is prohibited"
        )
        out.append("\\")
    return "".join(out)


def _check_general_run_script(
    script: str,
    effective_shell: str,
    has_governed_rust: bool,
    step_workdir: str,
    effective_env: dict[str, str],
    allowed_matrix_keys: set[str],
    allowed_needs_jobs: set[str],
    rel: Path,
    base_line: int,
    errors: list[str],
) -> None:
    for bad_ch in script:
        if not (bad_ch in ("\t", "\n") or 0x20 <= ord(bad_ch) <= 0x7E):
            errors.append(
                f"{rel}:{base_line}: non-ASCII or control character U+{ord(bad_ch):04X} is prohibited in `run`"
            )
            break
    _validate_run_gha_expressions(
        script, rel, base_line, allowed_matrix_keys, allowed_needs_jobs, errors
    )

    raw_non_heredoc_lines: list[str] = []
    heredoc_delim: str | None = None
    heredoc_body: list[str] = []

    for off, raw_l in enumerate(script.splitlines()):
        if heredoc_delim is not None:
            if raw_l == heredoc_delim:
                if tuple(heredoc_body) != REVIEWED_MANIFEST_HEREDOC_LINES:
                    errors.append(
                        f"{rel}:{base_line}: heredoc body for `bundle/MANIFEST.json` does not match `REVIEWED_MANIFEST_HEREDOC_LINES`"
                    )
                heredoc_delim = None
                heredoc_body = []
            else:
                heredoc_body.append(raw_l)
            continue

        _check_physical_line_quotes(
            raw_l, effective_shell, rel, base_line + off, errors
        )
        hd = _find_unquoted_heredoc_op(raw_l)
        if hd is not None:
            delim, is_q = hd
            prev_continued = bool(
                raw_non_heredoc_lines
                and not raw_non_heredoc_lines[-1].lstrip().startswith("#")
                and raw_non_heredoc_lines[-1].rstrip().endswith("\\")
            )
            if (
                raw_l.strip() != "cat > bundle/MANIFEST.json << EOF"
                or is_q
                or delim != "EOF"
                or prev_continued
            ):
                errors.append(
                    f"{rel}:{base_line}: heredocs are prohibited in `run` (only standalone `cat > bundle/MANIFEST.json << EOF` is permitted): {raw_l.strip()}"
                )
                if delim:
                    heredoc_delim = delim
                    heredoc_body = []
                continue
            raw_non_heredoc_lines.append(raw_l.split("<<", 1)[0].rstrip())
            heredoc_delim = delim
            heredoc_body = []
            continue
        raw_non_heredoc_lines.append(raw_l)

    if heredoc_delim is not None:
        errors.append(
            f"{rel}:{base_line}: unterminated heredoc `<<{heredoc_delim}` in `run`"
        )

    joined = _lex_and_join_logical_lines(
        raw_non_heredoc_lines, effective_shell, rel, base_line, errors
    )
    scrubbed_for_braces = GHA_EXPR_RE.sub("GHA_EXPR_VAL", joined)
    if effective_shell != "pwsh":
        for off, log_l in enumerate(scrubbed_for_braces.splitlines()):
            if "`" in log_l:
                errors.append(
                    f"{rel}:{base_line + off}: backtick command substitution is prohibited in `run`"
                )
            if "$[" in log_l:
                errors.append(
                    f"{rel}:{base_line + off}: legacy Bash `$[...]` arithmetic expansion is prohibited in `run`"
                )
            if "((" in log_l.replace("$((attempt * attempt))", ""):
                errors.append(
                    f"{rel}:{base_line + off}: unreviewed Bash `((...))` / `$((...))` arithmetic evaluation is prohibited in `run`"
                )
            if "$'" in log_l or '$"' in log_l:
                errors.append(
                    f"{rel}:{base_line + off}: ANSI-C / locale `$'...'` or `$\"...\"` quoting is prohibited in `run`"
                )
            if "<(" in log_l or ">(" in log_l:
                errors.append(
                    f"{rel}:{base_line + off}: process substitution `<(...)` / `>(...)` is prohibited in `run`"
                )
            for m_br in re.finditer(r"\$\{[^}]*\}?", log_l):
                tok_br = m_br.group(0)
                if not ALLOWED_PARAM_EXPANSION_RE.match(tok_br):
                    errors.append(
                        f"{rel}:{base_line + off}: disallowed shell parameter expansion `{tok_br}` in `run`"
                    )

    script_deobf_lc = RUST_TOKEN_DEOBF_RE.sub("", joined).lower()
    if "github_path" in script_deobf_lc:
        errors.append(
            f"{rel}:{base_line}: `GITHUB_PATH` writes are prohibited in general `run` steps (use `./.github/actions/setup-rust`)"
        )
    if "github_env" in script_deobf_lc:
        if (
            effective_shell == "pwsh"
            or _raw_script_lines(script) != REVIEWED_GITHUB_ENV_STEP_RAW_LINES
        ):
            errors.append(
                f"{rel}:{base_line}: unreviewed `GITHUB_ENV` write in `run` (must match the complete verbatim tag/VERSION validation template)"
            )
        else:
            return

    if effective_shell != "pwsh":
        for sub_cmd in _extract_command_substitutions(joined):
            norm_sub = " ".join(sub_cmd.strip().split())
            if norm_sub not in ALLOWED_COMMAND_SUBSTITUTIONS:
                errors.append(
                    f"{rel}:{base_line}: command substitution `$({norm_sub})` is not in `ALLOWED_COMMAND_SUBSTITUTIONS`"
                )

    case_depth = 0
    if_depth = 0
    func_depth = 0
    or_brace_depth = 0
    in_cond_header = False
    prev_ended_bool_op = False
    pw_native_cmds = 0
    pw_inside_if_block = False
    in_array_assign = False
    cur_workdir = (
        posixpath.normpath(step_workdir.replace("\\", "/")) if step_workdir else "."
    )
    ever_saw_cd = cur_workdir != "."
    step_in_ts_dir = cur_workdir == "bindings/typescript"

    for raw_line in joined.splitlines():
        line_norm = " ".join(raw_line.strip().split())
        if not line_norm:
            continue
        deobf_line = RUST_TOKEN_DEOBF_RE.sub("", line_norm)
        deobf_lower = deobf_line.lower()

        if FLOATING_RUST_RE.search(line_norm) or FLOATING_RUST_RE.search(deobf_line):
            errors.append(
                f"{rel}:{base_line}: floating Rust bootstrap or action reference in `run`: {line_norm}"
            )
            continue

        if RUST_PLUS_SELECTOR_RE.search(line_norm) or RUST_PLUS_SELECTOR_RE.search(
            deobf_line
        ):
            errors.append(
                f"{rel}:{base_line}: `+toolchain` override selector on Rust tool is prohibited in `run`: {line_norm}"
            )
            continue

        if "rustup" in deobf_lower or "rust_toolchain" in deobf_lower:
            errors.append(
                f"{rel}:{base_line}: `rustup` / `RUST_TOOLCHAIN` is only permitted in `./.github/actions/setup-rust` or a complete reviewed inline setup template: {line_norm}"
            )
            continue

        if effective_shell != "pwsh":
            if in_array_assign:
                if line_norm == ")":
                    in_array_assign = False
                    continue
                if not ALLOWED_MULTILINE_ARRAY_ITEM_RE.match(line_norm):
                    errors.append(
                        f"{rel}:{base_line}: unsupported multi-line array element `{line_norm}` (must be a quoted lowercase slug or exact closing `)`)"
                    )
                    if ")" in line_norm:
                        in_array_assign = False
                continue
            if "=(" in line_norm:
                if line_norm == "PLATFORMS=(":
                    in_array_assign = True
                    continue
                if line_norm in ALLOWED_SINGLE_LINE_ARRAYS:
                    continue
                errors.append(
                    f"{rel}:{base_line}: unsupported shell array assignment `{line_norm}` in `run`"
                )
                continue

        if effective_shell == "pwsh":
            if PWSH_FORBIDDEN_RE.search(line_norm) or any(
                kw in line_norm.lower()
                for kw in (
                    "lastexitcode",
                    "psnativecommand",
                    "try",
                    "catch",
                    "finally",
                    "trap",
                )
            ):
                errors.append(
                    f"{rel}:{base_line}: dynamic, exception-handling, or status-mutating PowerShell construct is prohibited in `run`: {line_norm}"
                )
            if "$(" in line_norm or "@(" in line_norm:
                errors.append(
                    f"{rel}:{base_line}: PowerShell subexpression `$(...)` / `@(...)` is prohibited in `run`: {line_norm}"
                )
                continue
            if ">" in line_norm or "<" in line_norm:
                errors.append(
                    f"{rel}:{base_line}: PowerShell redirection (`>` / `<`) is prohibited in `run`: {line_norm}"
                )
                continue
            if line_norm == "}":
                pw_inside_if_block = False
                continue
            pw_scrubbed = GHA_EXPR_RE.sub("GHA_EXPR_VAL", line_norm)
            pw_scrubbed = re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", r"$\1", pw_scrubbed)
            if "{" in pw_scrubbed:
                if not (
                    pw_scrubbed.endswith("{")
                    and PWSH_IF_TEST_PATH_RE.match(pw_scrubbed[:-1].strip())
                ):
                    errors.append(
                        f"{rel}:{base_line}: PowerShell `{line_norm}` brace block is only permitted for `if (Test-Path ...) {{`"
                    )
                    continue
                pw_inside_if_block = True
                continue
            for pw_seg in re.split(r"[;|{}]", pw_scrubbed):
                pw_c = pw_seg.strip()
                if not pw_c:
                    continue
                if pw_c in (
                    "$ErrorActionPreference = 'Stop'",
                    "$version = $env:RELEASE_VERSION",
                    "Out-Null",
                ):
                    continue
                if PWSH_IF_TEST_PATH_RE.match(pw_c):
                    continue
                if (
                    "env:" in pw_c.lower()
                    or "setenvironmentvariable" in pw_c.lower()
                    or "`" in pw_c
                    or any(ch in pw_c for ch in ("(", ")", "[", "]", ":", "&"))
                ):
                    errors.append(
                        f"{rel}:{base_line}: environment mutation, `.NET` type/method syntax, or grouping expression is prohibited in PowerShell `run`: {pw_c}"
                    )
                    continue
                pw_words = _tokenize_pwsh_words(pw_c)
                if not pw_words:
                    continue
                pw_raw_cmd, pw_unq_cmd = pw_words[0]
                pw_rest = pw_words[1:]
                if not re.match(r"^[A-Za-z][A-Za-z0-9.-]*$", pw_raw_cmd):
                    errors.append(
                        f"{rel}:{base_line}: path-qualified, module-qualified, quoted, or dynamic command `{pw_raw_cmd}` is prohibited in PowerShell `run`: {pw_c}"
                    )
                    continue
                if pw_unq_cmd in ALLOWED_PWSH_CMDLETS:
                    for prw, puw in pw_rest:
                        if (
                            not SAFE_PWSH_ARG_RE.match(prw)
                            or ".." in puw.replace("\\", "/").split("/")
                            or puw.replace("\\", "/").startswith(("/", "~", ".cargo"))
                            or "$home" in prw.lower()
                            or "$userprofile" in prw.lower()
                        ):
                            errors.append(
                                f"{rel}:{base_line}: unsafe argument `{prw}` on PowerShell cmdlet `{pw_unq_cmd}`: {pw_c}"
                            )
                            break
                    else:
                        if pw_unq_cmd in ("Copy-Item", "Move-Item"):
                            pw_src_norm = (
                                pw_rest[0][1].replace("\\", "/") if pw_rest else ""
                            )
                            if (
                                len(pw_rest) != 2
                                or "$" in pw_rest[0][0]
                                or not _has_clean_path_segments(pw_src_norm)
                                or not _is_allowed_cp_mv_dest(
                                    pw_rest[-1][0], pw_rest[-1][1]
                                )
                            ):
                                errors.append(
                                    f"{rel}:{base_line}: PowerShell `{pw_unq_cmd}` source/destination failed path confinement under {ALLOWED_CP_MV_DEST_PREFIXES}: {pw_c}"
                                )
                        elif pw_unq_cmd == "New-Item":
                            pw_ni_norm = (
                                pw_rest[4][1].replace("\\", "/")
                                if len(pw_rest) == 5
                                else ""
                            )
                            if (
                                len(pw_rest) != 5
                                or [puw for _, puw in pw_rest[:4]]
                                != ["-ItemType", "Directory", "-Force", "-Path"]
                                or "$" in pw_rest[4][0]
                                or not pw_ni_norm.startswith(("dist/", "prebuilds"))
                                or not _has_clean_path_segments(pw_ni_norm)
                            ):
                                errors.append(
                                    f"{rel}:{base_line}: PowerShell `New-Item` is restricted to `-ItemType Directory -Force -Path <dist/...|prebuilds>`: {pw_c}"
                                )
                        elif pw_unq_cmd == "Remove-Item":
                            if [puw for _, puw in pw_rest] != [
                                "-Force",
                                "ipcprims.*.node",
                                "-ErrorAction",
                                "SilentlyContinue",
                            ]:
                                errors.append(
                                    f"{rel}:{base_line}: unreviewed PowerShell `Remove-Item` arguments: {pw_c}"
                                )
                        elif pw_unq_cmd == "Compress-Archive":
                            if [puw for _, puw in pw_rest] not in (
                                [
                                    "-Path",
                                    "dist/cli/*",
                                    "-DestinationPath",
                                    "ipcprims-$version-windows-amd64.zip",
                                ],
                                [
                                    "-Path",
                                    "dist/cli/*",
                                    "-DestinationPath",
                                    "ipcprims-$version-windows-arm64.zip",
                                ],
                            ):
                                errors.append(
                                    f"{rel}:{base_line}: unreviewed PowerShell `Compress-Archive` arguments: {pw_c}"
                                )
                    continue
                pw_base = (
                    pw_unq_cmd[:-4]
                    if pw_unq_cmd.lower().endswith(".exe")
                    else pw_unq_cmd
                )
                pw_lc = pw_base.lower()
                if pw_lc in ("cargo", "rustc", "go", "npm", "npx", "make"):
                    pw_native_cmds += 1
                    if pw_native_cmds > 1 or pw_inside_if_block:
                        errors.append(
                            f"{rel}:{base_line}: PowerShell `run` allows at most one top-level native command per step (prevents `$LASTEXITCODE` overwrite / conditional masking; use `shell: bash` for multi-command sequences): {pw_c}"
                        )
                    _validate_tool_command_and_args(
                        pw_lc,
                        pw_rest,
                        has_governed_rust,
                        step_in_ts_dir,
                        not ever_saw_cd and cur_workdir == ".",
                        False,
                        effective_env,
                        rel,
                        base_line,
                        pw_c,
                        errors,
                    )
                else:
                    errors.append(
                        f"{rel}:{base_line}: PowerShell command `{pw_raw_cmd}` is not in the reviewed PowerShell command allowlist: {pw_c}"
                    )
            continue

        shell_line = raw_line
        if case_depth > 0:
            m_case_pat = re.match(
                r"^\s*(?:\(\s*)?[A-Za-z0-9_*?|.-]+\)\s*(.*)$", shell_line
            )
            if m_case_pat and not FUNC_DEF_RE.match(shell_line.strip().split()[0]):
                shell_line = m_case_pat.group(1)
                if not shell_line.strip():
                    continue

        top_ops = _scan_top_level_shell_ops(shell_line)
        line_clauses_pre = _split_shell_clauses(shell_line, {})
        is_pure_bracket_bool = bool(line_clauses_pre) and all(
            (
                len(cw) >= 2
                and (
                    cw[0][1] == "[" or (cw[0][1] in ("if", "elif") and cw[1][1] == "[")
                )
            )
            or [w[1] for w in cw] == ["then"]
            for cw in (_tokenize_shell_words(c) for c in line_clauses_pre)
            if cw
        )
        if _has_unreviewed_top_level_parens(shell_line, line_norm):
            errors.append(
                f"{rel}:{base_line}: unreviewed subshell `(...)` grouping is prohibited in `run`: {line_norm}"
            )
        if "&" in top_ops:
            errors.append(
                f"{rel}:{base_line}: background `&` execution is prohibited in `run`: {line_norm}"
            )
        if "|" in top_ops:
            errors.append(
                f"{rel}:{base_line}: top-level shell pipeline `|` is prohibited in general `run` steps (prevents status masking under `sh`): {line_norm}"
            )
        if "||" in top_ops:
            if not is_pure_bracket_bool and line_norm not in ALLOWED_OR_LINES:
                errors.append(
                    f"{rel}:{base_line}: `||` status fallback is restricted to boolean `[ ... ]` conditionals and `ALLOWED_OR_LINES`: {line_norm}"
                )
        if "&&" in top_ops:
            if (
                not is_pure_bracket_bool
                and line_norm
                != "sudo apt-get update && sudo apt-get install -y musl-tools"
                and line_norm not in ALLOWED_CD_FULL_LINES
            ):
                errors.append(
                    f"{rel}:{base_line}: `&&` chaining is restricted to boolean `[ ... ]` conditionals and reviewed `cd`/`apt-get` clauses: {line_norm}"
                )

        if prev_ended_bool_op and not is_pure_bracket_bool:
            errors.append(
                f"{rel}:{base_line}: multiline `&&`/`||` continuation is only permitted across `[ ... ]` boolean condition lines: {line_norm}"
            )
            prev_ended_bool_op = False
        if shell_line.rstrip(" \t").endswith(("&&", "||")):
            if not is_pure_bracket_bool or not (
                in_cond_header or shell_line.lstrip(" \t").startswith(("if ", "elif "))
            ):
                errors.append(
                    f"{rel}:{base_line}: trailing `&&`/`||` at end of line is only permitted inside `[ ... ]` `if`/`elif` conditions: {line_norm}"
                )
            prev_ended_bool_op = True
        else:
            prev_ended_bool_op = False

        if line_norm == "}":
            if or_brace_depth > 0:
                or_brace_depth -= 1
            elif func_depth > 0:
                func_depth -= 1
            else:
                errors.append(
                    f"{rel}:{base_line}: unmatched `}}` in `run`: {line_norm}"
                )
            continue

        is_reviewed_cmd_if = line_norm in ALLOWED_COMMAND_IF_LINES
        is_reviewed_or_brace = (
            line_norm == 'npm view "@3leaps/ipcprims@${VERSION}" version || {'
        )

        line_in_ts_dir = step_in_ts_dir or (line_norm in ALLOWED_TS_CD_FULL_LINES)
        line_has_dynamic_cd = line_norm in ALLOWED_DYNAMIC_PUBLISH_CD_FULL_LINES
        cmd_sub_map: dict[str, str] = {}
        raw_clauses_for_line = _split_shell_clauses(shell_line, cmd_sub_map)
        top_clause_count = len(
            _split_shell_clauses(re.sub(r"\$\([^)]*\)", "SUB", shell_line), {})
        )
        for c_idx, clause in enumerate(raw_clauses_for_line):
            is_sub_clause = c_idx >= top_clause_count
            if clause == "__INVALID_ARITH__" or clause.startswith(
                "__DISALLOWED_ARITH__:"
            ):
                errors.append(
                    f"{rel}:{base_line}: unreviewed arithmetic expansion `$((...))` is prohibited in `run` (only `$((attempt * attempt))` is permitted): {raw_line.strip()}"
                )
                continue
            words = _tokenize_shell_words(clause)
            if not words:
                continue

            if (
                case_depth > 0
                and words[0][0].endswith(")")
                and not FUNC_DEF_RE.match(words[0][0])
            ):
                words.pop(0)
                if not words:
                    continue

            _check_output_redirections(words, rel, base_line, clause, errors)

            if not is_sub_clause and (
                "{" in [w[1] for w in words] or "}" in [w[1] for w in words]
            ):
                is_valid_fn_open = (
                    len(words) == 1
                    and FUNC_DEF_RE.match(words[0][0])
                    and line_norm == f"{words[0][0]} {{"
                )
                if not is_valid_fn_open and not is_reviewed_or_brace:
                    errors.append(
                        f"{rel}:{base_line}: brace grouping `{{ ... }}` is prohibited in `run`: {line_norm}"
                    )
                    continue

            if (
                len(words) == 1
                and FUNC_DEF_RE.match(words[0][0])
                and line_norm == f"{words[0][0]} {{"
            ):
                fn_name = words[0][1][:-2]
                if (
                    fn_name not in ALLOWED_SHELL_FUNCTIONS
                    or func_depth > 0
                    or if_depth > 0
                    or case_depth > 0
                    or in_cond_header
                ):
                    errors.append(
                        f"{rel}:{base_line}: shell function `{fn_name}()` must be top-level and in `ALLOWED_SHELL_FUNCTIONS`: {line_norm}"
                    )
                else:
                    func_depth += 1
                continue

            if not is_sub_clause:
                w0 = words[0][1]
                if w0 == "if":
                    if in_cond_header:
                        errors.append(
                            f"{rel}:{base_line}: nested `if` inside condition header is prohibited: {line_norm}"
                        )
                    if_depth += 1
                    in_cond_header = True
                    if not is_reviewed_cmd_if and (
                        len(words) < 2 or words[1][1] not in ("[", "[[")
                    ):
                        errors.append(
                            f"{rel}:{base_line}: `if` condition must test `[ ... ]`/`[[ ... ]]` or match `ALLOWED_COMMAND_IF_LINES`: {line_norm}"
                        )
                elif w0 == "elif":
                    if if_depth <= 0 or in_cond_header:
                        errors.append(
                            f"{rel}:{base_line}: misplaced `elif` in `run`: {line_norm}"
                        )
                    in_cond_header = True
                    if not is_reviewed_cmd_if and (
                        len(words) < 2 or words[1][1] not in ("[", "[[")
                    ):
                        errors.append(
                            f"{rel}:{base_line}: `elif` condition must test `[ ... ]`/`[[ ... ]]` or match `ALLOWED_COMMAND_IF_LINES`: {line_norm}"
                        )
                elif w0 == "then":
                    if not in_cond_header or len(words) != 1:
                        errors.append(
                            f"{rel}:{base_line}: `then` must be a standalone clause closing an active `if`/`elif` header: {line_norm}"
                        )
                    in_cond_header = False
                    continue
                elif w0 == "else":
                    if if_depth <= 0 or in_cond_header or len(words) != 1:
                        errors.append(
                            f"{rel}:{base_line}: `else` must be a standalone clause inside an `if` body: {line_norm}"
                        )
                    continue
                elif w0 == "fi":
                    if if_depth <= 0 or in_cond_header or len(words) != 1:
                        errors.append(
                            f"{rel}:{base_line}: `fi` must be a standalone clause closing an `if` block: {line_norm}"
                        )
                    if_depth = max(0, if_depth - 1)
                    continue
                elif in_cond_header and not is_reviewed_cmd_if:
                    if w0 not in ("[", "[["):
                        errors.append(
                            f"{rel}:{base_line}: compound command `{w0}` inside `if`/`elif` condition header before `then` is prohibited (masks failure): {line_norm}"
                        )
                        continue

            if words[0][1] == "case":
                if [rw for rw, _ in words] != ["case", '"$base"', "in"]:
                    errors.append(
                        f'{rel}:{base_line}: `case` is restricted to standalone header `case "$base" in` (inline arm bodies are prohibited): {clause}'
                    )
                    continue
                case_depth += 1
                continue
            if words[0][1] == "esac":
                if len(words) != 1:
                    errors.append(
                        f"{rel}:{base_line}: `esac` must not carry trailing arguments or redirections: {clause}"
                    )
                case_depth = max(0, case_depth - 1)
                continue
            if words[0][1] in ("for", "select"):
                raw_loop = [rw for rw, _ in words]
                allowed_for_clauses = (
                    ["for", "attempt", "in", "1", "2", "3", "4", "5"],
                    [
                        "for",
                        "platform",
                        "in",
                        "darwin-amd64",
                        "darwin-arm64",
                        "linux-amd64",
                        "linux-amd64-musl",
                        "linux-arm64",
                        "linux-arm64-musl",
                        "windows-amd64",
                    ],
                    ["for", "c", "in", '"${candidates[@]}"'],
                    ["for", "plat", "in", '"${PLATFORMS[@]}"'],
                    ["for", "dir", "in", "npm/*/"],
                    ["for", "dir", "in", "npm-packages/*/"],
                    ["for", "dir", "in", "ffi-libs/ffi-*/"],
                    ["for", "f", "in", "../../downloaded-prebuilds/**/*.node"],
                )
                if raw_loop not in allowed_for_clauses:
                    errors.append(
                        f"{rel}:{base_line}: unreviewed `{words[0][1]}` loop header in `run`: {clause}"
                    )
                continue

            idx = 0
            prefix_assigns: list[tuple[str, str]] = []
            while idx < len(words):
                raw_w, unq_w = words[idx]
                if unq_w in SHELL_PREFIX_KEYWORDS or unq_w in SHELL_CLOSING_TOKENS:
                    idx += 1
                    continue
                if FUNC_DEF_RE.match(raw_w):
                    fn_name = unq_w[:-2]
                    if fn_name not in ALLOWED_SHELL_FUNCTIONS:
                        errors.append(
                            f"{rel}:{base_line}: shell function `{fn_name}()` is not in `ALLOWED_SHELL_FUNCTIONS`: {clause}"
                        )
                    idx += 1
                    continue
                if unq_w in SHELL_REDIR_OP_ONLY:
                    idx += 2
                    continue
                if SHELL_REDIR_TOKEN_RE.match(raw_w):
                    idx += 1
                    continue
                if SHELL_ASSIGN_PREFIX_RE.match(raw_w):
                    prefix_assigns.append((raw_w, unq_w))
                    idx += 1
                    continue
                break

            is_standalone_assign = idx >= len(words)
            for raw_a, unq_a in prefix_assigns:
                _check_allowed_shell_assignment(
                    raw_a,
                    unq_a,
                    not is_standalone_assign,
                    cmd_sub_map,
                    rel,
                    base_line,
                    errors,
                )

            if is_standalone_assign:
                continue

            if words[idx][1].rsplit("/", 1)[-1] == "sudo":
                if (
                    "/" in words[idx][1]
                    or idx + 1 >= len(words)
                    or words[idx + 1][1] != "apt-get"
                ):
                    errors.append(
                        f"{rel}:{base_line}: `sudo` is only permitted for `sudo apt-get`, got: {clause}"
                    )
                    continue
                idx += 1

            raw_cmd, unq_cmd = words[idx]
            rest_words = words[idx + 1 :]

            if (
                "$" in raw_cmd
                or "`" in raw_cmd
                or not STATIC_EXEC_NAME_RE.match(unq_cmd)
            ):
                errors.append(
                    f"{rel}:{base_line}: unresolved or dynamic executable command {raw_cmd!r} is not permitted in `run`: {clause}"
                )
                continue

            if (func_depth > 0 or or_brace_depth > 0) and unq_cmd not in (
                "[",
                "cp",
                "echo",
                "exit",
                "find",
                "local",
                "mkdir",
                "require_file",
                "return",
                "sleep",
                "true",
            ):
                errors.append(
                    f"{rel}:{base_line}: command `{raw_cmd}` is prohibited inside a shell function or `|| {{ ... }}` fallback block: {clause}"
                )
                continue

            if "/" in unq_cmd or "\\" in unq_cmd:
                if not COMMITTED_SCRIPT_ARG_RE.match(unq_cmd):
                    errors.append(
                        f"{rel}:{base_line}: path-qualified executable `{raw_cmd}` is not permitted (only reviewed `./scripts/*.sh` is allowed): {clause}"
                    )
                else:
                    _check_delegated_script_call(
                        unq_cmd,
                        rest_words,
                        has_governed_rust,
                        "." if not ever_saw_cd and cur_workdir == "." else "non-root",
                        ever_saw_cd,
                        rel,
                        base_line,
                        clause,
                        errors,
                    )
                continue

            base_cmd = unq_cmd[:-4] if unq_cmd.lower().endswith(".exe") else unq_cmd
            base_lc = base_cmd.lower()

            if any("__CMD_SUB" in rw or "__PROC_SUB__" in rw for rw, _ in rest_words):
                non_redir_raw_norm = [
                    CMD_SUB_MARKER_RE.sub("__CMD_SUB__", rw)
                    for rw, uw in rest_words
                    if not SHELL_REDIR_TOKEN_RE.match(rw)
                    and uw not in SHELL_REDIR_OP_ONLY
                ]
                arg_markers = [
                    sm for rw, _ in rest_words for sm in CMD_SUB_MARKER_RE.findall(rw)
                ]
                marker_sub = (
                    cmd_sub_map.get(arg_markers[0], "") if len(arg_markers) == 1 else ""
                )
                allowed_cmd_sub_in_args = (
                    (
                        base_lc == "echo"
                        and non_redir_raw_norm == ['"head_sha=__CMD_SUB__"']
                        and marker_sub == "git rev-parse HEAD"
                    )
                    or (
                        base_lc == "echo"
                        and non_redir_raw_norm
                        in (
                            ['"npm (before): __CMD_SUB__"'],
                            ['"npm (after): __CMD_SUB__"'],
                        )
                        and marker_sub == "npm --version"
                    )
                    or (
                        base_lc == "test"
                        and len(rest_words) == 3
                        and CMD_SUB_MARKER_RE.sub("__CMD_SUB__", rest_words[0][0])
                        == '"__CMD_SUB__"'
                        and rest_words[1][1] == "="
                        and "__CMD_SUB" not in rest_words[2][0]
                        and "__PROC_SUB__" not in rest_words[2][0]
                        and marker_sub == "rustc -vV | awk '/^host:/{print $2}'"
                    )
                    or (
                        base_lc == "["
                        and non_redir_raw_norm == ["-z", '"__CMD_SUB__"', "]"]
                        and marker_sub == "ls -A npm-packages 2>/dev/null"
                    )
                    or (
                        base_lc == "["
                        and non_redir_raw_norm == ["-n", '"__CMD_SUB__"', "]"]
                        and marker_sub
                        == "find ffi-shared-libs -maxdepth 2 -type d -name 'ffi-shared-*-musl' -print"
                    )
                )
                if not allowed_cmd_sub_in_args:
                    errors.append(
                        f"{rel}:{base_line}: command/process substitution in `{base_cmd}` arguments is prohibited in `run`: {clause}"
                    )
                    continue

            if (func_depth > 0 or or_brace_depth > 0) and (
                base_lc
                in (
                    "cargo",
                    "rustc",
                    "go",
                    "npm",
                    "npx",
                    "make",
                    "gmake",
                    "mingw32-make",
                    "cc",
                    "goneat",
                    "gh",
                    "git",
                    "syft",
                    "cbindgen",
                    "apk",
                    "apt-get",
                )
                or base_lc in SHELL_BINARIES
                or base_lc in PYTHON_BINARIES
                or "/" in unq_cmd
            ):
                errors.append(
                    f"{rel}:{base_line}: tool/delegated command `{base_cmd}` is prohibited inside a shell function or `|| {{ ... }}` fallback block: {clause}"
                )
                continue

            if base_cmd in ALLOWED_SHELL_FUNCTIONS:
                raw_fn_args = tuple(rw for rw, _ in rest_words)
                if raw_fn_args not in ALLOWED_SHELL_FUNCTION_CALL_ARGS.get(
                    base_cmd, frozenset()
                ):
                    errors.append(
                        f"{rel}:{base_line}: unreviewed arguments `{list(raw_fn_args)}` passed to shell function `{base_cmd}`: {clause}"
                    )
                continue

            if base_lc not in ALLOWED_GENERAL_COMMANDS:
                errors.append(
                    f"{rel}:{base_line}: command `{base_cmd}` is not in `ALLOWED_GENERAL_COMMANDS`: {clause}"
                )
                continue

            if base_lc == ".":
                if (
                    len(rest_words) != 1
                    or rest_words[0][0] != '"$HOME/.cargo/env"'
                    or not has_governed_rust
                ):
                    errors.append(
                        f'{rel}:{base_line}: `.` is only permitted as `. "$HOME/.cargo/env"` after governed Rust setup: {clause}'
                    )
                continue

            if base_lc == "local":
                for rw, uw in rest_words:
                    if uw.startswith("-"):
                        errors.append(
                            f"{rel}:{base_line}: flags on `local` (such as `-n` nameref) are prohibited in `run`: {clause}"
                        )
                        break
                    _check_allowed_shell_assignment(
                        rw, uw, False, cmd_sub_map, rel, base_line, errors
                    )
                continue

            if base_lc == "unset":
                if [uw for _, uw in rest_words] != ["NODE_AUTH_TOKEN", "NPM_TOKEN"]:
                    errors.append(
                        f"{rel}:{base_line}: `unset` is only permitted for `NODE_AUTH_TOKEN NPM_TOKEN`: {clause}"
                    )
                continue

            if base_lc == "shopt":
                if [uw for _, uw in rest_words] != ["-s", "nullglob", "globstar"]:
                    errors.append(
                        f"{rel}:{base_line}: `shopt` is only permitted for `-s nullglob globstar`: {clause}"
                    )
                continue

            if base_lc == "printf":
                if [rw for rw, _ in rest_words] != [
                    "'%s\\n'",
                    "'registry=https://registry.npmjs.org/'",
                    "'always-auth=false'",
                    ">",
                    '"$NPM_CONFIG_USERCONFIG"',
                ]:
                    errors.append(
                        f"{rel}:{base_line}: `printf` in `run` is restricted to the exact reviewed npmrc registry/always-auth configuration write: {clause}"
                    )
                continue

            if base_lc == "[[":
                if (
                    len(rest_words) != 4
                    or rest_words[1][1] != "=="
                    or rest_words[3][1] != "]]"
                    or "[" in rest_words[0][1]
                    or "=" in rest_words[0][1]
                ):
                    errors.append(
                        f"{rel}:{base_line}: `[[` in `run` is restricted to `[[ <var> == <pattern> ]]` (no arithmetic/array side effects): {clause}"
                    )
                continue

            if base_lc in ("[", "test"):
                t_words = list(rest_words)
                if base_lc == "[":
                    if not t_words or t_words[-1][1] != "]":
                        errors.append(
                            f"{rel}:{base_line}: `[` requires closing `]`: {clause}"
                        )
                        continue
                    t_words = t_words[:-1]
                if t_words and t_words[0][1] == "!":
                    t_words = t_words[1:]
                valid_test = False
                if len(t_words) == 2:
                    op_uw = t_words[0][1]
                    arg_uw = t_words[1][1]
                    if (
                        op_uw in ("-f", "-d", "-s", "-n", "-z")
                        and "[" not in arg_uw
                        and not arg_uw.startswith("-")
                    ):
                        valid_test = True
                elif len(t_words) == 3:
                    op_uw = t_words[1][1]
                    if (
                        op_uw in ("=", "!=")
                        and "[" not in t_words[0][1]
                        and "[" not in t_words[2][1]
                    ):
                        valid_test = True
                if not valid_test:
                    errors.append(
                        f"{rel}:{base_line}: `{base_lc}` is restricted to unary `-f|-d|-s|-n|-z` or binary `=|!=` (`-v` and arithmetic predicates are prohibited): {clause}"
                    )
                continue

            if base_lc == "find":
                clean_find: list[str] = []
                fi = 0
                while fi < len(rest_words):
                    frw, fuw = rest_words[fi]
                    if fuw in SHELL_REDIR_OP_ONLY:
                        fi += 2
                        continue
                    if SHELL_REDIR_TOKEN_RE.match(frw):
                        fi += 1
                        continue
                    clean_find.append(fuw)
                    fi += 1
                allowed_find_forms = (
                    ["ffi-libs", "-maxdepth", "2", "-name", "ipcprims.h"],
                    [
                        "target",
                        "-maxdepth",
                        "4",
                        "-path",
                        "*/release/${file}",
                        "-print",
                    ],
                    ["ffi-shared-libs", "-type", "f", "-maxdepth", "4", "-print"],
                    [
                        "ffi-shared-libs",
                        "-maxdepth",
                        "2",
                        "-type",
                        "d",
                        "-name",
                        "ffi-shared-*-musl",
                        "-print",
                    ],
                    [
                        "release-cli",
                        "-type",
                        "f",
                        "(",
                        "-name",
                        "*.tar.gz",
                        "-o",
                        "-name",
                        "*.zip",
                        ")",
                        "-exec",
                        "mv",
                        "{}",
                        "release/",
                        ";",
                    ],
                )
                if clean_find not in allowed_find_forms:
                    errors.append(
                        f"{rel}:{base_line}: unreviewed `find` invocation in `run`: {clause}"
                    )
                continue

            if base_lc == "tar":
                tar_arch_no_gha = (
                    GHA_EXPR_RE.sub("matrixval", rest_words[1][1])
                    if len(rest_words) >= 2
                    else ""
                )
                tar_raw_no_gha = (
                    GHA_EXPR_RE.sub("matrixval", rest_words[1][0])
                    if len(rest_words) >= 2
                    else ""
                )
                tar_vars = (
                    [m.group(0) for m in ALL_SHELL_DOLLAR_RE.finditer(tar_raw_no_gha)]
                    if len(rest_words) >= 2
                    else []
                )
                if (
                    len(rest_words) != 5
                    or rest_words[0][1] != "-czf"
                    or rest_words[2][1] != "-C"
                    or rest_words[4][1] != "."
                    or not TAR_ARCHIVE_NAME_RE.match(tar_arch_no_gha)
                    or any(
                        v not in ("${VERSION}", "${RELEASE_VERSION}") for v in tar_vars
                    )
                    or rest_words[3][0]
                    not in ("dist/cli", "dist/cli-amd64", "dist/cli-arm64", "bundle")
                    or (
                        "$" in tar_raw_no_gha
                        and not (
                            rest_words[1][0].startswith('"')
                            and rest_words[1][0].endswith('"')
                        )
                    )
                ):
                    errors.append(
                        f'{rel}:{base_line}: `tar` is restricted to `tar -czf "ipcprims-*.tar.gz" -C <dist/cli*|bundle> .` (no path separators or execution hooks): {clause}'
                    )
                continue

            if base_lc in ("cp", "mv"):
                if len(rest_words) < 2 or any(
                    uw.startswith("-") for _, uw in rest_words
                ):
                    errors.append(
                        f"{rel}:{base_line}: `{base_cmd}` options (such as `-s`, `-t`, `--target-directory`, `-T`) are prohibited in `run`: {clause}"
                    )
                    continue
                bad_src = False
                for srw, suw in rest_words[:-1]:
                    snorm = suw.replace("\\", "/")
                    slc = srw.lower()
                    srw_no_gha = GHA_EXPR_RE.sub("GHA", srw)
                    if "$" in srw_no_gha:
                        if srw not in ALLOWED_CP_MV_DYNAMIC_SOURCES:
                            errors.append(
                                f"{rel}:{base_line}: `{base_cmd}` dynamic source `{srw}` is not in `ALLOWED_CP_MV_DYNAMIC_SOURCES`: {clause}"
                            )
                            bad_src = True
                            break
                    elif snorm not in (
                        "release-ffi/*.tar.gz",
                        "release-sbom/*.json",
                    ) and (
                        snorm.startswith(
                            ("/", "~", ".cargo", "scripts", ".github", "config")
                        )
                        or not _has_clean_path_segments(snorm)
                    ):
                        errors.append(
                            f"{rel}:{base_line}: `{base_cmd}` source `{srw}` touches a protected, globbed, or disallowed path: {clause}"
                        )
                        bad_src = True
                        break
                    if (
                        "$home" in slc
                        or "$userprofile" in slc
                        or "$github_workspace" in slc
                        or ".cargo" in slc
                    ):
                        errors.append(
                            f"{rel}:{base_line}: `{base_cmd}` source `{srw}` touches a protected or disallowed path: {clause}"
                        )
                        bad_src = True
                        break
                if bad_src:
                    continue
                if not _is_allowed_cp_mv_dest(rest_words[-1][0], rest_words[-1][1]):
                    errors.append(
                        f"{rel}:{base_line}: `{base_cmd}` destination must reside under {ALLOWED_CP_MV_DEST_PREFIXES} with reviewed variable expansions only: {clause}"
                    )
                continue

            if base_lc == "rm":
                if [rw for rw, _ in rest_words] not in (
                    ["-f", "ipcprims.*.node"],
                    ["-rf", "npm"],
                    ["-rf", '"$dir"'],
                ):
                    errors.append(
                        f"{rel}:{base_line}: unreviewed `rm` arguments in `run`: {clause}"
                    )
                continue

            if base_lc == "mkdir":
                if not rest_words or rest_words[0][1] != "-p" or len(rest_words) < 2:
                    errors.append(
                        f"{rel}:{base_line}: `mkdir` in `run` must be `mkdir -p <allowed-dir>...`: {clause}"
                    )
                    continue
                for rw, uw in rest_words[1:]:
                    norm_p = uw.replace("\\", "/")
                    rw_no_gha = GHA_EXPR_RE.sub("GHA", rw)
                    mkdir_vars = [
                        m.group(0) for m in ALL_SHELL_DOLLAR_RE.finditer(rw_no_gha)
                    ]
                    mkdir_seg_probe = GHA_EXPR_RE.sub("SLUG", norm_p)
                    for mv_tok in ("${platform}", "$platform", "${plat}"):
                        mkdir_seg_probe = mkdir_seg_probe.replace(mv_tok, "SLUG")
                    if (
                        "__CMD_SUB" in rw
                        or "__PROC_SUB__" in rw
                        or not _has_clean_path_segments(mkdir_seg_probe)
                        or not norm_p.startswith(
                            (
                                "dist/",
                                "bundle/",
                                "prebuilds",
                                "npm/",
                                "release",
                                "bindings/go/ipcprims/",
                            )
                        )
                        or any(
                            v not in ("${platform}", "$platform", "${plat}")
                            for v in mkdir_vars
                        )
                        or (
                            "$" in rw_no_gha
                            and not (rw.startswith('"') and rw.endswith('"'))
                        )
                    ):
                        errors.append(
                            f"{rel}:{base_line}: `mkdir` target `{rw}` is outside allowed staging directories: {clause}"
                        )
                        break
                continue

            if base_lc == "install_name_tool":
                if not has_governed_rust:
                    errors.append(
                        f"{rel}:{base_line}: `install_name_tool` executes before governed Rust setup: {clause}"
                    )
                elif [uw for _, uw in rest_words] not in (
                    [
                        "-id",
                        "@rpath/libipcprims_ffi.dylib",
                        "target/x86_64-apple-darwin/release/libipcprims_ffi.dylib",
                    ],
                    [
                        "-id",
                        "@rpath/libipcprims_ffi.dylib",
                        "target/aarch64-apple-darwin/release/libipcprims_ffi.dylib",
                    ],
                ):
                    errors.append(
                        f"{rel}:{base_line}: unreviewed `install_name_tool` invocation in `run`: {clause}"
                    )
                continue

            if base_lc == "git":
                raw_git = [rw for rw, _ in rest_words]
                if raw_git not in (
                    ["rev-parse", "HEAD"],
                    [
                        "config",
                        "--global",
                        "--add",
                        "safe.directory",
                        '"$GITHUB_WORKSPACE"',
                    ],
                ):
                    errors.append(
                        f"{rel}:{base_line}: unreviewed `git` invocation in `run` (no `-c` aliases or arbitrary subcommands): {clause}"
                    )
                continue

            if base_lc == "apt-get":
                unq_apt = [uw for _, uw in rest_words]
                if unq_apt not in (
                    ["update"],
                    ["install", "-y", "musl-tools"],
                ):
                    errors.append(
                        f"{rel}:{base_line}: unreviewed `apt-get` arguments in `run` (no `-o` hooks): {clause}"
                    )
                continue

            if base_lc == "cbindgen":
                if not has_governed_rust:
                    errors.append(
                        f"{rel}:{base_line}: `cbindgen` executes before governed Rust setup: {clause}"
                    )
                elif [uw for _, uw in rest_words] != [
                    "--config",
                    "cbindgen.toml",
                    "--crate",
                    "ipcprims-ffi",
                    "--output",
                    "ipcprims.h",
                ]:
                    errors.append(
                        f"{rel}:{base_line}: unreviewed `cbindgen` arguments in `run`: {clause}"
                    )
                continue

            if base_lc == "gh":
                raw_gh = [rw for rw, _ in rest_words]
                if raw_gh not in (
                    [
                        "run",
                        "download",
                        '"${RUN_ID}"',
                        "--name",
                        "ts-npm-dir",
                        "--dir",
                        "npm-packages",
                    ],
                    [
                        "run",
                        "view",
                        '"${RUN_ID}"',
                        "--json",
                        "headSha",
                        "--jq",
                        "'.headSha'",
                    ],
                    [
                        "run",
                        "list",
                        "--workflow=typescript-napi-prebuilds.yml",
                        "--status=success",
                        "--limit=50",
                        "--json",
                        "databaseId,headSha",
                    ],
                    [
                        "release",
                        "view",
                        '"$tag"',
                        "--json",
                        "isDraft",
                        "--jq",
                        "'.isDraft'",
                    ],
                ):
                    errors.append(
                        f"{rel}:{base_line}: `gh` in `run` is restricted to the exact reviewed read/download argument vectors: {clause}"
                    )
                continue

            if base_lc == "apk":
                if [uw for _, uw in rest_words] != [
                    "add",
                    "--no-cache",
                    "bash",
                    "curl",
                    "build-base",
                    "python3",
                    "git",
                ]:
                    errors.append(
                        f"{rel}:{base_line}: unreviewed `apk` invocation in `run`: {clause}"
                    )
                continue

            if base_lc == "syft":
                if [rw for rw, _ in rest_words] != [
                    "dir:.",
                    "-o",
                    "cyclonedx-json",
                    ">",
                    '"sbom-${RELEASE_VERSION}.cdx.json"',
                ]:
                    errors.append(
                        f"{rel}:{base_line}: unreviewed `syft` invocation in `run`: {clause}"
                    )
                continue

            if base_lc == "goneat":
                if any("$" in rw or "`" in rw for rw, _ in rest_words) or [
                    uw for _, uw in rest_words
                ] not in (
                    ["version"],
                    [
                        "assess",
                        "--categories",
                        "lint",
                        "--check",
                        "--fail-on",
                        "medium",
                        "--ci-summary",
                        "--log-level",
                        "warn",
                        "--output",
                        "/dev/null",
                    ],
                    [
                        "assess",
                        "--categories",
                        "dependencies",
                        "--check",
                        "--fail-on",
                        "high",
                    ],
                ):
                    errors.append(
                        f"{rel}:{base_line}: unreviewed `goneat` invocation in `run`: {clause}"
                    )
                continue

            if base_lc == "cc":
                if not has_governed_rust:
                    errors.append(
                        f"{rel}:{base_line}: `cc` executes before governed Rust setup: {clause}"
                    )
                elif [uw for _, uw in rest_words] != [
                    "tests/ffi/smoke.c",
                    "-Icrates/ipcprims-ffi/include",
                    "-Ltarget/release",
                    "-lipcprims_ffi",
                    "-o",
                    "/tmp/ipcprims-ffi-smoke",
                ]:
                    errors.append(
                        f"{rel}:{base_line}: `cc` in `run` is restricted to the exact FFI smoke test compilation flags (no `-fplugin` or custom flags): {clause}"
                    )
                continue

            if base_lc == "set":
                set_args = " ".join(uw for _, uw in rest_words)
                if set_args not in ("-euo pipefail", "-eu"):
                    errors.append(
                        f"{rel}:{base_line}: unsupported `set` arguments `{set_args}` in `run` (only `-euo pipefail` or `-eu` are permitted; `+e` is prohibited): {clause}"
                    )
                continue

            if base_lc == "true" and line_norm not in ALLOWED_OR_LINES:
                errors.append(
                    f"{rel}:{base_line}: `true` is only permitted on reviewed `ALLOWED_OR_LINES`: {line_norm}"
                )
                continue

            if base_lc == "cd":
                ever_saw_cd = True
                if (
                    len(rest_words) != 1
                    or rest_words[0][0] not in ALLOWED_CD_RAW_TARGETS
                    or line_norm not in ALLOWED_CD_FULL_LINES
                ):
                    errors.append(
                        f"{rel}:{base_line}: `cd` is restricted to exact reviewed clauses {sorted(ALLOWED_CD_FULL_LINES)}: {line_norm}"
                    )
                    continue
                if line_norm == "cd bindings/go/ipcprims":
                    if cur_workdir != "." or if_depth > 0 or case_depth > 0:
                        errors.append(
                            f"{rel}:{base_line}: standalone `cd bindings/go/ipcprims` must be top-level from repository root: {line_norm}"
                        )
                        continue
                    cur_workdir = "bindings/go/ipcprims"
                continue

            if base_lc in SHELL_BINARIES:
                arg1_raw = rest_words[0][0] if rest_words else ""
                arg1_unq = rest_words[0][1] if rest_words else ""
                if (
                    not rest_words
                    or "$" in arg1_raw
                    or not COMMITTED_SCRIPT_ARG_RE.match(arg1_unq)
                ):
                    errors.append(
                        f"{rel}:{base_line}: nested `{base_cmd}` execution must target a committed `scripts/*.sh` file (inline `-c`/stdin is refused): {clause}"
                    )
                else:
                    _check_delegated_script_call(
                        arg1_unq,
                        rest_words[1:],
                        has_governed_rust,
                        "." if not ever_saw_cd and cur_workdir == "." else "non-root",
                        ever_saw_cd,
                        rel,
                        base_line,
                        clause,
                        errors,
                    )
                continue

            if base_lc in PYTHON_BINARIES:
                if (
                    len(rest_words) < 3
                    or rest_words[0][1] != "-I"
                    or rest_words[1][1] != "-B"
                    or "$" in rest_words[2][0]
                    or not COMMITTED_PY_SCRIPT_ARG_RE.match(rest_words[2][1])
                ):
                    errors.append(
                        f"{rel}:{base_line}: `{base_cmd}` in `run` must invoke `python3 -I -B scripts/*.py` (inline `-c`/`-m`/stdin is refused): {clause}"
                    )
                else:
                    _check_delegated_script_call(
                        rest_words[2][1],
                        rest_words[3:],
                        has_governed_rust,
                        "." if not ever_saw_cd and cur_workdir == "." else "non-root",
                        ever_saw_cd,
                        rel,
                        base_line,
                        clause,
                        errors,
                    )
                continue

            if base_lc == "node":
                c_norm = " ".join(clause.strip().split())
                if c_norm not in ALLOWED_NODE_CLAUSES:
                    errors.append(
                        f"{rel}:{base_line}: unreviewed `node` invocation in `run`: {clause}"
                    )
                continue

            if base_lc == "awk":
                c_norm = " ".join(clause.strip().split())
                if c_norm not in ALLOWED_AWK_CLAUSES:
                    errors.append(
                        f"{rel}:{base_line}: unreviewed `awk` invocation in `run`: {clause}"
                    )
                continue

            _validate_tool_command_and_args(
                base_lc,
                rest_words,
                has_governed_rust,
                line_in_ts_dir,
                not ever_saw_cd and cur_workdir == ".",
                line_has_dynamic_cd,
                effective_env,
                rel,
                base_line,
                clause,
                errors,
            )

        if is_reviewed_or_brace:
            or_brace_depth += 1

    if effective_shell == "pwsh":
        if pw_inside_if_block:
            errors.append(
                f"{rel}:{base_line}: unclosed PowerShell `if (Test-Path ...) {{` block in `run`"
            )
    else:
        if (
            in_cond_header
            or prev_ended_bool_op
            or if_depth != 0
            or case_depth != 0
            or func_depth != 0
            or or_brace_depth != 0
            or in_array_assign
        ):
            errors.append(
                f"{rel}:{base_line}: unbalanced shell control-flow state at end of `run` (cond={in_cond_header}, bool_cont={prev_ended_bool_op}, if={if_depth}, case={case_depth}, func={func_depth}, brace={or_brace_depth}, arr={in_array_assign})"
            )


def _infer_default_shell(runner_hint: str) -> str:
    if "windows" in runner_hint.lower():
        return "pwsh"
    return "bash"


def _collect_matrix_keys(strat_obj: Any) -> set[str]:
    keys: set[str] = set()
    if not isinstance(strat_obj, dict):
        return keys
    mat = strat_obj.get("matrix")
    if not isinstance(mat, dict):
        return keys
    for k, v in mat.items():
        if k not in ("include", "exclude") and isinstance(k, str):
            keys.add(k)
    inc = mat.get("include")
    if isinstance(inc, list):
        for row in inc:
            if isinstance(row, dict):
                for rk in row.keys():
                    if isinstance(rk, str):
                        keys.add(rk)
    return keys


def _collect_needs_jobs(needs_obj: Any) -> set[str]:
    out: set[str] = set()
    if isinstance(needs_obj, ScalarNode):
        out.add(needs_obj.value)
    elif isinstance(needs_obj, list):
        for item in needs_obj:
            if isinstance(item, ScalarNode):
                out.add(item.value)
    return out


def _collect_matrix_values(strat_obj: Any) -> dict[str, list[str]]:
    vals: dict[str, list[str]] = {}
    if not isinstance(strat_obj, dict):
        return vals
    mat = strat_obj.get("matrix")
    if not isinstance(mat, dict):
        return vals
    for k, v in mat.items():
        if (
            k not in ("include", "exclude")
            and isinstance(k, str)
            and isinstance(v, list)
        ):
            for entry in v:
                if isinstance(entry, ScalarNode):
                    vals.setdefault(k, []).append(entry.value)
    inc = mat.get("include")
    if isinstance(inc, list):
        for row in inc:
            if isinstance(row, dict):
                for rk, rv in row.items():
                    if isinstance(rk, str) and isinstance(rv, ScalarNode):
                        vals.setdefault(rk, []).append(rv.value)
    return vals


def _validate_setup_rust_tokens(
    raw_val: str,
    token_re: re.Pattern[str],
    label: str,
    rel: Path,
    line_no: int,
    errors: list[str],
) -> bool:
    parts = [p for p in re.split(r"[,\s]+", raw_val.strip()) if p]
    if not parts:
        errors.append(f"{rel}:{line_no}: setup-rust `{label}` must not be empty")
        return False
    for tok in parts:
        if not token_re.match(tok):
            errors.append(
                f"{rel}:{line_no}: setup-rust `{label}` token {tok!r} failed preflight validation"
            )
            return False
    return True


def _check_steps(
    steps_obj: Any,
    rel: Path,
    job_id: str,
    ctx_line: int,
    rust: dict[str, str],
    default_shells: tuple[str, ...],
    default_workdir: str,
    initial_has_governed_rust: bool,
    inherited_env: dict[str, str],
    allowed_matrix_keys: set[str],
    matrix_values: dict[str, list[str]],
    allowed_needs_jobs: set[str],
    referenced_actions: set[str],
    reviewed_run_digests: dict[str, str] | None,
    recorded_run_digests: dict[str, str] | None,
    errors: list[str],
    forbid_rust_in_job: bool = False,
) -> None:
    if not isinstance(steps_obj, list) or not steps_obj:
        errors.append(f"{rel}:{ctx_line}: `steps` must be a non-empty sequence")
        return

    has_governed_rust = initial_has_governed_rust

    for step_idx, step in enumerate(steps_obj):
        if not isinstance(step, dict):
            errors.append(f"{rel}:{ctx_line}: each step in `steps` must be a mapping")
            continue
        step_line = next(
            (v.line for v in step.values() if isinstance(v, ScalarNode)),
            ctx_line,
        )
        if "continue-on-error" in step:
            errors.append(
                f"{rel}:{step_line}: `step.continue-on-error` is prohibited in governed workflows"
            )
        if "if" in step:
            if_node = step["if"]
            if (
                not isinstance(if_node, ScalarNode)
                or if_node.value.strip() not in ALLOWED_STEP_IF_EXPRESSIONS
            ):
                got_if = if_node.value if isinstance(if_node, ScalarNode) else None
                errors.append(
                    f"{rel}:{step_line}: `step.if` is restricted to {sorted(ALLOWED_STEP_IF_EXPRESSIONS)} (status-override functions like `always()`/`failure()`/`cancelled()` are prohibited), got {got_if!r}"
                )
        effective_shells = default_shells
        if "shell" in step:
            checked_sh = _check_shell_node(
                step["shell"], rel, step_line, "step.shell", errors
            )
            if checked_sh is not None:
                effective_shells = (checked_sh,)

        step_workdir = default_workdir
        if "working-directory" in step:
            wd_node = step["working-directory"]
            if (
                not isinstance(wd_node, ScalarNode)
                or wd_node.value not in ALLOWED_STEP_WORKDIRS
            ):
                wd_line = wd_node.line if isinstance(wd_node, ScalarNode) else step_line
                errors.append(
                    f"{rel}:{wd_line}: `step.working-directory` must be in {sorted(ALLOWED_STEP_WORKDIRS)}"
                )
            else:
                step_workdir = wd_node.value

        env_obj = step.get("env")
        has_rust_env_key = isinstance(env_obj, dict) and any(
            k.upper() in ("RUST_TOOLCHAIN", "RUSTUP_TOOLCHAIN") for k in env_obj.keys()
        )
        r_node_probe = step.get("run")
        deobf_probe = (
            RUST_TOKEN_DEOBF_RE.sub("", r_node_probe.value).lower()
            if isinstance(r_node_probe, ScalarNode)
            else ""
        )
        is_inline_rust_step = bool(
            isinstance(r_node_probe, ScalarNode)
            and (
                has_rust_env_key
                or "rustup" in deobf_probe
                or "rust_toolchain" in deobf_probe
            )
        )
        step_own_governed_rust = _check_env_map(
            env_obj, rel, step_line, rust, is_inline_rust_step, errors
        )

        if "uses" in step:
            u_node = step["uses"]
            if not isinstance(u_node, ScalarNode) or not u_node.value:
                errors.append(
                    f"{rel}:{step_line}: `uses` must be a non-empty scalar string"
                )
                continue
            target = u_node.value
            if target.startswith("docker://"):
                errors.append(
                    f"{rel}:{u_node.line}: `docker://` action references are not permitted: {target}"
                )
            elif target.startswith("./"):
                try:
                    norm_rel = _canonicalize_local_action(target, rel, u_node.line)
                except PinCheckError as exc:
                    errors.append(str(exc))
                    continue
                if target != f"./{norm_rel}":
                    errors.append(
                        f"{rel}:{u_node.line}: local action must use canonical path `./{norm_rel}`, got {target!r}"
                    )
                action_dir = ROOT / norm_rel
                has_yml = (action_dir / "action.yml").is_file()
                has_yaml = (action_dir / "action.yaml").is_file()
                if not has_yml and not has_yaml:
                    errors.append(
                        f"{rel}:{u_node.line}: local action manifest does not exist: {target}"
                    )
                elif has_yml and has_yaml:
                    errors.append(
                        f"{rel}:{u_node.line}: ambiguous local action manifests in `./{norm_rel}` (both action.yml and action.yaml exist)"
                    )
                else:
                    referenced_actions.add(norm_rel)
                    if norm_rel == SETUP_RUST_REL:
                        bad_caller_keys = (
                            set(step.keys()) - ALLOWED_SETUP_RUST_CALLER_KEYS
                        )
                        if bad_caller_keys:
                            errors.append(
                                f"{rel}:{u_node.line}: setup-rust caller step must run unconditionally without {sorted(bad_caller_keys)}"
                            )
                        with_map = step.get("with")
                        if (
                            not isinstance(with_map, dict)
                            or "toolchain" not in with_map
                        ):
                            errors.append(
                                f"{rel}:{u_node.line}: setup-rust step requires `with.toolchain` governed by `# pin:rust=<key>`"
                            )
                        else:
                            bad_with = (
                                set(with_map.keys()) - ALLOWED_SETUP_RUST_WITH_KEYS
                            )
                            if bad_with:
                                errors.append(
                                    f"{rel}:{u_node.line}: unsupported setup-rust `with` inputs: {sorted(bad_with)}"
                                )
                            tc_ok = _check_rust_pin_node(
                                with_map["toolchain"],
                                rel,
                                u_node.line,
                                rust,
                                errors,
                                "with.toolchain",
                            )
                            comps_ok = True
                            if "components" in with_map:
                                c_node = with_map["components"]
                                if (
                                    not isinstance(c_node, ScalarNode)
                                    or "${{" in c_node.value
                                    or "$" in c_node.value
                                ):
                                    errors.append(
                                        f"{rel}:{u_node.line}: setup-rust `with.components` must be a static component list"
                                    )
                                    comps_ok = False
                                else:
                                    comps_ok = _validate_setup_rust_tokens(
                                        c_node.value,
                                        SETUP_RUST_COMP_TOKEN_RE,
                                        "with.components",
                                        rel,
                                        c_node.line,
                                        errors,
                                    )
                            tgts_ok = True
                            if "targets" in with_map:
                                t_node = with_map["targets"]
                                if not isinstance(t_node, ScalarNode):
                                    errors.append(
                                        f"{rel}:{u_node.line}: setup-rust `with.targets` must be a scalar string"
                                    )
                                    tgts_ok = False
                                elif "${{" in t_node.value:
                                    m_t = MATRIX_EXPR_RE.match(t_node.value)
                                    if not m_t or m_t.group(1) not in matrix_values:
                                        errors.append(
                                            f"{rel}:{t_node.line}: dynamic setup-rust `with.targets` must reference a defined `matrix.<key>`: {t_node.value}"
                                        )
                                        tgts_ok = False
                                    else:
                                        for mv_str in matrix_values[m_t.group(1)]:
                                            if not _validate_setup_rust_tokens(
                                                mv_str,
                                                SETUP_RUST_TARGET_TOKEN_RE,
                                                f"matrix.{m_t.group(1)}",
                                                rel,
                                                t_node.line,
                                                errors,
                                            ):
                                                tgts_ok = False
                                else:
                                    tgts_ok = _validate_setup_rust_tokens(
                                        t_node.value,
                                        SETUP_RUST_TARGET_TOKEN_RE,
                                        "with.targets",
                                        rel,
                                        t_node.line,
                                        errors,
                                    )
                            if forbid_rust_in_job:
                                errors.append(
                                    f"{rel}:{u_node.line}: `setup-rust` is prohibited in a job with status-override `job.if`"
                                )
                            elif (
                                tc_ok
                                and comps_ok
                                and tgts_ok
                                and not bad_caller_keys
                                and not bad_with
                            ):
                                has_governed_rust = True
            else:
                if "dtolnay/rust-toolchain" in target.lower():
                    errors.append(
                        f"{rel}:{u_node.line}: third-party Rust toolchain action is prohibited: {target}"
                    )
                else:
                    m_ext = EXT_ACTION_RE.match(target)
                    if not m_ext or any(
                        seg in ("", ".", "..") for seg in m_ext.group(1).split("/")
                    ):
                        errors.append(
                            f"{rel}:{u_node.line}: external action must be a canonical `<owner>/<repo>[/<subpath>]@<40-hex>` reference without `.` or `..` segments: {target}"
                        )
                    else:
                        _check_external_action_inputs(
                            m_ext.group(1),
                            step.get("with"),
                            rel,
                            u_node.line,
                            errors,
                            allowed_matrix_keys=allowed_matrix_keys,
                        )

        if "run" in step:
            r_node = step["run"]
            if not isinstance(r_node, ScalarNode):
                errors.append(f"{rel}:{step_line}: `run` must be a scalar string")
                continue

            step_key = f"{rel.as_posix()}::{job_id}::{step_idx}"
            shell_label = "+".join(effective_shells)
            digest = _hash_run_step(shell_label, r_node.value)
            if recorded_run_digests is not None:
                recorded_run_digests[step_key] = digest
            if reviewed_run_digests is not None:
                expected_digest = reviewed_run_digests.get(step_key)
                if expected_digest != digest:
                    errors.append(
                        f"{rel}:{r_node.line}: unreviewed `run` step `{step_key}` (digest {digest[:12]}... != reviewed manifest)"
                    )

            if is_inline_rust_step:
                if forbid_rust_in_job:
                    errors.append(
                        f"{rel}:{step_line}: inline Rust setup is prohibited in a job with status-override `job.if`"
                    )
                elif _check_inline_rust_bootstrap_step(
                    step, rel, step_line, step_own_governed_rust, errors
                ):
                    has_governed_rust = True
            else:
                effective_env = dict(inherited_env)
                effective_env.update(_extract_scalar_env_dict(env_obj))
                for eff_sh in effective_shells:
                    _check_general_run_script(
                        r_node.value,
                        eff_sh,
                        has_governed_rust,
                        step_workdir,
                        effective_env,
                        allowed_matrix_keys,
                        allowed_needs_jobs,
                        rel,
                        r_node.line,
                        errors,
                    )
        elif has_rust_env_key:
            errors.append(
                f"{rel}:{step_line}: `RUST_TOOLCHAIN` env key is only permitted on a reviewed inline `run` step"
            )


def validate_workflow_doc(
    doc: dict[str, Any],
    rel: Path,
    hosted: dict[str, str],
    allowlist: set[str],
    rust: dict[str, str],
    errors: list[str],
    referenced_actions: set[str] | None = None,
    reviewed_run_digests: dict[str, str] | None = None,
    recorded_run_digests: dict[str, str] | None = None,
    referenced_workflows: set[str] | None = None,
) -> None:
    if referenced_actions is None:
        referenced_actions = set()
    if referenced_workflows is None:
        referenced_workflows = set()
    _check_env_map(doc.get("env"), rel, 1, rust, False, errors)
    wf_env = _extract_scalar_env_dict(doc.get("env"))
    wf_default_shell, wf_default_workdir = _check_defaults_block(
        doc.get("defaults"), rel, 1, errors
    )
    jobs = doc.get("jobs")
    if not isinstance(jobs, dict) or not jobs:
        errors.append(f"{rel}:1: workflow must define a non-empty `jobs` mapping")
        return

    for job_id, job in jobs.items():
        if not isinstance(job, dict):
            errors.append(f"{rel}:1: job {job_id!r} must be a mapping")
            continue
        job_line = next((v.line for v in job.values() if isinstance(v, ScalarNode)), 1)
        if "uses" in job:
            extra_rkeys = sorted(set(job.keys()) - ALLOWED_REUSABLE_JOB_KEYS)
            if extra_rkeys:
                errors.append(
                    f"{rel}:{job_line}: reusable workflow caller job {job_id!r} contains disallowed keys {extra_rkeys}"
                )
            r_strat = job.get("strategy")
            if isinstance(r_strat, dict) and "matrix" in r_strat:
                _validate_matrix_scalars(r_strat["matrix"], rel, job_line, errors)
            u_node = job["uses"]
            if not isinstance(u_node, ScalarNode):
                errors.append(
                    f"{rel}:{job_line}: reusable workflow `uses` in job {job_id!r} must be a scalar string"
                )
                continue
            u_val = u_node.value
            if u_val.startswith("./"):
                try:
                    wf_rel = _canonicalize_local_reusable_workflow(
                        u_val, rel, u_node.line
                    )
                    if wf_rel == rel.as_posix():
                        errors.append(
                            f"{rel}:{u_node.line}: workflow cannot call itself as a reusable workflow: {u_val}"
                        )
                    else:
                        referenced_workflows.add(wf_rel)
                except PinCheckError as exc:
                    errors.append(str(exc))
            else:
                if "dtolnay/rust-toolchain" in u_val.lower():
                    errors.append(
                        f"{rel}:{u_node.line}: third-party Rust toolchain reference is prohibited: {u_val}"
                    )
                else:
                    m_ext_wf = EXT_REUSABLE_WF_RE.match(u_val)
                    if (
                        not m_ext_wf
                        or "${{" in u_val
                        or "\\" in u_val
                        or any(
                            seg in ("", ".", "..")
                            for seg in m_ext_wf.group(1).split("/")
                        )
                    ):
                        errors.append(
                            f"{rel}:{u_node.line}: reusable workflow `uses` in job {job_id!r} must be canonical `./.github/workflows/<name>.yml` or `<owner>/<repo>/.github/workflows/<name>.yml@<40-hex>`: {u_val}"
                        )
                    elif m_ext_wf.group(1) not in ALLOWED_EXTERNAL_REUSABLE_WORKFLOWS:
                        errors.append(
                            f"{rel}:{u_node.line}: external reusable workflow `{u_val}` is not in `ALLOWED_EXTERNAL_REUSABLE_WORKFLOWS`"
                        )
            continue

        extra_jkeys = sorted(set(job.keys()) - ALLOWED_NORMAL_JOB_KEYS)
        if extra_jkeys:
            errors.append(
                f"{rel}:{job_line}: job {job_id!r} contains unsupported keys {extra_jkeys}"
            )

        if "continue-on-error" in job:
            errors.append(
                f"{rel}:{job_line}: job {job_id!r} `continue-on-error` is prohibited in governed workflows"
            )
        forbid_rust_in_job = False
        if "if" in job:
            jif_node = job["if"]
            if (
                not isinstance(jif_node, ScalarNode)
                or jif_node.value.strip() != "always()"
                or job_id != "platforms"
            ):
                got_jif = jif_node.value if isinstance(jif_node, ScalarNode) else None
                errors.append(
                    f"{rel}:{job_line}: `job.if` is only permitted as `always()` on the non-Rust `platforms` summary job, got {got_jif!r} on {job_id!r}"
                )
            forbid_rust_in_job = True

        strat = job.get("strategy")
        if strat is not None:
            if not isinstance(strat, dict):
                s_line = strat.line if isinstance(strat, ScalarNode) else job_line
                errors.append(
                    f"{rel}:{s_line}: job {job_id!r} `strategy` must be a mapping"
                )
            else:
                extra_skeys = set(strat.keys()) - {
                    "fail-fast",
                    "matrix",
                    "max-parallel",
                }
                if extra_skeys:
                    errors.append(
                        f"{rel}:{job_line}: job {job_id!r} `strategy` contains unsupported keys {sorted(extra_skeys)}"
                    )
                if "matrix" in strat:
                    _validate_matrix_scalars(strat["matrix"], rel, job_line, errors)

        runner_hints: set[str] = {"linux"}
        if "runs-on" not in job:
            errors.append(f"{rel}:{job_line}: job {job_id!r} is missing `runs-on`")
        else:
            ro_node = job["runs-on"]
            if not isinstance(ro_node, ScalarNode):
                errors.append(
                    f"{rel}:{job_line}: job {job_id!r} `runs-on` must be a scalar string (array/mapping syntax is refused)"
                )
            elif "${{" in ro_node.value:
                m_expr = MATRIX_EXPR_RE.match(ro_node.value)
                if not m_expr:
                    errors.append(
                        f"{rel}:{ro_node.line}: job {job_id!r} dynamic `runs-on` must be exact `${{{{ matrix.<key> }}}}`: {ro_node.value}"
                    )
                else:
                    mkey = m_expr.group(1)
                    mat = strat.get("matrix") if isinstance(strat, dict) else None
                    if not isinstance(mat, dict):
                        errors.append(
                            f"{rel}:{ro_node.line}: job {job_id!r} uses `matrix.{mkey}` without `strategy.matrix`"
                        )
                    else:
                        found_nodes: list[Any] = []
                        if mkey in mat:
                            axis = mat[mkey]
                            if isinstance(axis, list):
                                found_nodes.extend(axis)
                            else:
                                errors.append(
                                    f"{rel}:{ro_node.line}: `strategy.matrix.{mkey}` must be a list"
                                )
                        inc = mat.get("include")
                        if inc is not None:
                            if not isinstance(inc, list):
                                errors.append(
                                    f"{rel}:{ro_node.line}: `strategy.matrix.include` must be a list"
                                )
                            else:
                                for row in inc:
                                    if not isinstance(row, dict) or (
                                        mkey not in row and mkey not in mat
                                    ):
                                        errors.append(
                                            f"{rel}:{ro_node.line}: `strategy.matrix.include` entry in job {job_id!r} is missing `{mkey}`"
                                        )
                                    elif isinstance(row, dict) and mkey in row:
                                        found_nodes.append(row[mkey])
                        if not found_nodes:
                            errors.append(
                                f"{rel}:{ro_node.line}: job {job_id!r} `matrix.{mkey}` has zero runner values"
                            )
                        else:
                            runner_hints = {
                                n.value
                                for n in found_nodes
                                if isinstance(n, ScalarNode) and n.value
                            } or {"linux"}
                        for rnode in found_nodes:
                            _check_runner_node(
                                rnode, rel, ro_node.line, hosted, allowlist, errors
                            )
            else:
                runner_hints = {ro_node.value}
                _check_runner_node(
                    ro_node, rel, ro_node.line, hosted, allowlist, errors
                )

        container_img = ""
        if "container" in job:
            container_img = _check_container_spec(
                job["container"], rel, job_line, "container", errors
            )

        if "services" in job:
            svcs = job["services"]
            if not isinstance(svcs, dict):
                errors.append(
                    f"{rel}:{job_line}: `services` in job {job_id!r} must be a mapping"
                )
            else:
                for sname, sspec in svcs.items():
                    _check_container_spec(
                        sspec, rel, job_line, f"services.{sname}", errors
                    )

        _check_env_map(job.get("env"), rel, job_line, rust, False, errors)
        job_env = dict(wf_env)
        job_env.update(_extract_scalar_env_dict(job.get("env")))
        job_matrix_keys = _collect_matrix_keys(strat)
        job_matrix_values = _collect_matrix_values(strat)
        job_needs = _collect_needs_jobs(job.get("needs"))
        job_def_shell, job_def_workdir = _check_defaults_block(
            job.get("defaults"), rel, job_line, errors
        )
        explicit_def_shell = job_def_shell or wf_default_shell
        if explicit_def_shell is not None:
            effective_default_shells: tuple[str, ...] = (explicit_def_shell,)
        else:
            effective_default_shells = tuple(
                sorted({_infer_default_shell(rh) for rh in runner_hints})
            )
        effective_default_workdir = job_def_workdir or wf_default_workdir
        initial_has_governed_rust = (
            container_img in REVIEWED_RUST_CONTAINER_IMAGES and not forbid_rust_in_job
        )
        _check_steps(
            job.get("steps"),
            rel,
            job_id,
            job_line,
            rust,
            effective_default_shells,
            effective_default_workdir,
            initial_has_governed_rust,
            job_env,
            job_matrix_keys,
            job_matrix_values,
            job_needs,
            referenced_actions,
            reviewed_run_digests,
            recorded_run_digests,
            errors,
            forbid_rust_in_job=forbid_rust_in_job,
        )


def _validate_setup_rust_action_contract(
    doc: dict[str, Any],
    rel: Path,
    reviewed_run_digests: dict[str, str] | None,
    recorded_run_digests: dict[str, str] | None,
    errors: list[str],
) -> None:
    """Validate the complete `.github/actions/setup-rust/action.yml` contract with verbatim unstripped script comparison."""
    expected_top = {"name", "description", "inputs", "runs"}
    if set(doc.keys()) != expected_top:
        errors.append(
            f"{rel}:1: setup-rust top-level keys must be {sorted(expected_top)}, got {sorted(doc.keys())}"
        )
    inputs = doc.get("inputs")
    if not isinstance(inputs, dict) or set(inputs.keys()) != {
        "toolchain",
        "targets",
        "components",
    }:
        errors.append(
            f"{rel}:1: setup-rust `inputs` must define exact keys ['components', 'targets', 'toolchain']"
        )
    else:
        tc_in = inputs.get("toolchain")
        req_node = tc_in.get("required") if isinstance(tc_in, dict) else None
        if not isinstance(req_node, ScalarNode) or req_node.value != "true":
            errors.append(
                f"{rel}:1: setup-rust `inputs.toolchain.required` must be `true`"
            )

    runs = doc.get("runs")
    if not isinstance(runs, dict) or set(runs.keys()) != {"using", "steps"}:
        errors.append(
            f"{rel}:1: setup-rust `runs` must define exact keys ['steps', 'using']"
        )
        return
    using_node = runs.get("using")
    if not isinstance(using_node, ScalarNode) or using_node.value != "composite":
        errors.append(f"{rel}:1: setup-rust `runs.using` must be `composite`")
    steps = runs.get("steps")
    if not isinstance(steps, list) or len(steps) != 1 or not isinstance(steps[0], dict):
        errors.append(
            f"{rel}:1: setup-rust `runs.steps` must contain exactly 1 step mapping"
        )
        return

    step = steps[0]
    expected_step_keys = {"name", "shell", "env", "run"}
    if set(step.keys()) != expected_step_keys:
        errors.append(
            f"{rel}:1: setup-rust step keys must be {sorted(expected_step_keys)}, got {sorted(step.keys())}"
        )
    sh_node = step.get("shell")
    if not isinstance(sh_node, ScalarNode) or sh_node.value != "bash":
        errors.append(f"{rel}:1: setup-rust step `shell` must be `bash`")

    env_map = step.get("env")
    expected_env = {
        "INPUT_TOOLCHAIN": "${{ inputs.toolchain }}",
        "INPUT_TARGETS": "${{ inputs.targets }}",
        "INPUT_COMPONENTS": "${{ inputs.components }}",
    }
    if not isinstance(env_map, dict) or set(env_map.keys()) != set(expected_env.keys()):
        errors.append(
            f"{rel}:1: setup-rust step `env` keys must be {sorted(expected_env.keys())}"
        )
    else:
        for ek, expected_expr in expected_env.items():
            ev = env_map[ek]
            if not isinstance(ev, ScalarNode) or ev.value != expected_expr:
                got = ev.value if isinstance(ev, ScalarNode) else type(ev).__name__
                errors.append(
                    f"{rel}:1: setup-rust `env.{ek}` must equal {expected_expr!r}, got {got!r}"
                )

    r_node = step.get("run")
    if not isinstance(r_node, ScalarNode):
        errors.append(f"{rel}:1: setup-rust `run` must be a scalar script")
        return
    if "${{" in r_node.value:
        errors.append(
            f"{rel}:{r_node.line}: setup-rust `run` script must not contain inline `${{{{ ... }}}}` expressions"
        )
    if _raw_script_lines(r_node.value) != REVIEWED_SETUP_RUST_ACTION_RAW_LINES:
        errors.append(
            f"{rel}:1: setup-rust `run` script does not match verbatim reviewed template"
        )

    step_key = f"{rel.as_posix()}::composite::0"
    digest = _hash_run_step("bash", r_node.value)
    if recorded_run_digests is not None:
        recorded_run_digests[step_key] = digest
    if (
        reviewed_run_digests is not None
        and reviewed_run_digests.get(step_key) != digest
    ):
        errors.append(
            f"{rel}:{r_node.line}: unreviewed composite `run` step `{step_key}`"
        )


def validate_action_doc(
    doc: dict[str, Any],
    rel: Path,
    rust: dict[str, str],
    errors: list[str],
    referenced_actions: set[str] | None = None,
    reviewed_run_digests: dict[str, str] | None = None,
    recorded_run_digests: dict[str, str] | None = None,
) -> None:
    if referenced_actions is None:
        referenced_actions = set()
    if rel.parent.as_posix() not in ALLOWED_LOCAL_ACTIONS:
        errors.append(
            f"{rel}:1: local composite action directory `{rel.parent.as_posix()}` is not in allowlist {sorted(ALLOWED_LOCAL_ACTIONS)}"
        )
        return
    if rel.parent.as_posix() == SETUP_RUST_REL:
        if rel.name not in ("action.yml", "action.yaml"):
            errors.append(
                f"{rel}:1: unexpected YAML file in `{SETUP_RUST_REL}` (only `action.yml` or `action.yaml` is permitted)"
            )
            return
        _validate_setup_rust_action_contract(
            doc, rel, reviewed_run_digests, recorded_run_digests, errors
        )
        return

    runs = doc.get("runs")
    if not isinstance(runs, dict):
        errors.append(f"{rel}:1: action manifest must define a `runs` mapping")
        return
    using_node = runs.get("using")
    if not isinstance(using_node, ScalarNode) or using_node.value != "composite":
        line_no = using_node.line if isinstance(using_node, ScalarNode) else 1
        errors.append(f"{rel}:{line_no}: local actions must use `using: composite`")
        return
    _check_steps(
        runs.get("steps"),
        rel,
        "composite",
        using_node.line,
        rust,
        ("bash",),
        "",
        False,
        {},
        set(),
        {},
        set(),
        referenced_actions,
        reviewed_run_digests,
        recorded_run_digests,
        errors,
    )


def _write_reviewed_manifest(
    recorded_files: dict[str, str],
    recorded_steps: dict[str, str],
    recorded_delegated: dict[str, str],
) -> None:
    lines = [
        "# Reviewed SHA-256 digests of all GitHub Actions workflow/action files, `run:` steps,",
        "# and delegated `scripts/*` entry points.",
        "# Regenerate after reviewing workflow changes:",
        "#   python3 -I -B scripts/check-ci-pins.py bless-run-steps",
        "",
        "[files]",
    ]
    for fk in sorted(recorded_files.keys()):
        lines.append(f'"{fk}" = "{recorded_files[fk]}"')
    lines.extend(["", "[delegated_scripts]"])
    for dk in sorted(recorded_delegated.keys()):
        lines.append(f'"{dk}" = "{recorded_delegated[dk]}"')
    lines.extend(["", "[steps]"])
    for sk in sorted(recorded_steps.keys()):
        lines.append(f'"{sk}" = "{recorded_steps[sk]}"')
    lines.append("")
    REVIEWED_RUN_STEPS_PATH.write_bytes("\n".join(lines).encode("utf-8"))


def process_workflows(mode: str) -> None:
    hosted, allowlist, rust = load_pins()
    reviewed_files: dict[str, str] | None = None
    reviewed_steps: dict[str, str] | None = None
    reviewed_delegated: dict[str, str] | None = None
    if mode == "check":
        reviewed_files, reviewed_steps, reviewed_delegated = load_reviewed_manifest()
    recorded_files: dict[str, str] = {}
    recorded_steps: dict[str, str] = {}
    recorded_delegated: dict[str, str] = {}
    errors: list[str] = []

    for d_rel in HASHED_DELEGATED_SCRIPTS:
        d_path = ROOT / d_rel
        if not d_path.is_file():
            errors.append(f"missing delegated script `{d_rel}` on disk")
            continue
        d_bytes = d_path.read_bytes()
        if b"\r" in d_bytes:
            errors.append(
                f"{d_rel}:1: carriage return (CRLF/CR) line endings are not permitted in delegated CI script"
            )
        d_digest = _hash_raw_file(d_bytes)
        recorded_delegated[d_rel] = d_digest
        if reviewed_delegated is not None and reviewed_delegated.get(d_rel) != d_digest:
            errors.append(
                f"{d_rel}:1: unreviewed delegated file modification (raw SHA-256 {d_digest[:12]}... != reviewed manifest)"
            )
        try:
            d_text = d_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"{d_rel}:1: invalid UTF-8 in delegated file: {exc}")
            continue
        if FLOATING_RUST_RE.search(d_text) or RUST_PLUS_SELECTOR_RE.search(d_text):
            errors.append(
                f"{d_rel}:1: floating Rust bootstrap or `+toolchain` selector is prohibited in delegated build file"
            )
        if d_rel == "VERSION":
            if not SEMVER_RE.match(d_text.strip()):
                errors.append(
                    f"VERSION:1: VERSION must be exact `X.Y.Z` semver, got {d_text.strip()!r}"
                )
        elif d_rel == "bindings/typescript/package.json":
            try:
                pkg_obj = json.loads(d_text)
            except ValueError as exc:
                errors.append(f"{d_rel}:1: invalid JSON: {exc}")
                continue
            scripts_obj = pkg_obj.get("scripts") if isinstance(pkg_obj, dict) else None
            if scripts_obj != ALLOWED_TS_PACKAGE_SCRIPTS:
                errors.append(
                    f"{d_rel}:1: `scripts` in package.json do not match reviewed `ALLOWED_TS_PACKAGE_SCRIPTS`"
                )
    referenced_actions: set[str] = set()
    scanned_action_dirs: set[str] = set()
    action_manifests_by_dir: dict[str, list[str]] = {}
    referenced_workflows: set[str] = set()
    scanned_workflow_files: set[str] = set()

    yaml_files = sorted(WORKFLOWS_DIR.glob("*.yml")) + sorted(
        WORKFLOWS_DIR.glob("*.yaml")
    )
    if ACTIONS_DIR.is_dir():
        yaml_files += sorted(ACTIONS_DIR.rglob("*.yml")) + sorted(
            ACTIONS_DIR.rglob("*.yaml")
        )

    for path in yaml_files:
        rel = path.relative_to(ROOT)
        rel_posix = rel.as_posix()
        is_workflow = path.parent == WORKFLOWS_DIR
        if is_workflow:
            scanned_workflow_files.add(rel_posix)
        elif path.name in ("action.yml", "action.yaml"):
            dir_posix = rel.parent.as_posix()
            scanned_action_dirs.add(dir_posix)
            action_manifests_by_dir.setdefault(dir_posix, []).append(path.name)
            if len(action_manifests_by_dir[dir_posix]) > 1:
                errors.append(
                    f"{rel}:1: ambiguous local action manifests in `{dir_posix}` (both action.yml and action.yaml exist)"
                )
        else:
            errors.append(
                f"{rel}:1: unexpected YAML file under `.github/actions/` (only `action.yml` or `action.yaml` is permitted)"
            )
        raw_bytes = path.read_bytes()
        try:
            raw_text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            errors.append(
                f"{rel}:1: invalid UTF-8 bytes in workflow/action file: {exc}"
            )
            continue
        if b"\r" in raw_bytes:
            errors.append(
                f"{rel}:1: carriage return (CRLF/CR) line endings are not permitted in governed workflow/action YAML files"
            )
        for b_idx, b_val in enumerate(raw_bytes):
            if not (b_val in (9, 10, 13) or 0x20 <= b_val <= 0x7E):
                errors.append(
                    f"{rel}:1: non-ASCII or control byte 0x{b_val:02x} at byte offset {b_idx} is prohibited in governed workflow/action YAML files"
                )
                break
        lines = raw_text.splitlines(keepends=True)
        new_lines: list[str] = []
        changed = False

        for idx, raw_line in enumerate(lines, start=1):
            line = raw_line.rstrip("\r\n")
            nl = raw_line[len(line) :]
            m_sync = SYNC_LINE_RE.match(line)
            if m_sync:
                kind = m_sync.group("kind")
                key = m_sync.group("key")
                table = hosted if kind == "runner" else rust
                if key not in table:
                    errors.append(
                        f"{rel}:{idx}: unknown pin:{kind}={key} (not in config/ci/pins.toml)"
                    )
                    new_lines.append(raw_line)
                    continue
                expected = table[key]
                current = m_sync.group("val")
                if current != expected:
                    if mode == "sync" and is_workflow:
                        quote = m_sync.group("quote")
                        rebuilt = (
                            f"{m_sync.group('prefix')}{quote}{expected}{quote}"
                            f"{m_sync.group('ws')}# pin:{kind}={key}{nl}"
                        )
                        new_lines.append(rebuilt)
                        changed = True
                        continue
                    errors.append(
                        f"{rel}:{idx}: pin:{kind}={key} drift: got {current!r}, expected {expected!r}"
                    )
            elif MARKER_ANY_RE.search(line) and not line.lstrip().startswith("#"):
                errors.append(
                    f"{rel}:{idx}: malformed `# pin:` marker line: {line.strip()}"
                )
            new_lines.append(raw_line)

        if mode == "sync" and changed:
            raw_text = "".join(new_lines)
            raw_bytes = raw_text.encode("utf-8")
            path.write_bytes(raw_bytes)
            print(f"[sync] updated {rel}")

        file_digest = _hash_raw_file(raw_bytes)
        recorded_files[rel_posix] = file_digest
        if reviewed_files is not None and reviewed_files.get(rel_posix) != file_digest:
            errors.append(
                f"{rel}:1: unreviewed file modification (raw SHA-256 {file_digest[:12]}... != reviewed manifest)"
            )

        try:
            doc = parse_strict_yaml(raw_text, rel)
        except PinCheckError as exc:
            errors.append(str(exc))
            continue

        if is_workflow:
            validate_workflow_doc(
                doc,
                rel,
                hosted,
                allowlist,
                rust,
                errors,
                referenced_actions,
                reviewed_steps,
                recorded_steps,
                referenced_workflows,
            )
        else:
            validate_action_doc(
                doc,
                rel,
                rust,
                errors,
                referenced_actions,
                reviewed_steps,
                recorded_steps,
            )

    unscanned = referenced_actions - scanned_action_dirs
    for act_rel in sorted(unscanned):
        errors.append(
            f"referenced local action `./{act_rel}` was not scanned under `.github/actions/`"
        )
    unscanned_wfs = referenced_workflows - scanned_workflow_files
    for wf_rel in sorted(unscanned_wfs):
        errors.append(
            f"referenced local reusable workflow `./{wf_rel}` was not found in scanned `.github/workflows/` files"
        )

    if reviewed_files is not None and not errors:
        for stale_f in sorted(set(reviewed_files.keys()) - set(recorded_files.keys())):
            errors.append(
                f"stale reviewed file entry `{stale_f}` in config/ci/reviewed-run-steps.toml"
            )
    if reviewed_steps is not None and not errors:
        for stale_s in sorted(set(reviewed_steps.keys()) - set(recorded_steps.keys())):
            errors.append(
                f"stale reviewed step entry `{stale_s}` in config/ci/reviewed-run-steps.toml"
            )

    if errors:
        raise PinCheckError("\n".join(errors))

    if mode == "bless-run-steps":
        _write_reviewed_manifest(recorded_files, recorded_steps, recorded_delegated)
        print(
            f"[bless] wrote {len(recorded_files)} file digests, {len(recorded_delegated)} delegated-script digests, and {len(recorded_steps)} run-step digests to {REVIEWED_RUN_STEPS_PATH.relative_to(ROOT)}"
        )


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1] not in ("sync", "check", "bless-run-steps"):
        print(
            "usage: scripts/check-ci-pins.py <sync|check|bless-run-steps>",
            file=sys.stderr,
        )
        return 2
    mode = argv[1]
    try:
        process_workflows(mode)
    except PinCheckError as exc:
        print(f"error: CI pin check failed:\n{exc}", file=sys.stderr)
        return 1
    print(f"[ok] CI pins ({mode}) verified against config/ci/pins.toml")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
