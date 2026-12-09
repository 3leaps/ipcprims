// Point the root package at the platform packages published with it.
// Adapted for @napi-rs/cli v2 (napi.name + napi.triples.additional; no CJS main export).
//
// Usage: node scripts/set-platform-packages.js [--check] <npm-dir> [package.json]

const fs = require("node:fs");
const path = require("node:path");

const TRIPLE_TO_PLATFORM = {
	"x86_64-unknown-linux-gnu": "linux-x64-gnu",
	"x86_64-unknown-linux-musl": "linux-x64-musl",
	"aarch64-unknown-linux-gnu": "linux-arm64-gnu",
	"aarch64-apple-darwin": "darwin-arm64",
	"x86_64-pc-windows-msvc": "win32-x64-msvc",
};

function fail(message) {
	console.error(`error: ${message}`);
	process.exit(1);
}

function resolveNapiConfig(root) {
	const binaryName = root.napi?.name ?? root.napi?.binaryName;
	if (!binaryName) fail("package.json has no napi.name");
	if (root.napi?.triples?.defaults !== false) {
		fail("package.json must set napi.triples.defaults = false");
	}
	const triples = root.napi?.triples?.additional ?? [];
	if (!Array.isArray(triples) || triples.length === 0) {
		fail("package.json has no napi.triples.additional");
	}
	const platforms = triples.map((triple) => {
		const mapped = TRIPLE_TO_PLATFORM[triple];
		if (!mapped) fail(`unsupported napi target triple: ${triple}`);
		return mapped;
	});
	return { binaryName, expected: [...new Set(platforms)].sort() };
}

function main() {
	const args = process.argv.slice(2);
	const check = args[0] === "--check";
	if (check) args.shift();
	const [dir, rootArg] = args;
	if (!dir || args.length > 2) {
		fail("usage: set-platform-packages.js [--check] <npm-dir> [package.json]");
	}

	const rootPath = rootArg ?? path.resolve(__dirname, "..", "package.json");
	const root = JSON.parse(fs.readFileSync(rootPath, "utf8"));
	if (root.optionalDependencies) {
		fail("package.json already lists optionalDependencies");
	}

	const { binaryName, expected } = resolveNapiConfig(root);
	const entries = fs.readdirSync(dir, { withFileTypes: true });
	const unexpected = entries.filter((e) => !e.isDirectory()).map((e) => e.name);
	if (unexpected.length > 0) {
		fail(`unexpected entries: ${unexpected.join(", ")}`);
	}
	const actual = entries.map((e) => e.name).sort();
	if (actual.join(",") !== expected.join(",")) {
		fail(`platform directories [${actual}] != napi triples [${expected}]`);
	}

	const names = [];
	for (const platform of actual) {
		const manifest = JSON.parse(
			fs.readFileSync(path.join(dir, platform, "package.json"), "utf8"),
		);
		if (manifest.name !== `${root.name}-${platform}`) {
			fail(`${platform}: package name ${manifest.name}`);
		}
		if (manifest.version !== root.version) {
			fail(`${manifest.name}: version ${manifest.version} != ${root.version}`);
		}
		const addon = path.join(dir, platform, `${binaryName}.${platform}.node`);
		if (!fs.existsSync(addon) || fs.statSync(addon).size === 0) {
			fail(`${manifest.name}: missing ${path.basename(addon)}`);
		}
		names.push(manifest.name);
	}

	if (check) {
		console.log(`[ok] ${names.length} platform packages match napi triples`);
		return;
	}
	root.optionalDependencies = Object.fromEntries(
		names.map((name) => [name, root.version]),
	);
	fs.writeFileSync(rootPath, `${JSON.stringify(root, null, 2)}\n`);
	console.log(`[ok] ${names.length} platform packages at ${root.version}`);
}

main();
