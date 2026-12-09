#!/usr/bin/env python3
# SPDX-License-Identifier: MIT OR Apache-2.0
"""Synchronize and verify GitHub Actions runner labels, toolchains, and workflow pins.

Compatible with Python 3.9+ (uses stdlib `tomllib` on 3.11+ with a strict TOML
subset parser fallback on 3.9/3.10 for stock macOS `/usr/bin/python3`).

Control model:
  1. Digest manifest (`config/ci/reviewed-run-steps.toml`) + human diff review:
     - `[files]`: raw SHA-256 digests of every workflow and local composite action file
     - `[delegated_scripts]`: raw SHA-256 digests of Makefile, VERSION, package.json,
       and CI-invoked helper scripts
     - `[steps]`: raw unstripped SHA-256 digests of every `run:` step (effective
       shell + verbatim script text)
     Any edit to what CI executes requires a corresponding manifest update in the
     same reviewed diff.
  2. Closed, finite structural rules:
     - `config/ci/pins.toml` is the single source of truth for `[runners.hosted]`,
       `[runners].estate_allowlist`, and `[rust]` (`msrv`, `stable`, `container`),
       synchronized with `Cargo.toml` `workspace.package.rust-version` and
       `# pin:(runner|rust)=<key>` workflow comments.
     - Refuses symlinks, CRLF/CR line endings, non-ASCII/control bytes in governed
       YAML, floating/retired runner labels, dynamic `fromJSON` matrices, floating
       Rust toolchains/`+channel` selectors, `continue-on-error`, and shell-startup
       environment overrides (`BASH_ENV`, `LD_PRELOAD`, `PATH`, etc.).
     - External `step.uses` must be 40-hex SHA-pinned from `ALLOWED_EXTERNAL_ACTIONS`
       (refusing `NODE20_DENYLIST`, `docker://`, and `dtolnay/rust-toolchain`), with
       `persist-credentials: false` required on every `actions/checkout` step.
     - Local composite actions must belong to `ALLOWED_LOCAL_ACTIONS`, and job-level
       reusable workflow calls must be canonical `./.github/workflows/<name>.yml`
       files scanned in the repository (without `secrets` or `with` pass-through;
       `ALLOWED_EXTERNAL_REUSABLE_WORKFLOWS` is empty).
     - Job `container` and `services` images must carry `@sha256:<64-hex>` digests
       (no `:latest`) from `ALLOWED_CONTAINER_IMAGES`, without host volume/env mounts.

Stated scope limit:
  - Test-job OS package commands (`apt-get install -y musl-tools` in `ci.yml`,
    `apk add` in `typescript-bindings.yml`) are not version-pinned in this slice;
    changes to them are gated by `[files]` and `[steps]` digest review.

Modes:
  sync             propagate `config/ci/pins.toml` to `# pin:(runner|rust)=<key>`
                   lines across `.github/workflows/*.yml`, then validate closed rules
  bless-run-steps  validate closed rules and regenerate
                   `config/ci/reviewed-run-steps.toml` (author-invoked; never in CI)
  check            validate all closed rules and verify exact raw `[files]`,
                   `[delegated_scripts]`, and `[steps]` SHA-256 digests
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
import re  # noqa: E402
from pathlib import Path  # noqa: E402
from typing import Any  # noqa: E402

try:  # Python 3.11+
    import tomllib as _tomllib  # type: ignore[import-not-found]
except ModuleNotFoundError:  # Python 3.9 / 3.10 fallback
    _tomllib = None  # type: ignore[assignment]

ROOT = Path(__file__).resolve().parent.parent
PINS_REL = "config/ci/pins.toml"
REVIEWED_MANIFEST_REL = "config/ci/reviewed-run-steps.toml"
CARGO_TOML_REL = "Cargo.toml"
SETUP_RUST_REL = ".github/actions/setup-rust"

ALLOWED_LOCAL_ACTIONS = frozenset({SETUP_RUST_REL})
ALLOWED_EXTERNAL_REUSABLE_WORKFLOWS: frozenset[str] = frozenset()

ALLOWED_CONTAINER_IMAGES = frozenset(
    {
        "ghcr.io/fulmenhq/goneat-tools-runner-glibc:v0.5.17@sha256:4158bc8fd7af37c6cba5a8d88529e05528a83db89a2f51217a2f1576a45e87d6",
        "ghcr.io/fulmenhq/sbom-tools:v0.5.16@sha256:b873d97b18f9b6b06faff990009e5198379fdab16c1fbc8c1fe4b0c0e351ac1b",
        "node:22.23.4-alpine@sha256:fe4f6d74e20370acb04ad889077d14d0f64a9c8ea6a42bc60cddf1e844699914",
    }
)
ALLOWED_CONTAINER_KEYS = frozenset({"image", "options"})

ALLOWED_EXTERNAL_ACTIONS = frozenset(
    {
        "actions/checkout",
        "actions/download-artifact",
        "actions/setup-go",
        "actions/setup-node",
        "actions/upload-artifact",
        "golangci/golangci-lint-action",
        "goto-bus-stop/setup-zig",
        "msys2/setup-msys2",
    }
)

# Known deprecated Node 20 action commit pins.
NODE20_DENYLIST = frozenset(
    {
        "actions/checkout@11d5960a326750d5838078e36cf38b85af677262",
        "actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02",
    }
)

HASHED_DELEGATED_SCRIPTS: tuple[str, ...] = (
    "Makefile",
    "VERSION",
    "bindings/typescript/package.json",
    "bindings/typescript/scripts/augment-types.mjs",
    "bindings/typescript/scripts/check-export-drift.mjs",
    "bindings/typescript/scripts/check-pack.mjs",
    "bindings/typescript/scripts/platform-packages.test.mjs",
    "bindings/typescript/scripts/set-platform-packages.js",
    "bindings/typescript/scripts/verify-platform-packages.js",
    "scripts/check-ci-pins.py",
    "scripts/check-npm-trust.mjs",
    "scripts/check-npm-trust.test.mjs",
    "scripts/check-npm-trusted-publish-runtime.sh",
    "scripts/check-planning-hygiene.sh",
    "scripts/ci-extract-yamlprims.py",
    "scripts/ci-install-decernor.sh",
    "scripts/ci-install-yamlprims.sh",
    "scripts/content-check.py",
    "scripts/deps-check.sh",
    "scripts/dogfood/cli-matrix.sh",
    "scripts/npm-release.mjs",
    "scripts/npm-release.test.mjs",
    "scripts/release-decernor.sh",
    "scripts/release-gh.sh",
    "scripts/release-guard-tag-version.sh",
    "scripts/release-integrity.mjs",
    "scripts/release-integrity.test.mjs",
    "scripts/release-materialize-tag-messages.mjs",
    "scripts/release-restore-tag-ref.sh",
    "scripts/release-source-check.py",
    "scripts/release-stage-published.sh",
    "scripts/release-tag-common.sh",
    "scripts/release-tag-set.mjs",
    "scripts/release-validate-pin.sh",
    "scripts/release-workflow-pin.py",
    "scripts/strip-ffi-bitcode.sh",
    "scripts/test_check_ci_pins.py",
    "scripts/verify-pinned-tag.sh",
    "scripts/verify-public-keys.sh",
    "scripts/verify-signatures.sh",
    "scripts/version-pack.mjs",
    "scripts/version-pack.test.mjs",
    "scripts/workflow-permissions.test.sh",
    "scripts/workflow_yaml.py",
    "scripts/yaml_json.py",
)
SELF_CHECKER_SCRIPTS = frozenset(
    {"scripts/check-ci-pins.py", "scripts/test_check_ci_pins.py"}
)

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
ALLOWED_REUSABLE_JOB_KEYS = frozenset({"name", "needs", "permissions", "uses"})
ALLOWED_SHELLS = frozenset({"bash", "sh", "pwsh", "msys2 {0}"})
ALLOWED_CHECKOUT_WITH_KEYS = frozenset({"fetch-depth", "persist-credentials", "ref"})
ALLOWED_SETUP_RUST_CALLER_KEYS = frozenset({"name", "id", "uses", "with"})
ALLOWED_SETUP_RUST_WITH_KEYS = frozenset({"toolchain", "targets", "components"})

DISALLOWED_RUNNER_LABELS = frozenset(
    {
        "ubuntu-latest",
        "macos-latest",
        "macos-13",
        "macos-14",
        "windows-latest",
    }
)

SHELL_STARTUP_ENV_KEYS = frozenset(
    {
        "BASH_ENV",
        "BASHOPTS",
        "CDPATH",
        "DYLD_FALLBACK_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "DYLD_LIBRARY_PATH",
        "ENV",
        "IFS",
        "LD_LIBRARY_PATH",
        "LD_PRELOAD",
        "NODE_OPTIONS",
        "PATH",
        "PROMPT_COMMAND",
        "PS4",
        "PYTHONHOME",
        "PYTHONPATH",
        "PYTHONSTARTUP",
        "SHELLOPTS",
    }
)
SEMVER_PINNED_ENV_KEYS = frozenset({"CARGO_AUDIT_VERSION", "CBINDGEN_VERSION"})
RUST_PINNED_ENV_KEYS = frozenset({"EXPECTED_RUSTC", "RUST_TOOLCHAIN"})

REQUIRED_RUST_PIN_KEYS = ("msrv", "stable", "container")

SEMVER_RE = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
V_SEMVER_RE = re.compile(r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
MATRIX_VALUE_RE = re.compile(r"^[A-Za-z0-9_.-]*$")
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
DIGEST_RE = re.compile(r"@sha256:[0-9a-f]{64}$")
CONTAINER_OPTIONS_RE = re.compile(r"^--user\s+(?:root|[0-9]+(?::[0-9]+)?)$")
MATRIX_EXPR_RE = re.compile(r"^\$\{\{\s*matrix\.([A-Za-z0-9_-]+)\s*\}\}$")
GHA_EXPR_RE = re.compile(r"\$\{\{(.*?)\}\}", re.DOTALL)
LITERAL_BLOCK_RE = re.compile(r"^\|[+-]?$")
FOLDED_BLOCK_RE = re.compile(r"^>.*$")
SETUP_RUST_COMP_TOKEN_RE = re.compile(r"^[a-z0-9]+(-[a-z0-9_]+)*$")
SETUP_RUST_TARGET_TOKEN_RE = re.compile(r"^[a-z0-9_]+(-[a-z0-9_.-]+)+$")
MACOSX_TARGET_RE = re.compile(r"^[0-9]+\.[0-9]+$")

FLOATING_RUST_RE = re.compile(
    r"(?:dtolnay/rust-toolchain|https?://sh\.rustup\.rs\b|"
    r"--default-toolchain(?:\s+|=)['\"]?(?:stable|beta|nightly)(?:-[A-Za-z0-9._-]+)?\b|"
    r"\brustup\s+(?:toolchain\s+install|default|install|run|update)\s+['\"]?(?:stable|beta|nightly)(?:-[A-Za-z0-9._-]+)?\b|"
    r"\bRUSTUP_TOOLCHAIN=['\"]?(?:stable|beta|nightly)(?:-[A-Za-z0-9._-]+)?\b)",
    re.IGNORECASE,
)
RUST_PLUS_SELECTOR_RE = re.compile(
    r"(?:^|[\s;|&(/])(?:cargo|rustc|rustdoc|rustfmt|clippy-driver)(?:\.exe)?\s+\+[A-Za-z0-9._${}-]+",
    re.IGNORECASE,
)


class PinCheckError(Exception):
    pass


def _check_rel_no_symlinks(root: Path, rel: str) -> Path:
    if root.is_symlink():
        raise PinCheckError(f"symlink repository root is not permitted: {root}")
    cur = root
    for part in Path(rel).parts:
        cur = cur / part
        if cur.is_symlink():
            raise PinCheckError(f"symlink is not permitted in governed path: {rel}")
    return cur


def _validate_tree_no_symlinks(root: Path) -> None:
    for rel in (
        CARGO_TOML_REL,
        "config",
        "config/ci",
        PINS_REL,
        ".github",
        ".github/workflows",
    ):
        _check_rel_no_symlinks(root, rel)
    if (root / REVIEWED_MANIFEST_REL).exists() or (
        root / REVIEWED_MANIFEST_REL
    ).is_symlink():
        _check_rel_no_symlinks(root, REVIEWED_MANIFEST_REL)
    for d_rel in HASHED_DELEGATED_SCRIPTS:
        if (root / d_rel).exists() or (root / d_rel).is_symlink():
            _check_rel_no_symlinks(root, d_rel)
    for sub in (".github/actions", ".github/workflows"):
        base = root / sub
        if base.is_symlink():
            raise PinCheckError(f"symlink is not permitted in governed path: {sub}")
        if not base.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            parent = Path(dirpath)
            if parent.is_symlink():
                rel_p = parent.relative_to(root).as_posix()
                raise PinCheckError(
                    f"symlink is not permitted in governed path: {rel_p}"
                )
            for name in list(dirnames) + list(filenames):
                cand = parent / name
                if cand.is_symlink():
                    rel_c = cand.relative_to(root).as_posix()
                    raise PinCheckError(
                        f"symlink is not permitted in governed path: {rel_c}"
                    )


def _loads_toml_fallback(text: str) -> dict[str, Any]:
    """Strict TOML subset parser for Python 3.9/3.10 covering pins.toml, Cargo.toml, and reviewed-run-steps.toml."""
    if "\r" in text:
        for idx, ch in enumerate(text):
            if ch == "\r" and (idx + 1 >= len(text) or text[idx + 1] != "\n"):
                raise PinCheckError("bare carriage return in TOML input")

    for line_no, raw in enumerate(text.splitlines(), start=1):
        for ch in raw:
            code = ord(ch)
            if (code < 0x20 and ch != "\t") or code == 0x7F:
                raise PinCheckError(
                    f"TOML line {line_no}: control character 0x{code:02x} is not permitted"
                )

    def strip_comment(s: str, line_no: int) -> str:
        in_dq = False
        in_sq = False
        esc = False
        for idx, ch in enumerate(s):
            if in_dq:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_dq = False
            elif in_sq:
                if ch == "'":
                    in_sq = False
            else:
                if ch == '"':
                    in_dq = True
                elif ch == "'":
                    in_sq = True
                elif ch == "#":
                    return s[:idx]
        if in_dq or in_sq:
            raise PinCheckError(f"TOML line {line_no}: unclosed string literal")
        return s

    cleaned_lines: list[tuple[int, str]] = []
    for line_no, raw in enumerate(text.splitlines(), start=1):
        sc = strip_comment(raw, line_no).strip(" \t")
        if sc:
            cleaned_lines.append((line_no, sc))

    def parse_string(tok: str, line_no: int) -> str:
        if len(tok) >= 2 and tok[0] == '"' and tok[-1] == '"':
            if tok.startswith('"""'):
                raise PinCheckError(
                    f"TOML line {line_no}: multiline strings are not supported"
                )
            inner = tok[1:-1]
            out: list[str] = []
            i = 0
            while i < len(inner):
                ch = inner[i]
                if ch == '"':
                    raise PinCheckError(
                        f"TOML line {line_no}: unescaped quote in string"
                    )
                if ch == "\\":
                    i += 1
                    if i >= len(inner):
                        raise PinCheckError(
                            f"TOML line {line_no}: trailing backslash in string"
                        )
                    esc_c = inner[i]
                    escapes = {
                        '"': '"',
                        "\\": "\\",
                        "n": "\n",
                        "r": "\r",
                        "t": "\t",
                        "b": "\b",
                        "f": "\f",
                    }
                    if esc_c not in escapes:
                        raise PinCheckError(
                            f"TOML line {line_no}: unsupported escape \\{esc_c}"
                        )
                    out.append(escapes[esc_c])
                else:
                    out.append(ch)
                i += 1
            return "".join(out)
        if len(tok) >= 2 and tok[0] == "'" and tok[-1] == "'":
            if tok.startswith("'''") or "'" in tok[1:-1]:
                raise PinCheckError(f"TOML line {line_no}: invalid literal string")
            return tok[1:-1]
        raise PinCheckError(f"TOML line {line_no}: invalid string value {tok!r}")

    def split_top_level(inner: str, sep: str, line_no: int) -> list[str]:
        parts: list[str] = []
        buf: list[str] = []
        in_dq = False
        in_sq = False
        esc = False
        depth = 0
        for ch in inner:
            if in_dq:
                buf.append(ch)
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_dq = False
            elif in_sq:
                buf.append(ch)
                if ch == "'":
                    in_sq = False
            else:
                if ch == '"':
                    in_dq = True
                    buf.append(ch)
                elif ch == "'":
                    in_sq = True
                    buf.append(ch)
                elif ch in ("[", "{"):
                    depth += 1
                    buf.append(ch)
                elif ch in ("]", "}"):
                    depth -= 1
                    if depth < 0:
                        raise PinCheckError(
                            f"TOML line {line_no}: unbalanced bracket/brace"
                        )
                    buf.append(ch)
                elif ch == sep and depth == 0:
                    parts.append("".join(buf).strip(" \t"))
                    buf = []
                else:
                    buf.append(ch)
        if in_dq or in_sq or depth != 0:
            raise PinCheckError(
                f"TOML line {line_no}: unclosed quote or collection in {inner!r}"
            )
        tail = "".join(buf).strip(" \t")
        if tail or parts:
            parts.append(tail)
        return parts

    def parse_key_path(raw_key: str, line_no: int) -> list[str]:
        segs = split_top_level(raw_key, ".", line_no)
        if not segs or any(not s for s in segs):
            raise PinCheckError(
                f"TOML line {line_no}: empty key segment in {raw_key!r}"
            )
        out_segs: list[str] = []
        for s in segs:
            if (s.startswith('"') and s.endswith('"')) or (
                s.startswith("'") and s.endswith("'")
            ):
                out_segs.append(parse_string(s, line_no))
            elif re.match(r"^[A-Za-z0-9_-]+$", s):
                out_segs.append(s)
            else:
                raise PinCheckError(f"TOML line {line_no}: invalid bare key {s!r}")
        return out_segs

    def parse_val(tok: str, line_no: int) -> Any:
        tok = tok.strip(" \t")
        if not tok:
            raise PinCheckError(f"TOML line {line_no}: missing value")
        if tok[0] in ('"', "'"):
            return parse_string(tok, line_no)
        if tok in ("true", "false"):
            return tok == "true"
        if re.match(r"^[+-]?[0-9]+$", tok):
            return int(tok)
        if tok.startswith("[") and tok.endswith("]"):
            inner = tok[1:-1].strip(" \t")
            if not inner:
                return []
            items = split_top_level(inner, ",", line_no)
            if items and items[-1] == "":
                items = items[:-1]
            if any(it == "" for it in items):
                raise PinCheckError(f"TOML line {line_no}: empty array element")
            return [parse_val(it, line_no) for it in items]
        if tok.startswith("{") and tok.endswith("}"):
            inner = tok[1:-1].strip(" \t")
            res: dict[str, Any] = {}
            if not inner:
                return res
            entries = split_top_level(inner, ",", line_no)
            if any(e == "" for e in entries):
                raise PinCheckError(
                    f"TOML line {line_no}: trailing or empty entry in inline table"
                )
            for entry in entries:
                kv = split_top_level(entry, "=", line_no)
                if len(kv) < 2:
                    raise PinCheckError(
                        f"TOML line {line_no}: invalid inline table entry {entry!r}"
                    )
                k_segs = parse_key_path(kv[0], line_no)
                v_str = entry[len(kv[0]) :].lstrip(" \t")[1:].strip(" \t")
                cur = res
                for seg in k_segs[:-1]:
                    nxt = cur.get(seg)
                    if nxt is None:
                        nxt = {}
                        cur[seg] = nxt
                    elif not isinstance(nxt, dict):
                        raise PinCheckError(
                            f"TOML line {line_no}: key conflict on {seg!r}"
                        )
                    cur = nxt
                leaf = k_segs[-1]
                if leaf in cur:
                    raise PinCheckError(
                        f"TOML line {line_no}: duplicate inline table key {leaf!r}"
                    )
                cur[leaf] = parse_val(v_str, line_no)
            return res
        raise PinCheckError(f"TOML line {line_no}: unsupported value {tok!r}")

    def find_key_eq_pos(s: str, line_no: int) -> int:
        in_dq = False
        in_sq = False
        esc = False
        for i, ch in enumerate(s):
            if in_dq:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_dq = False
            elif in_sq:
                if ch == "'":
                    in_sq = False
            else:
                if ch == '"':
                    in_dq = True
                elif ch == "'":
                    in_sq = True
                elif ch == "=":
                    return i
        raise PinCheckError(f"TOML line {line_no}: expected `key = value`")

    def collection_balance(s: str) -> int:
        in_dq = False
        in_sq = False
        esc = False
        depth = 0
        for ch in s:
            if in_dq:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_dq = False
            elif in_sq:
                if ch == "'":
                    in_sq = False
            else:
                if ch == '"':
                    in_dq = True
                elif ch == "'":
                    in_sq = True
                elif ch in ("[", "{"):
                    depth += 1
                elif ch in ("]", "}"):
                    depth -= 1
        return depth

    root: dict[str, Any] = {}
    explicit_tables: set[tuple[str, ...]] = set()
    closed_inline_tables: set[tuple[str, ...]] = set()
    cur_table = root
    cur_prefix: tuple[str, ...] = ()

    idx = 0
    while idx < len(cleaned_lines):
        line_no, line = cleaned_lines[idx]
        if line.startswith("[["):
            raise PinCheckError(
                f"TOML line {line_no}: array-of-tables `[[...]]` is not supported"
            )
        if line.startswith("["):
            if not line.endswith("]"):
                raise PinCheckError(
                    f"TOML line {line_no}: unclosed table header {line!r}"
                )
            t_segs = tuple(parse_key_path(line[1:-1].strip(" \t"), line_no))
            if t_segs in explicit_tables or t_segs in closed_inline_tables:
                raise PinCheckError(
                    f"TOML line {line_no}: duplicate table header [{'.'.join(t_segs)}]"
                )
            explicit_tables.add(t_segs)
            cur = root
            for depth_i, seg in enumerate(t_segs):
                sub_path = t_segs[: depth_i + 1]
                if sub_path in closed_inline_tables:
                    raise PinCheckError(
                        f"TOML line {line_no}: cannot extend inline table {seg!r}"
                    )
                nxt = cur.get(seg)
                if nxt is None:
                    nxt = {}
                    cur[seg] = nxt
                elif not isinstance(nxt, dict):
                    raise PinCheckError(
                        f"TOML line {line_no}: table [{'.'.join(t_segs)}] conflicts with scalar {seg!r}"
                    )
                cur = nxt
            cur_table = cur
            cur_prefix = t_segs
            idx += 1
            continue

        eq_pos = find_key_eq_pos(line, line_no)
        key_raw = line[:eq_pos].strip(" \t")
        k_segs = parse_key_path(key_raw, line_no)
        rhs = line[eq_pos + 1 :].strip(" \t")

        while rhs.startswith(("[", "{")) and collection_balance(rhs) > 0:
            idx += 1
            if idx >= len(cleaned_lines):
                raise PinCheckError(
                    f"TOML line {line_no}: unclosed multiline collection value"
                )
            _, next_l = cleaned_lines[idx]
            rhs = f"{rhs} {next_l}"

        val = parse_val(rhs, line_no)
        cur = cur_table
        for depth_i, seg in enumerate(k_segs[:-1]):
            sub_path = cur_prefix + tuple(k_segs[: depth_i + 1])
            if sub_path in closed_inline_tables:
                raise PinCheckError(
                    f"TOML line {line_no}: cannot modify inline table {seg!r}"
                )
            nxt = cur.get(seg)
            if nxt is None:
                nxt = {}
                cur[seg] = nxt
            elif not isinstance(nxt, dict):
                raise PinCheckError(
                    f"TOML line {line_no}: dotted key conflicts with scalar {seg!r}"
                )
            cur = nxt
        leaf = k_segs[-1]
        leaf_path = cur_prefix + tuple(k_segs)
        if leaf in cur:
            raise PinCheckError(f"TOML line {line_no}: duplicate key {leaf!r}")
        cur[leaf] = val
        if isinstance(val, dict):
            closed_inline_tables.add(leaf_path)
        idx += 1

    return root


