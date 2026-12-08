import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const scriptsDir = path.dirname(fileURLToPath(import.meta.url));
const tsRoot = path.resolve(scriptsDir, "..");
const setScript = path.join(scriptsDir, "set-platform-packages.js");
const PLATFORMS = [
	"darwin-arm64",
	"linux-arm64-gnu",
	"linux-x64-gnu",
	"linux-x64-musl",
	"win32-x64-msvc",
];

function buildFixture(tmpDir) {
	const rootPkgPath = path.join(tmpDir, "package.json");
	fs.copyFileSync(path.join(tsRoot, "package.json"), rootPkgPath);
	const npmDir = path.join(tmpDir, "npm");
	for (const plat of PLATFORMS) {
		const destDir = path.join(npmDir, plat);
		fs.mkdirSync(destDir, { recursive: true });
		fs.copyFileSync(
			path.join(tsRoot, "npm", plat, "package.json"),
			path.join(destDir, "package.json"),
		);
		fs.writeFileSync(path.join(destDir, `ipcprims.${plat}.node`), "stub-addon");
	}
	return { rootPkgPath, npmDir };
}

test("set-platform-packages --check passes and injects optionalDependencies cleanly", () => {
	const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ipcprims-plat-"));
	try {
		const { rootPkgPath, npmDir } = buildFixture(tmpDir);
		const checkRes = spawnSync(
			process.execPath,
			[setScript, "--check", npmDir, rootPkgPath],
			{ encoding: "utf8" },
		);
		assert.equal(checkRes.status, 0, checkRes.stderr);
		const before = JSON.parse(fs.readFileSync(rootPkgPath, "utf8"));
		assert.equal(before.optionalDependencies, undefined);

		const setRes = spawnSync(
			process.execPath,
			[setScript, npmDir, rootPkgPath],
			{ encoding: "utf8" },
		);
		assert.equal(setRes.status, 0, setRes.stderr);
		const after = JSON.parse(fs.readFileSync(rootPkgPath, "utf8"));
		assert.deepEqual(Object.keys(after.optionalDependencies).sort(), [
			"@3leaps/ipcprims-darwin-arm64",
			"@3leaps/ipcprims-linux-arm64-gnu",
			"@3leaps/ipcprims-linux-x64-gnu",
			"@3leaps/ipcprims-linux-x64-musl",
			"@3leaps/ipcprims-win32-x64-msvc",
		]);

		// Re-running when optionalDependencies already exist must fail closed.
		const dupRes = spawnSync(
			process.execPath,
			[setScript, npmDir, rootPkgPath],
			{ encoding: "utf8" },
		);
		assert.notEqual(dupRes.status, 0);
	} finally {
		fs.rmSync(tmpDir, { recursive: true, force: true });
	}
});

test("set-platform-packages fails when a .node binary is missing", () => {
	const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "ipcprims-plat-miss-"));
	try {
		const { rootPkgPath, npmDir } = buildFixture(tmpDir);
		fs.unlinkSync(
			path.join(npmDir, "linux-arm64-gnu", "ipcprims.linux-arm64-gnu.node"),
		);
		const res = spawnSync(
			process.execPath,
			[setScript, "--check", npmDir, rootPkgPath],
			{ encoding: "utf8" },
		);
		assert.notEqual(res.status, 0);
		assert.match(res.stderr, /missing ipcprims\.linux-arm64-gnu\.node/);
	} finally {
		fs.rmSync(tmpDir, { recursive: true, force: true });
	}
});
