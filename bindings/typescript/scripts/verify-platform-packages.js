const { spawnSync } = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const TRIPLE_TO_PLATFORM = {
	"x86_64-unknown-linux-gnu": "linux-x64-gnu",
	"x86_64-unknown-linux-musl": "linux-x64-musl",
	"aarch64-unknown-linux-gnu": "linux-arm64-gnu",
	"aarch64-apple-darwin": "darwin-arm64",
	"x86_64-pc-windows-msvc": "win32-x64-msvc",
};

const packagePlatforms = {
	"linux-x64-gnu": { os: "linux", cpu: "x64", libc: "glibc" },
	"linux-x64-musl": { os: "linux", cpu: "x64", libc: "musl" },
	"linux-arm64-gnu": { os: "linux", cpu: "arm64", libc: "glibc" },
	"darwin-arm64": { os: "darwin", cpu: "arm64" },
	"win32-x64-msvc": { os: "win32", cpu: "x64" },
};

const packageRoot = path.resolve(__dirname, "..");
const rootPackage = JSON.parse(
	fs.readFileSync(path.join(packageRoot, "package.json"), "utf8"),
);
const packagePrefix = "@3leaps/ipcprims-";
const expectedRepoUrl = "git+https://github.com/3leaps/ipcprims.git";
const requested = new Set(process.argv.slice(2));
const targeted = requested.size > 0;
const supportedPackages = Object.keys(packagePlatforms);
const supportedSet = new Set(supportedPackages);

if (rootPackage.name !== "@3leaps/ipcprims") {
	throw new Error(
		`root package name must be @3leaps/ipcprims, got ${rootPackage.name}`,
	);
}
if (rootPackage.optionalDependencies !== undefined) {
	throw new Error("committed package.json must not list optionalDependencies");
}
if (
	rootPackage.napi?.name !== "ipcprims" ||
	rootPackage.napi?.triples?.defaults !== false
) {
	throw new Error(
		"package.json must set napi.name = 'ipcprims' and napi.triples.defaults = false",
	);
}
const declaredPackages = new Set(
	(rootPackage.napi?.triples?.additional ?? []).map((t) => {
		if (!TRIPLE_TO_PLATFORM[t]) {
			throw new Error(`unsupported napi triple: ${t}`);
		}
		return TRIPLE_TO_PLATFORM[t];
	}),
);
if (
	declaredPackages.size !== supportedSet.size ||
	[...supportedSet].some((pkgDir) => !declaredPackages.has(pkgDir))
) {
	throw new Error(
		`napi.triples.additional must map to exactly: ${supportedPackages.join(", ")}`,
	);
}

const generatedPackages = fs
	.readdirSync(path.join(packageRoot, "npm"), { withFileTypes: true })
	.filter((e) => e.isDirectory())
	.map((e) => e.name);
if (
	generatedPackages.length !== supportedSet.size ||
	generatedPackages.some((pkgDir) => !supportedSet.has(pkgDir))
) {
	throw new Error(
		`platform packages under npm/ must be exactly: ${supportedPackages.join(", ")}`,
	);
}

for (const packageDir of supportedPackages) {
	const name = `${packagePrefix}${packageDir}`;
	const packagePath = path.join(packageRoot, "npm", packageDir, "package.json");
	if (!fs.existsSync(packagePath)) {
		throw new Error(`missing platform manifest: ${packagePath}`);
	}
	const platformPackage = JSON.parse(fs.readFileSync(packagePath, "utf8"));
	if (platformPackage.version !== rootPackage.version) {
		throw new Error(
			`${name} version mismatch: root=${rootPackage.version} platform=${platformPackage.version}`,
		);
	}
	if (platformPackage.name !== name) {
		throw new Error(
			`${packageDir} name mismatch: expected ${name}, got ${platformPackage.name}`,
		);
	}
	if (platformPackage.repository?.url !== expectedRepoUrl) {
		throw new Error(`${packageDir} repository.url must be ${expectedRepoUrl}`);
	}
	const expectedMain = `ipcprims.${packageDir}.node`;
	if (
		platformPackage.main !== expectedMain ||
		JSON.stringify(platformPackage.files) !== JSON.stringify([expectedMain])
	) {
		throw new Error(
			`${packageDir} main/files must reference only ${expectedMain}`,
		);
	}
	for (const [field, expected] of Object.entries(
		packagePlatforms[packageDir],
	)) {
		if (JSON.stringify(platformPackage[field]) !== JSON.stringify([expected])) {
			throw new Error(`${packageDir} ${field} must be [${expected}]`);
		}
	}
	if (
		packagePlatforms[packageDir].libc === undefined &&
		platformPackage.libc !== undefined
	) {
		throw new Error(`${packageDir} must not declare libc`);
	}
	if (targeted && !requested.has(packageDir)) continue;

	const packed = spawnSync(
		"npm",
		["pack", "--dry-run", "--json", "--ignore-scripts", `./npm/${packageDir}`],
		{ cwd: packageRoot, encoding: "utf8", shell: process.platform === "win32" },
	);
	if (packed.status !== 0) {
		throw new Error(
			`npm pack failed for ${name}: ${packed.stderr || packed.stdout}`,
		);
	}
	const metadata = JSON.parse(packed.stdout)[0];
	const nativeFiles = metadata.files
		.map((f) => f.path)
		.filter((p) => p.endsWith(".node"));
	if (JSON.stringify(nativeFiles) !== JSON.stringify([expectedMain])) {
		throw new Error(
			`${packageDir} packed tarball must contain ${expectedMain}`,
		);
	}
	console.log(`verified ${metadata.id}`);
	requested.delete(packageDir);
}
if (requested.size > 0) {
	throw new Error(
		`unknown platform package directories: ${[...requested].join(", ")}`,
	);
}