def loads_toml(text: str) -> dict[str, Any]:
    if _tomllib is not None:
        try:
            return _tomllib.loads(text)
        except Exception as exc:
            raise PinCheckError(f"TOML parse error: {exc}") from exc
    return _loads_toml_fallback(text)


@dataclass
class ScalarNode:
    value: str
    line: int
    comment: str = ""

    @property
    def pin_marker(self) -> tuple[str, str] | None:
        if not self.comment:
            return None
        m = PIN_COMMENT_RE.match(self.comment.strip())
        if not m:
            return None
        return m.group(1), m.group(2)


def _hash_run_step(effective_shell: str, script: str) -> str:
    payload = f"shell={effective_shell}\n{script}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _hash_raw_file(raw_bytes: bytes) -> str:
    return hashlib.sha256(raw_bytes).hexdigest()


def load_reviewed_manifest(
    root: Path = ROOT,
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    manifest_path = root / REVIEWED_MANIFEST_REL
    if not manifest_path.is_file():
        raise PinCheckError(
            f"missing {REVIEWED_MANIFEST_REL} (run `python3 -I -B scripts/check-ci-pins.py bless-run-steps`)"
        )
    data = loads_toml(manifest_path.read_bytes().decode("utf-8"))
    unknown_tables = sorted(set(data.keys()) - {"files", "delegated_scripts", "steps"})
    if unknown_tables:
        raise PinCheckError(
            f"{REVIEWED_MANIFEST_REL}: unexpected top-level keys {unknown_tables}"
        )
    files = data.get("files", {})
    steps = data.get("steps", {})
    delegated = data.get("delegated_scripts", {})
    if (
        not isinstance(files, dict)
        or not files
        or not all(
            isinstance(k, str) and isinstance(v, str) and HEX64_RE.match(v)
            for k, v in files.items()
        )
    ):
        raise PinCheckError(
            f"{REVIEWED_MANIFEST_REL}: [files] must map workflow/action paths to 64-hex SHA-256 digests"
        )
    if (
        not isinstance(steps, dict)
        or not steps
        or not all(
            isinstance(k, str) and isinstance(v, str) and HEX64_RE.match(v)
            for k, v in steps.items()
        )
    ):
        raise PinCheckError(
            f"{REVIEWED_MANIFEST_REL}: [steps] must map step IDs to 64-hex SHA-256 digests"
        )
    if (
        not isinstance(delegated, dict)
        or set(delegated.keys()) != set(HASHED_DELEGATED_SCRIPTS)
        or not all(
            isinstance(k, str) and isinstance(v, str) and HEX64_RE.match(v)
            for k, v in delegated.items()
        )
    ):
        raise PinCheckError(
            f"{REVIEWED_MANIFEST_REL}: [delegated_scripts] must map {list(HASHED_DELEGATED_SCRIPTS)} to 64-hex SHA-256 digests"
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


def load_pins(root: Path = ROOT) -> tuple[dict[str, str], set[str], dict[str, str]]:
    pins_path = root / PINS_REL
    cargo_toml_path = root / CARGO_TOML_REL
    if not pins_path.is_file():
        raise PinCheckError(f"missing {PINS_REL}")
    if not cargo_toml_path.is_file():
        raise PinCheckError(f"missing {CARGO_TOML_REL}")
    data = loads_toml(pins_path.read_text(encoding="utf-8"))
    runners = data.get("runners", {})
    hosted = runners.get("hosted", {})
    raw_allowlist = runners.get("estate_allowlist", [])
    if not isinstance(raw_allowlist, list) or not all(
        isinstance(x, str) for x in raw_allowlist
    ):
        raise PinCheckError(
            "config/ci/pins.toml: [runners].estate_allowlist must be a list of strings"
        )
    allowlist = set(raw_allowlist)
    rust = data.get("rust", {})

    if (
        not isinstance(hosted, dict)
        or not hosted
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in hosted.items())
    ):
        raise PinCheckError(
            "config/ci/pins.toml: [runners.hosted] must map keys to runner strings"
        )
    for key, val in hosted.items():
        if val in DISALLOWED_RUNNER_LABELS:
            raise PinCheckError(
                f"config/ci/pins.toml: hosted runner {key}={val!r} uses floating/retired label"
            )
    for r_label in allowlist:
        if r_label in DISALLOWED_RUNNER_LABELS:
            raise PinCheckError(
                f"config/ci/pins.toml: estate_allowlist entry {r_label!r} uses floating/retired label"
            )

    if not isinstance(rust, dict):
        raise PinCheckError("config/ci/pins.toml: [rust] must be a table")
    for k in REQUIRED_RUST_PIN_KEYS:
        v = rust.get(k)
        if not isinstance(v, str) or not SEMVER_RE.match(v):
            raise PinCheckError(
                f"config/ci/pins.toml: [rust].{k}={v!r} must be exact X.Y.Z semver"
            )
    for k, v in rust.items():
        if not isinstance(k, str) or not isinstance(v, str) or not SEMVER_RE.match(v):
            raise PinCheckError(
                f"config/ci/pins.toml: [rust].{k}={v!r} must be exact X.Y.Z semver"
            )

    cargo_data = loads_toml(cargo_toml_path.read_text(encoding="utf-8"))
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


def _has_clean_rel_path(val: str) -> bool:
    if not val or "\\" in val or val.startswith(("/", "~")):
        return False
    scrubbed = GHA_EXPR_RE.sub("EXPR", val)
    return not any(seg in ("", ".", "..") for seg in scrubbed.strip("/").split("/"))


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
) -> str | None:
    if defaults_obj is None:
        return None
    if not isinstance(defaults_obj, dict):
        line_no = (
            defaults_obj.line if isinstance(defaults_obj, ScalarNode) else ctx_line
        )
        errors.append(f"{rel}:{line_no}: `defaults` must be a mapping")
        return None
    extra = set(defaults_obj.keys()) - {"run"}
    if extra:
        errors.append(f"{rel}:{ctx_line}: unsupported `defaults` keys: {sorted(extra)}")
    run_def = defaults_obj.get("run")
    if run_def is None:
        return None
    if not isinstance(run_def, dict):
        line_no = run_def.line if isinstance(run_def, ScalarNode) else ctx_line
        errors.append(f"{rel}:{line_no}: `defaults.run` must be a mapping")
        return None
    extra_run = set(run_def.keys()) - {"shell", "working-directory"}
    if extra_run:
        errors.append(
            f"{rel}:{ctx_line}: unsupported `defaults.run` keys: {sorted(extra_run)}"
        )
    def_shell: str | None = None
    if "shell" in run_def:
        def_shell = _check_shell_node(
            run_def["shell"], rel, ctx_line, "defaults.run.shell", errors
        )
    if "working-directory" in run_def:
        wd_node = run_def["working-directory"]
        if not isinstance(wd_node, ScalarNode) or not _has_clean_rel_path(
            wd_node.value
        ):
            wd_line = wd_node.line if isinstance(wd_node, ScalarNode) else ctx_line
            errors.append(
                f"{rel}:{wd_line}: `defaults.run.working-directory` must be a clean relative path"
            )
    return def_shell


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
            f"{rel}:{node.line}: {label}={node.value!r} must carry `# pin:rust=<key>`"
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
) -> None:
    if not isinstance(spec, dict):
        line_no = spec.line if isinstance(spec, ScalarNode) else ctx_line
        errors.append(
            f"{rel}:{line_no}: `{field_name}` must be a mapping with a digest-pinned `image:` key (string shorthand is refused)"
        )
        return
    unknown_keys = set(spec.keys()) - ALLOWED_CONTAINER_KEYS
    if unknown_keys:
        errors.append(
            f"{rel}:{ctx_line}: `{field_name}` contains unsupported keys {sorted(unknown_keys)} (only `image` and `options` are permitted)"
        )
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


