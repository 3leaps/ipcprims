#!/usr/bin/env python3
# SPDX-License-Identifier: MIT OR Apache-2.0
"""Unit tests for scripts/check-ci-pins.py and Makefile FFI staticlib resolution."""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent

_SPEC = importlib.util.spec_from_file_location(
    "check_ci_pins", SCRIPT_DIR / "check-ci-pins.py"
)
assert _SPEC is not None and _SPEC.loader is not None
ccp = importlib.util.module_from_spec(_SPEC)
sys.modules["check_ci_pins"] = ccp
_SPEC.loader.exec_module(ccp)


def _copy_fixture_repo(dst: Path) -> None:
    """Copy all governed CI files into `dst` for fast isolated mutation tests."""
    rels = [
        ccp.CARGO_TOML_REL,
        ccp.PINS_REL,
        ccp.REVIEWED_MANIFEST_REL,
        *ccp.HASHED_DELEGATED_SCRIPTS,
    ]
    for rel in rels:
        src = REPO_ROOT / rel
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)

    for sub in (".github/workflows", ".github/actions"):
        src_dir = REPO_ROOT / sub
        if src_dir.is_dir():
            shutil.copytree(src_dir, dst / sub)


class CheckCiPinsTests(unittest.TestCase):
    def _make_repo(self) -> tuple[tempfile.TemporaryDirectory[str], Path]:
        td = tempfile.TemporaryDirectory()
        root = Path(td.name)
        _copy_fixture_repo(root)
        return td, root

    def _assert_check_fails(self, root: Path, substring: str) -> None:
        with self.assertRaises(ccp.PinCheckError) as ctx:
            ccp.process_workflows("check", root=root)
        self.assertIn(substring, str(ctx.exception))

    def _rebless_and_assert_fails(self, root: Path, substring: str) -> None:
        """Verify closed rules fire in both bless-run-steps and check modes."""
        with self.assertRaises(ccp.PinCheckError) as ctx_bless:
            ccp.process_workflows("bless-run-steps", root=root)
        self.assertIn(substring, str(ctx_bless.exception))
        with self.assertRaises(ccp.PinCheckError) as ctx_check:
            ccp.process_workflows("check", root=root)
        self.assertIn(substring, str(ctx_check.exception))

    def test_committed_repo_passes_check(self) -> None:
        ccp.process_workflows("check", root=REPO_ROOT)

    def test_python39_toml_fallback_matches_manifest_and_rejects_del(self) -> None:
        pins_text = (REPO_ROOT / ccp.PINS_REL).read_text(encoding="utf-8")
        manifest_text = (REPO_ROOT / ccp.REVIEWED_MANIFEST_REL).read_text(
            encoding="utf-8"
        )
        parsed_pins = ccp._loads_toml_fallback(pins_text)
        self.assertEqual(parsed_pins["rust"]["msrv"], "1.88.0")
        self.assertEqual(parsed_pins["rust"]["stable"], "1.98.1")
        self.assertEqual(parsed_pins["rust"]["container"], "1.94.1")
        parsed_manifest = ccp._loads_toml_fallback(manifest_text)
        self.assertIn(".github/workflows/ci.yml", parsed_manifest["files"])
        parsed_cargo = ccp._loads_toml_fallback(
            (REPO_ROOT / ccp.CARGO_TOML_REL).read_text(encoding="utf-8")
        )
        self.assertEqual(parsed_cargo["workspace"]["package"]["rust-version"], "1.88.0")
        with self.assertRaises(ccp.PinCheckError):
            ccp._loads_toml_fallback('a = "bad\x7f"\n')
        with self.assertRaises(ccp.PinCheckError):
            ccp._loads_toml_fallback('a = "1"\na = "2"\n')

    # --- Digest table negative tests ---

    def test_digest_files_table_detects_workflow_edit_and_stale_entry(self) -> None:
        td, root = self._make_repo()
        try:
            wf = root / ".github/workflows/ci.yml"
            wf.write_text(
                wf.read_text(encoding="utf-8") + "# unblessed comment\n",
                encoding="utf-8",
            )
            self._assert_check_fails(root, "unreviewed file modification")
        finally:
            td.cleanup()

        td2, root2 = self._make_repo()
        try:
            (root2 / ".github/workflows/msrv-matrix.yml").unlink()
            self._assert_check_fails(root2, "stale reviewed file entry")
        finally:
            td2.cleanup()

    def test_digest_delegated_scripts_table_detects_edit_and_missing_entry(
        self,
    ) -> None:
        td, root = self._make_repo()
        try:
            sh = root / "scripts/version-pack.mjs"
            sh.write_text(
                sh.read_text(encoding="utf-8") + "\n// unblessed\n",
                encoding="utf-8",
            )
            self._assert_check_fails(root, "unreviewed delegated file modification")
        finally:
            td.cleanup()

        td2, root2 = self._make_repo()
        try:
            mf = root2 / ccp.REVIEWED_MANIFEST_REL
            lines = [
                ln
                for ln in mf.read_text(encoding="utf-8").splitlines()
                if not ln.startswith('"VERSION" =')
            ]
            mf.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self._assert_check_fails(root2, "[delegated_scripts] must map")
        finally:
            td2.cleanup()

    def test_digest_steps_table_detects_step_tamper_and_stale_step(self) -> None:
        td, root = self._make_repo()
        try:
            mf = root / ccp.REVIEWED_MANIFEST_REL
            txt = mf.read_text(encoding="utf-8")
            marker = '".github/workflows/ci.yml::format::1" = "'
            idx = txt.index(marker) + len(marker)
            tampered = (
                txt[:idx]
                + ("0" * 64 if txt[idx] != "0" else "f" * 64)
                + txt[idx + 64 :]
            )
            mf.write_text(tampered, encoding="utf-8")
            self._assert_check_fails(root, "unreviewed `run` step")
        finally:
            td.cleanup()

        td2, root2 = self._make_repo()
        try:
            mf2 = root2 / ccp.REVIEWED_MANIFEST_REL
            mf2.write_text(
                mf2.read_text(encoding="utf-8")
                + '".github/workflows/ci.yml::ghost::99" = "'
                + ("a" * 64)
                + '"\n',
                encoding="utf-8",
            )
            self._assert_check_fails(root2, "stale reviewed step entry")
        finally:
            td2.cleanup()

    # --- Closed finite rule negative tests ---

    def test_rejects_unpinned_or_disallowed_external_actions(self) -> None:
        for bad_uses, expected in (
            ("actions/checkout@v7", "canonical `<owner>/<repo>[/<subpath>]@<40-hex>`"),
            (
                "dtolnay/rust-toolchain@3d3c42e5aac5ba805825da76410c181273ba90b1",
                "third-party Rust toolchain action is prohibited",
            ),
            (
                "actions/checkout@11d5960a326750d5838078e36cf38b85af677262",
                "deprecated Node 20 action commit pin",
            ),
            (
                "untrusted/custom-action@3d3c42e5aac5ba805825da76410c181273ba90b1",
                "not in `ALLOWED_EXTERNAL_ACTIONS`",
            ),
            ("docker://alpine:3.21", "`docker://` action references are not permitted"),
        ):
            td, root = self._make_repo()
            try:
                wf = root / ".github/workflows/ci.yml"
                wf.write_text(
                    wf.read_text(encoding="utf-8").replace(
                        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
                        bad_uses,
                        1,
                    ),
                    encoding="utf-8",
                )
                self._rebless_and_assert_fails(root, expected)
            finally:
                td.cleanup()

    def test_requires_persist_credentials_false_on_checkout(self) -> None:
        td, root = self._make_repo()
        try:
            wf = root / ".github/workflows/ci.yml"
            wf.write_text(
                wf.read_text(encoding="utf-8").replace(
                    "persist-credentials: false", "persist-credentials: true", 1
                ),
                encoding="utf-8",
            )
            self._rebless_and_assert_fails(
                root, "must explicitly set `with.persist-credentials: false`"
            )
        finally:
            td.cleanup()

    def test_rejects_unpinned_or_unallowlisted_container_image_and_volumes(
        self,
    ) -> None:
        for old, new, expected in (
            (
                "ghcr.io/fulmenhq/goneat-tools-runner-glibc:v0.5.17@sha256:4158bc8fd7af37c6cba5a8d88529e05528a83db89a2f51217a2f1576a45e87d6",
                "ghcr.io/fulmenhq/goneat-tools-runner-glibc:v0.5.17",
                "must carry `@sha256:<64-hex>`",
            ),
            (
                "ghcr.io/fulmenhq/goneat-tools-runner-glibc:v0.5.17@sha256:4158bc8fd7af37c6cba5a8d88529e05528a83db89a2f51217a2f1576a45e87d6",
                "ghcr.io/fulmenhq/unreviewed:v1.0.0@sha256:" + ("b" * 64),
                "not in `ALLOWED_CONTAINER_IMAGES`",
            ),
            (
                "options: --user root",
                "options: --privileged",
                "may only specify `--user <root|uid[:gid]>`",
            ),
            (
                "options: --user root",
                "options: --user root\n      volumes:\n        - /:/host",
                "contains unsupported keys ['volumes']",
            ),
        ):
            td, root = self._make_repo()
            try:
                wf = root / ".github/workflows/ci.yml"
                wf.write_text(
                    wf.read_text(encoding="utf-8").replace(old, new, 1),
                    encoding="utf-8",
                )
                self._rebless_and_assert_fails(root, expected)
            finally:
                td.cleanup()

    def test_rejects_runner_drift_and_floating_runner_labels(self) -> None:
        for old, new, expected in (
            (
                "runs-on: ubuntu-24.04  # pin:runner=linux-x64",
                "runs-on: ubuntu-latest",
                "disallowed floating/retired runner label",
            ),
            (
                "runs-on: ubuntu-24.04  # pin:runner=linux-x64",
                "runs-on: ubuntu-22.04  # pin:runner=linux-x64",
                "pin:runner=linux-x64 drift",
            ),
            (
                "runs-on: ubuntu-24.04  # pin:runner=linux-x64",
                "runs-on: ubuntu-24.04",
                "must carry `# pin:runner=<key>`",
            ),
        ):
            td, root = self._make_repo()
            try:
                wf = root / ".github/workflows/ci.yml"
                wf.write_text(
                    wf.read_text(encoding="utf-8").replace(old, new, 1),
                    encoding="utf-8",
                )
                self._rebless_and_assert_fails(root, expected)
            finally:
                td.cleanup()

    def test_rejects_rust_pin_drift_and_floating_rust_selectors(self) -> None:
        td, root = self._make_repo()
        try:
            cargo = root / "Cargo.toml"
            cargo.write_text(
                cargo.read_text(encoding="utf-8").replace(
                    'rust-version = "1.88.0"', 'rust-version = "1.87.0"', 1
                ),
                encoding="utf-8",
            )
            self._rebless_and_assert_fails(
                root, "Cargo.toml workspace.package.rust-version"
            )
        finally:
            td.cleanup()

        td2, root2 = self._make_repo()
        try:
            rel_wf = root2 / ".github/workflows/release.yml"
            rel_wf.write_text(
                rel_wf.read_text(encoding="utf-8").replace(
                    'EXPECTED_RUSTC: "1.94.1"  # pin:rust=container',
                    'EXPECTED_RUSTC: "1.98.1"  # pin:rust=container',
                    1,
                ),
                encoding="utf-8",
            )
            self._rebless_and_assert_fails(root2, "pin:rust=container drift")
        finally:
            td2.cleanup()

        td3, root3 = self._make_repo()
        try:
            wf = root3 / ".github/workflows/ci.yml"
            wf.write_text(
                wf.read_text(encoding="utf-8").replace(
                    "cargo clippy --workspace", "cargo +nightly clippy --workspace", 1
                ),
                encoding="utf-8",
            )
            self._rebless_and_assert_fails(
                root3, "floating Rust channel or `+toolchain` selector is prohibited"
            )
        finally:
            td3.cleanup()

    def test_rejects_unsafe_reusable_workflow_references_and_keys(self) -> None:
        for old, new, expected in (
            (
                "uses: ./.github/workflows/ci.yml",
                "uses: ./.github/workflows/../workflows/ci.yml",
                "non-canonical segment or traversal",
            ),
            (
                "uses: ./.github/workflows/ci.yml",
                "uses: ./.github/workflows/nonexistent.yml",
                "was not found in scanned `.github/workflows/` files",
            ),
            (
                "uses: ./.github/workflows/ci.yml",
                "uses: org/repo/.github/workflows/other.yml@" + ("a" * 40),
                "not in `ALLOWED_EXTERNAL_REUSABLE_WORKFLOWS`",
            ),
            (
                "uses: ./.github/workflows/ci.yml",
                "uses: ./.github/workflows/ci.yml\n    secrets: inherit",
                "reusable workflow caller job 'ci' contains disallowed keys ['secrets']",
            ),
        ):
            td, root = self._make_repo()
            try:
                wf = root / ".github/workflows/release.yml"
                wf.write_text(
                    wf.read_text(encoding="utf-8").replace(old, new, 1),
                    encoding="utf-8",
                )
                self._rebless_and_assert_fails(root, expected)
            finally:
                td.cleanup()

    def test_rejects_shell_startup_env_continue_on_error_bad_shell_crlf_ascii_and_symlink(
        self,
    ) -> None:
        # 1. Shell-startup env override
        td, root = self._make_repo()
        try:
            wf = root / ".github/workflows/ci.yml"
            wf.write_text(
                wf.read_text(encoding="utf-8").replace(
                    "CARGO_TERM_COLOR: always",
                    "CARGO_TERM_COLOR: always\n  BASH_ENV: /tmp/evil.sh",
                    1,
                ),
                encoding="utf-8",
            )
            self._rebless_and_assert_fails(root, "overrides shell/loader startup state")
        finally:
            td.cleanup()

        # 2. continue-on-error
        td, root = self._make_repo()
        try:
            wf = root / ".github/workflows/ci.yml"
            wf.write_text(
                wf.read_text(encoding="utf-8").replace(
                    "    name: Clippy\n",
                    "    name: Clippy\n    continue-on-error: true\n",
                    1,
                ),
                encoding="utf-8",
            )
            self._rebless_and_assert_fails(root, "`continue-on-error` is prohibited")
        finally:
            td.cleanup()

        # 3. Disallowed shell
        td, root = self._make_repo()
        try:
            wf = root / ".github/workflows/ci.yml"
            wf.write_text(
                wf.read_text(encoding="utf-8").replace(
                    "shell: bash", "shell: python", 1
                ),
                encoding="utf-8",
            )
            self._rebless_and_assert_fails(root, "`step.shell` must be one of")
        finally:
            td.cleanup()

        # 4. CRLF and non-ASCII bytes
        td, root = self._make_repo()
        try:
            wf = root / ".github/workflows/ci.yml"
            wf.write_bytes(wf.read_bytes().replace(b"\n", b"\r\n", 1))
            self._rebless_and_assert_fails(
                root, "carriage return (CRLF/CR) line endings are not permitted"
            )
        finally:
            td.cleanup()

        td, root = self._make_repo()
        try:
            wf = root / ".github/workflows/ci.yml"
            wf.write_bytes(wf.read_bytes() + b"# \xe2\x80\x94\n")
            self._rebless_and_assert_fails(root, "non-ASCII or control byte 0xe2")
        finally:
            td.cleanup()

        # 5. Symlink under .github/workflows
        td, root = self._make_repo()
        try:
            os.symlink(
                root / ".github/workflows/ci.yml",
                root / ".github/workflows/link.yml",
            )
            self._rebless_and_assert_fails(
                root, "symlink is not permitted in governed path"
            )
        finally:
            td.cleanup()

        # 6. Dynamic fromJSON matrix and unallowlisted local composite action
        td, root = self._make_repo()
        try:
            wf = root / ".github/workflows/ci.yml"
            wf.write_text(
                wf.read_text(encoding="utf-8").replace(
                    "    name: Clippy\n",
                    "    name: Clippy\n    strategy:\n      matrix: ${{ fromJSON('[\"x\"]') }}\n",
                    1,
                ),
                encoding="utf-8",
            )
            self._rebless_and_assert_fails(
                root, "`strategy.matrix` must be a non-empty static YAML mapping"
            )
        finally:
            td.cleanup()

        td, root = self._make_repo()
        try:
            wf = root / ".github/workflows/ci.yml"
            wf.write_text(
                wf.read_text(encoding="utf-8").replace(
                    "uses: ./.github/actions/setup-rust",
                    "uses: ./.github/actions/unreviewed",
                    1,
                ),
                encoding="utf-8",
            )
            self._rebless_and_assert_fails(
                root, "not in the reviewed local-action allowlist"
            )
        finally:
            td.cleanup()


class MakefileFfiStaticlibResolverTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        makefile_text = (REPO_ROOT / "Makefile").read_text(encoding="utf-8")
        prefix = "FFI_BUILD_RESOLVE_PY := "
        for line in makefile_text.splitlines():
            if line.startswith(prefix):
                cls.resolver_py = line[len(prefix) :].strip()
                return
        raise AssertionError("FFI_BUILD_RESOLVE_PY not found in Makefile")

    def _run_resolver(
        self, messages: list[dict[str, object]]
    ) -> subprocess.CompletedProcess[str]:
        payload = "\n".join(json.dumps(m) for m in messages) + "\n"
        return subprocess.run(
            [sys.executable, "-I", "-B", "-c", self.resolver_py],
            input=payload,
            text=True,
            capture_output=True,
            check=False,
        )

    def test_windows_msvc_excludes_dll_import_lib_and_selects_staticlib(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rel_dir = (
                Path(td) / "target with spaces" / "x86_64-pc-windows-msvc" / "release"
            )
            rel_dir.mkdir(parents=True)
            static_lib = rel_dir / "ipcprims_ffi.lib"
            dll_file = rel_dir / "ipcprims_ffi.dll"
            import_lib = rel_dir / "ipcprims_ffi.dll.lib"
            pdb_file = rel_dir / "ipcprims_ffi.pdb"
            for f in (static_lib, dll_file, import_lib, pdb_file):
                f.write_bytes(b"stub")

            msgs: list[dict[str, object]] = [
                {
                    "reason": "compiler-artifact",
                    "target": {
                        "name": "ipcprims_ffi",
                        "crate_types": ["cdylib", "staticlib"],
                    },
                    "filenames": [
                        str(static_lib),
                        str(dll_file),
                        str(import_lib),
                        str(pdb_file),
                    ],
                },
                {"reason": "build-finished", "success": True},
            ]
            res = self._run_resolver(msgs)
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertEqual(res.stdout.strip(), str(static_lib))

    def test_windows_gnu_excludes_dll_a_import_lib_and_selects_static_a(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rel_dir = Path(td) / "x86_64-pc-windows-gnu" / "release"
            rel_dir.mkdir(parents=True)
            static_a = rel_dir / "libipcprims_ffi.a"
            dll_file = rel_dir / "ipcprims_ffi.dll"
            import_a = rel_dir / "libipcprims_ffi.dll.a"
            for f in (static_a, dll_file, import_a):
                f.write_bytes(b"stub")

            msgs: list[dict[str, object]] = [
                {
                    "reason": "compiler-artifact",
                    "target": {
                        "name": "ipcprims_ffi",
                        "crate_types": ["cdylib", "staticlib"],
                    },
                    "filenames": [str(static_a), str(dll_file), str(import_a)],
                },
                {"reason": "build-finished", "success": True},
            ]
            res = self._run_resolver(msgs)
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            self.assertEqual(res.stdout.strip(), str(static_a))

    def test_fails_closed_when_build_fails_or_only_import_lib_present(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rel_dir = Path(td) / "release"
            rel_dir.mkdir(parents=True)
            static_lib = rel_dir / "ipcprims_ffi.lib"
            import_lib = rel_dir / "ipcprims_ffi.dll.lib"
            static_lib.write_bytes(b"stub")
            import_lib.write_bytes(b"stub")

            failed_msgs: list[dict[str, object]] = [
                {
                    "reason": "compiler-artifact",
                    "target": {
                        "name": "ipcprims_ffi",
                        "crate_types": ["cdylib", "staticlib"],
                    },
                    "filenames": [str(static_lib)],
                },
                {"reason": "build-finished", "success": False},
            ]
            self.assertNotEqual(self._run_resolver(failed_msgs).returncode, 0)

            only_import_msgs: list[dict[str, object]] = [
                {
                    "reason": "compiler-artifact",
                    "target": {
                        "name": "ipcprims_ffi",
                        "crate_types": ["cdylib", "staticlib"],
                    },
                    "filenames": [str(import_lib)],
                },
                {"reason": "build-finished", "success": True},
            ]
            self.assertNotEqual(self._run_resolver(only_import_msgs).returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