def _check_env_map(
    env_obj: Any,
    rel: Path,
    ctx_line: int,
    rust: dict[str, str],
    errors: list[str],
) -> None:
    if env_obj is None or (isinstance(env_obj, ScalarNode) and env_obj.value == ""):
        return
    if not isinstance(env_obj, dict):
        line_no = env_obj.line if isinstance(env_obj, ScalarNode) else ctx_line
        errors.append(f"{rel}:{line_no}: `env` must be a mapping")
        return

    seen_upper: set[str] = set()
    for ek, ev in env_obj.items():
        ev_line = ev.line if isinstance(ev, ScalarNode) else ctx_line
        ek_up = ek.upper()
        if ek_up in seen_upper:
            errors.append(f"{rel}:{ev_line}: case-colliding duplicate `env` key {ek!r}")
            continue
        seen_upper.add(ek_up)

        if ek_up in SHELL_STARTUP_ENV_KEYS or ek_up.startswith("BASH_FUNC_"):
            errors.append(
                f"{rel}:{ev_line}: `env.{ek}` overrides shell/loader startup state and is prohibited"
            )
            continue

        if not isinstance(ev, ScalarNode):
            errors.append(f"{rel}:{ev_line}: `env.{ek}` value must be a scalar string")
            continue

        if ek in RUST_PINNED_ENV_KEYS:
            _check_rust_pin_node(ev, rel, ctx_line, rust, errors, f"env.{ek}")
        elif ek in SEMVER_PINNED_ENV_KEYS:
            if not SEMVER_RE.match(ev.value):
                errors.append(
                    f"{rel}:{ev_line}: `env.{ek}` must be an exact X.Y.Z semver version pin, got {ev.value!r}"
                )
        elif ek == "MACOSX_DEPLOYMENT_TARGET":
            if not MACOSX_TARGET_RE.match(ev.value):
                errors.append(
                    f"{rel}:{ev_line}: `env.MACOSX_DEPLOYMENT_TARGET` must match X.Y, got {ev.value!r}"
                )

        if FLOATING_RUST_RE.search(ev.value):
            errors.append(
                f"{rel}:{ev_line}: floating Rust reference in `env.{ek}`: {ev.value}"
            )


def _normalize_action_slug(action_slug: str) -> str:
    return "/".join(
        p
        for p in action_slug.strip("/").lower().split("/")
        if p and p not in (".", "..")
    )


def _check_external_action_inputs(
    action_slug: str,
    with_obj: Any,
    rel: Path,
    line_no: int,
    errors: list[str],
    allowed_matrix_keys: set[str] | None = None,
) -> None:
    slug_norm = _normalize_action_slug(action_slug)
    if slug_norm not in ALLOWED_EXTERNAL_ACTIONS:
        errors.append(
            f"{rel}:{line_no}: external action `{action_slug}` is not in `ALLOWED_EXTERNAL_ACTIONS`"
        )
        return
    if with_obj is not None and not isinstance(with_obj, dict):
        errors.append(
            f"{rel}:{line_no}: `{action_slug}` `with` block must be a YAML mapping"
        )
        return

    with_ci: dict[str, ScalarNode] = {}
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

    if slug_norm == "actions/checkout":
        extra_co = set(with_ci.keys()) - ALLOWED_CHECKOUT_WITH_KEYS
        if extra_co:
            errors.append(
                f"{rel}:{line_no}: unsupported `actions/checkout` inputs {sorted(extra_co)} (`path`, `repository`, and `ssh-key` are refused)"
            )
        pcred = with_ci.get("persist-credentials")
        if pcred is None or pcred.value.strip().lower() != "false":
            got_pc = pcred.value if pcred is not None else None
            errors.append(
                f"{rel}:{line_no}: `actions/checkout` must explicitly set `with.persist-credentials: false` (got {got_pc!r})"
            )
        fdepth = with_ci.get("fetch-depth")
        if fdepth is not None and fdepth.value.strip() not in ("0", "1"):
            errors.append(
                f"{rel}:{line_no}: `actions/checkout` `with.fetch-depth` must be `0` or `1`, got {fdepth.value!r}"
            )
    elif slug_norm == "actions/setup-go":
        extra_go = set(with_ci.keys()) - {"go-version"}
        if extra_go:
            errors.append(
                f"{rel}:{line_no}: unsupported `actions/setup-go` inputs {sorted(extra_go)}"
            )
        gv = with_ci.get("go-version")
        if gv is None or not SEMVER_RE.match(gv.value):
            errors.append(
                f"{rel}:{line_no}: `actions/setup-go` `go-version` must be exact X.Y.Z semver"
            )
    elif slug_norm == "actions/setup-node":
        extra_nd = set(with_ci.keys()) - {"node-version", "registry-url"}
        if extra_nd:
            errors.append(
                f"{rel}:{line_no}: unsupported `actions/setup-node` inputs {sorted(extra_nd)}"
            )
        nv = with_ci.get("node-version")
        if nv is None or not SEMVER_RE.match(nv.value):
            errors.append(
                f"{rel}:{line_no}: `actions/setup-node` `node-version` must be exact X.Y.Z semver"
            )
        reg = with_ci.get("registry-url")
        if reg is not None and reg.value.strip() != "https://registry.npmjs.org":
            errors.append(
                f"{rel}:{line_no}: `actions/setup-node` `registry-url` must be `https://registry.npmjs.org`"
            )
    elif slug_norm == "golangci/golangci-lint-action":
        extra_gl = set(with_ci.keys()) - {"args", "version", "working-directory"}
        if extra_gl:
            errors.append(
                f"{rel}:{line_no}: unsupported `golangci/golangci-lint-action` inputs {sorted(extra_gl)}"
            )
        lv = with_ci.get("version")
        if lv is None or not V_SEMVER_RE.match(lv.value):
            errors.append(
                f"{rel}:{line_no}: `golangci/golangci-lint-action` `version` must be exact vX.Y.Z semver"
            )
    elif slug_norm == "goto-bus-stop/setup-zig":
        extra_zg = set(with_ci.keys()) - {"version"}
        if extra_zg:
            errors.append(
                f"{rel}:{line_no}: unsupported `goto-bus-stop/setup-zig` inputs {sorted(extra_zg)}"
            )
        zv = with_ci.get("version")
        if zv is None or not SEMVER_RE.match(zv.value):
            errors.append(
                f"{rel}:{line_no}: `goto-bus-stop/setup-zig` `version` must be exact X.Y.Z semver"
            )
    elif slug_norm == "actions/download-artifact":
        extra_da = set(with_ci.keys()) - {"name", "path", "pattern"}
        if extra_da:
            errors.append(
                f"{rel}:{line_no}: unsupported `actions/download-artifact` inputs {sorted(extra_da)}"
            )
        pnode = with_ci.get("path")
        if pnode is None or not _has_clean_rel_path(pnode.value):
            errors.append(
                f"{rel}:{line_no}: `actions/download-artifact` requires a clean relative `with.path`"
            )
    elif slug_norm == "actions/upload-artifact":
        extra_ua = set(with_ci.keys()) - {
            "if-no-files-found",
            "name",
            "path",
            "retention-days",
        }
        if extra_ua:
            errors.append(
                f"{rel}:{line_no}: unsupported `actions/upload-artifact` inputs {sorted(extra_ua)}"
            )
        unode = with_ci.get("name")
        upath = with_ci.get("path")
        if unode is None or not unode.value or ".." in unode.value:
            errors.append(
                f"{rel}:{line_no}: `actions/upload-artifact` requires a non-empty `with.name` without `..`"
            )
        if upath is None or not _has_clean_rel_path(upath.value):
            errors.append(
                f"{rel}:{line_no}: `actions/upload-artifact` requires a clean relative `with.path`"
            )
        inff = with_ci.get("if-no-files-found")
        if inff is not None and inff.value.strip() != "error":
            errors.append(
                f"{rel}:{line_no}: `actions/upload-artifact` `with.if-no-files-found` must be `error`"
            )
        rdays = with_ci.get("retention-days")
        if rdays is not None and not re.match(r"^[1-9][0-9]*$", rdays.value.strip()):
            errors.append(
                f"{rel}:{line_no}: `actions/upload-artifact` `with.retention-days` must be a positive integer"
            )
    elif slug_norm == "msys2/setup-msys2":
        extra_ms = set(with_ci.keys()) - {"install", "msystem", "path-type", "update"}
        if extra_ms:
            errors.append(
                f"{rel}:{line_no}: unsupported `msys2/setup-msys2` inputs {sorted(extra_ms)}"
            )


def _infer_default_shell(runner_label: str) -> str:
    return "pwsh" if "windows" in runner_label.lower() else "bash"


def _collect_matrix_keys(strat: Any) -> set[str]:
    keys: set[str] = set()
    if not isinstance(strat, dict):
        return keys
    mat = strat.get("matrix")
    if not isinstance(mat, dict):
        return keys
    for mk, mv in mat.items():
        if mk in ("include", "exclude"):
            if isinstance(mv, list):
                for row in mv:
                    if isinstance(row, dict):
                        keys.update(str(k) for k in row.keys())
        else:
            keys.add(str(mk))
    return keys


def _collect_matrix_values(strat: Any) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    if not isinstance(strat, dict):
        return values
    mat = strat.get("matrix")
    if not isinstance(mat, dict):
        return values
    for mk, mv in mat.items():
        if mk in ("include", "exclude"):
            if mk == "include" and isinstance(mv, list):
                for row in mv:
                    if isinstance(row, dict):
                        for rk, rv in row.items():
                            if isinstance(rv, ScalarNode):
                                values.setdefault(str(rk), []).append(rv.value)
        elif isinstance(mv, list):
            for item in mv:
                if isinstance(item, ScalarNode):
                    values.setdefault(str(mk), []).append(item.value)
    return values


def _validate_setup_rust_tokens(
    raw_val: str,
    token_re: re.Pattern[str],
    field_label: str,
    rel: Path,
    line_no: int,
    errors: list[str],
) -> None:
    tokens = [t for t in re.split(r"[,\s]+", raw_val.strip()) if t]
    if not tokens:
        errors.append(f"{rel}:{line_no}: setup-rust `{field_label}` must not be empty")
        return
    for tok in tokens:
        if not token_re.match(tok):
            errors.append(
                f"{rel}:{line_no}: invalid setup-rust `{field_label}` token {tok!r}"
            )


def _check_steps(
    steps_obj: Any,
    rel: Path,
    job_id: str,
    ctx_line: int,
    rust: dict[str, str],
    default_shells: tuple[str, ...],
    allowed_matrix_keys: set[str],
    matrix_values: dict[str, list[str]],
    referenced_actions: set[str],
    reviewed_run_digests: dict[str, str] | None,
    recorded_run_digests: dict[str, str] | None,
    errors: list[str],
    root: Path = ROOT,
) -> None:
    if not isinstance(steps_obj, list) or not steps_obj:
        errors.append(f"{rel}:{ctx_line}: `steps` must be a non-empty sequence")
        return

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
        effective_shells = default_shells
        if "shell" in step:
            checked_sh = _check_shell_node(
                step["shell"], rel, step_line, "step.shell", errors
            )
            if checked_sh is not None:
                effective_shells = (checked_sh,)

        if "working-directory" in step:
            wd_node = step["working-directory"]
            if not isinstance(wd_node, ScalarNode) or not _has_clean_rel_path(
                wd_node.value
            ):
                wd_line = wd_node.line if isinstance(wd_node, ScalarNode) else step_line
                errors.append(
                    f"{rel}:{wd_line}: `step.working-directory` must be a clean relative path"
                )

        _check_env_map(step.get("env"), rel, step_line, rust, errors)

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
                action_dir = root / norm_rel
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
                            _check_rust_pin_node(
                                with_map["toolchain"],
                                rel,
                                u_node.line,
                                rust,
                                errors,
                                "with.toolchain",
                            )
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
                                else:
                                    _validate_setup_rust_tokens(
                                        c_node.value,
                                        SETUP_RUST_COMP_TOKEN_RE,
                                        "with.components",
                                        rel,
                                        c_node.line,
                                        errors,
                                    )
                            if "targets" in with_map:
                                t_node = with_map["targets"]
                                if not isinstance(t_node, ScalarNode):
                                    errors.append(
                                        f"{rel}:{u_node.line}: setup-rust `with.targets` must be a scalar string"
                                    )
                                elif "${{" in t_node.value:
                                    m_t = MATRIX_EXPR_RE.match(t_node.value)
                                    if not m_t or m_t.group(1) not in matrix_values:
                                        errors.append(
                                            f"{rel}:{t_node.line}: dynamic setup-rust `with.targets` must reference a defined `matrix.<key>`: {t_node.value}"
                                        )
                                    else:
                                        for mv_str in matrix_values[m_t.group(1)]:
                                            _validate_setup_rust_tokens(
                                                mv_str,
                                                SETUP_RUST_TARGET_TOKEN_RE,
                                                f"matrix.{m_t.group(1)}",
                                                rel,
                                                t_node.line,
                                                errors,
                                            )
                                else:
                                    _validate_setup_rust_tokens(
                                        t_node.value,
                                        SETUP_RUST_TARGET_TOKEN_RE,
                                        "with.targets",
                                        rel,
                                        t_node.line,
                                        errors,
                                    )
            else:
                if "dtolnay/rust-toolchain" in target.lower():
                    errors.append(
                        f"{rel}:{u_node.line}: third-party Rust toolchain action is prohibited: {target}"
                    )
                elif target.lower() in NODE20_DENYLIST:
                    errors.append(
                        f"{rel}:{u_node.line}: deprecated Node 20 action commit pin is prohibited: {target}"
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

            if FLOATING_RUST_RE.search(r_node.value) or RUST_PLUS_SELECTOR_RE.search(
                r_node.value
            ):
                errors.append(
                    f"{rel}:{r_node.line}: floating Rust channel or `+toolchain` selector is prohibited in `run` step `{step_key}`"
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
    root: Path = ROOT,
) -> None:
    if referenced_actions is None:
        referenced_actions = set()
    if referenced_workflows is None:
        referenced_workflows = set()
    extra_top = sorted(set(doc.keys()) - ALLOWED_WORKFLOW_TOP_KEYS)
    if extra_top:
        errors.append(
            f"{rel}:1: workflow contains unsupported top-level keys {extra_top}"
        )
    _check_env_map(doc.get("env"), rel, 1, rust, errors)
    wf_default_shell = _check_defaults_block(doc.get("defaults"), rel, 1, errors)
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

        if "continue-on-error" in job:
            errors.append(
                f"{rel}:{job_line}: job {job_id!r} `continue-on-error` is prohibited in governed workflows"
            )
        extra_jkeys = sorted(
            set(job.keys()) - ALLOWED_NORMAL_JOB_KEYS - {"continue-on-error"}
        )
        if extra_jkeys:
            errors.append(
                f"{rel}:{job_line}: job {job_id!r} contains unsupported keys {extra_jkeys}"
            )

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

        if "container" in job:
            _check_container_spec(job["container"], rel, job_line, "container", errors)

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

        _check_env_map(job.get("env"), rel, job_line, rust, errors)
        job_matrix_keys = _collect_matrix_keys(strat)
        job_matrix_values = _collect_matrix_values(strat)
        job_def_shell = _check_defaults_block(
            job.get("defaults"), rel, job_line, errors
        )
        explicit_def_shell = job_def_shell or wf_default_shell
        if explicit_def_shell is not None:
            effective_default_shells: tuple[str, ...] = (explicit_def_shell,)
        else:
            effective_default_shells = tuple(
                sorted({_infer_default_shell(rh) for rh in runner_hints})
            )
        _check_steps(
            job.get("steps"),
            rel,
            job_id,
            job_line,
            rust,
            effective_default_shells,
            job_matrix_keys,
            job_matrix_values,
            referenced_actions,
            reviewed_run_digests,
            recorded_run_digests,
            errors,
            root=root,
        )


def _validate_setup_rust_action_contract(
    doc: dict[str, Any],
    rel: Path,
    reviewed_run_digests: dict[str, str] | None,
    recorded_run_digests: dict[str, str] | None,
    errors: list[str],
) -> None:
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
    if FLOATING_RUST_RE.search(r_node.value) or RUST_PLUS_SELECTOR_RE.search(
        r_node.value
    ):
        errors.append(
            f"{rel}:{r_node.line}: setup-rust `run` script must not reference a floating Rust channel"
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
    root: Path = ROOT,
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
        set(),
        {},
        referenced_actions,
        reviewed_run_digests,
        recorded_run_digests,
        errors,
        root=root,
    )


def _write_reviewed_manifest(
    recorded_files: dict[str, str],
    recorded_steps: dict[str, str],
    recorded_delegated: dict[str, str],
    root: Path = ROOT,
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
    (root / REVIEWED_MANIFEST_REL).write_bytes("\n".join(lines).encode("utf-8"))


def process_workflows(mode: str, root: Path = ROOT) -> None:
    _validate_tree_no_symlinks(root)
    hosted, allowlist, rust = load_pins(root)
    reviewed_files: dict[str, str] | None = None
    reviewed_steps: dict[str, str] | None = None
    reviewed_delegated: dict[str, str] | None = None
    if mode == "check":
        reviewed_files, reviewed_steps, reviewed_delegated = load_reviewed_manifest(
            root
        )
    recorded_files: dict[str, str] = {}
    recorded_steps: dict[str, str] = {}
    recorded_delegated: dict[str, str] = {}
    errors: list[str] = []

    for d_rel in HASHED_DELEGATED_SCRIPTS:
        d_path = root / d_rel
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
        if d_rel not in SELF_CHECKER_SCRIPTS and (
            FLOATING_RUST_RE.search(d_text) or RUST_PLUS_SELECTOR_RE.search(d_text)
        ):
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
            if not isinstance(pkg_obj, dict) or not isinstance(
                pkg_obj.get("scripts"), dict
            ):
                errors.append(
                    f"{d_rel}:1: `package.json` must contain a `scripts` object"
                )

    referenced_actions: set[str] = set()
    scanned_action_dirs: set[str] = set()
    action_manifests_by_dir: dict[str, list[str]] = {}
    referenced_workflows: set[str] = set()
    scanned_workflow_files: set[str] = set()

    workflows_dir = root / ".github" / "workflows"
    actions_dir = root / ".github" / "actions"
    yaml_files = sorted(workflows_dir.glob("*.yml")) + sorted(
        workflows_dir.glob("*.yaml")
    )
    if actions_dir.is_dir():
        yaml_files += sorted(actions_dir.rglob("*.yml")) + sorted(
            actions_dir.rglob("*.yaml")
        )
    if not yaml_files:
        raise PinCheckError("no workflow YAML files found under `.github/workflows/`")

    for path in yaml_files:
        rel = path.relative_to(root)
        rel_posix = rel.as_posix()
        is_workflow = path.parent == workflows_dir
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
                root=root,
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
                root=root,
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

    if reviewed_files is not None:
        for stale_f in sorted(set(reviewed_files.keys()) - set(recorded_files.keys())):
            errors.append(
                f"stale reviewed file entry `{stale_f}` in {REVIEWED_MANIFEST_REL}"
            )
    if reviewed_steps is not None:
        for stale_s in sorted(set(reviewed_steps.keys()) - set(recorded_steps.keys())):
            errors.append(
                f"stale reviewed step entry `{stale_s}` in {REVIEWED_MANIFEST_REL}"
            )

    if errors:
        raise PinCheckError("\n".join(errors))

    if mode == "bless-run-steps":
        _write_reviewed_manifest(
            recorded_files, recorded_steps, recorded_delegated, root=root
        )
        print(
            f"[bless] wrote {len(recorded_files)} file digests, {len(recorded_delegated)} delegated-script digests, and {len(recorded_steps)} run-step digests to {REVIEWED_MANIFEST_REL}"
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
        process_workflows(mode, root=ROOT)
    except PinCheckError as exc:
        print(f"error: CI pin check failed:\n{exc}", file=sys.stderr)
        return 1
    print(f"[ok] CI pins ({mode}) verified against config/ci/pins.toml")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
