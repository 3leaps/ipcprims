#!/usr/bin/env node

import { spawnSync } from "node:child_process";
import {
  copyFileSync,
  existsSync,
  mkdtempSync,
  mkdirSync,
  readFileSync,
  realpathSync,
  renameSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = dirname(fileURLToPath(import.meta.url));
const defaultRoot = resolve(scriptDir, "..");
const platformNames = [
  "@3leaps/ipcprims-darwin-arm64",
  "@3leaps/ipcprims-linux-arm64-gnu",
  "@3leaps/ipcprims-linux-x64-gnu",
  "@3leaps/ipcprims-linux-x64-musl",
  "@3leaps/ipcprims-win32-x64-msvc",
];
const nativeDirectories = [
  "darwin-arm64",
  "linux-arm64-gnu",
  "linux-x64-gnu",
  "linux-x64-musl",
  "win32-x64-msvc",
];
const baseOwnedPaths = [
  "VERSION",
  "Cargo.toml",
  "Cargo.lock",
  "bindings/typescript/package.json",
  "bindings/typescript/package-lock.json",
  ...nativeDirectories.map(
    (directory) => `bindings/typescript/npm/${directory}/package.json`,
  ),
];
const legacyGoOwnedPaths = ["bindings/go/ipcprims/go.mod"];
const rootGoModulePath = "github.com/3leaps/ipcprims";
const goModulePath = "github.com/3leaps/ipcprims/bindings/go/ipcprims";
const goPlatforms = [
  "darwin-amd64",
  "darwin-arm64",
  "linux-amd64",
  "linux-amd64-musl",
  "linux-arm64",
  "linux-arm64-musl",
  "windows-amd64",
];
const semverSource =
  "(?:0|[1-9]\\d*)\\.(?:0|[1-9]\\d*)\\.(?:0|[1-9]\\d*)(?:-(?:(?:0|[1-9]\\d*|\\d*[A-Za-z-][0-9A-Za-z-]*)(?:\\.(?:0|[1-9]\\d*|\\d*[A-Za-z-][0-9A-Za-z-]*))*))?(?:\\+(?:[0-9A-Za-z-]+(?:\\.[0-9A-Za-z-]+)*))?";
const semverPattern = new RegExp(`^${semverSource}$`);

function fail(message) {
  throw new Error(message);
}

function parseArguments(argv) {
  const values = [...argv];
  const command = values.shift();
  let root = defaultRoot;

  for (let index = 0; index < values.length; index += 1) {
    if (values[index] === "--root") {
      if (!values[index + 1]) {
        fail("--root requires a path");
      }
      root = resolve(values[index + 1]);
      values.splice(index, 2);
      index -= 1;
    }
  }

  return { command, root, values };
}

function readJson(path) {
  try {
    return JSON.parse(readFileSync(path, "utf8"));
  } catch (error) {
    fail(`cannot parse JSON ${path}: ${error.message}`);
  }
}

export function readReleasePlan(root, version = readCanonicalVersion(root)) {
  const relativePath = `docs/releases/v${version}.json`;
  const path = join(root, relativePath);
  if (!existsSync(path)) fail(`release plan is missing: ${relativePath}`);
  return { plan: validateReleasePlan(readJson(path), version), path, relativePath };
}

export function readReleasePlanAt(root, commit, version) {
  const relativePath = `docs/releases/v${version}.json`;
  const result = spawnSync("git", ["cat-file", "blob", `${commit}:${relativePath}`], { cwd: root, encoding: "utf8" });
  if (result.status !== 0) fail(`release plan is missing at ${commit}: ${relativePath}`);
  let plan;
  try {
    plan = JSON.parse(result.stdout);
  } catch (error) {
    fail(`cannot parse JSON ${relativePath} at ${commit}: ${error.message}`);
  }
  return { plan: validateReleasePlan(plan, version), relativePath };
}

// The C-ABI FFI surface (ffi/ipcprims-ffi) is active in 0.2.x and scheduled to
// retire in 0.3.0 together with cgo Go bindings when Profile B pure-Go lands.
function requiresFfiSurface(version) {
  const core = String(version).split(/[+-]/)[0] ?? "";
  const parts = core.split(".").map(Number);
  if (parts.length !== 3 || parts.some((n) => !Number.isInteger(n))) return true;
  const [major, minor] = parts;
  return major === 0 && minor < 3;
}

function validateReleasePlan(plan, version) {
  const errors = [];
  if (plan.schema !== "ipcprims-release-plan/v1") errors.push("unknown release plan schema");
  if (plan.version !== version) errors.push(`release plan version is ${JSON.stringify(plan.version)}, expected ${version}`);
  if (plan.provenance_policy !== "commit_footer") errors.push("release plan provenance_policy must be commit_footer");
  const surfaces = plan.surfaces;
  if (!surfaces || typeof surfaces !== "object" || Array.isArray(surfaces)) {
    errors.push("release plan surfaces object is missing");
  } else {
    const hasFfi = requiresFfiSurface(version);
    const expectedSurfaceNames = ["cli", ...(hasFfi ? ["ffi"] : []), "go", "rust", "typescript"];
    const actualSurfaceNames = Object.keys(surfaces).sort();
    if (JSON.stringify(actualSurfaceNames) !== JSON.stringify(expectedSurfaceNames)) {
      errors.push(`release plan surface set must be exactly ${expectedSurfaceNames.join(", ")}`);
    }
    for (const name of hasFfi ? ["rust", "cli", "ffi"] : ["rust", "cli"]) {
      if (surfaces[name]?.disposition !== "publish") errors.push(`${name} disposition must be publish`);
    }
    for (const name of ["go", "typescript"]) {
      const surface = surfaces[name];
      if (!surface || !["publish", "skip"].includes(surface.disposition)) {
        errors.push(`${name} disposition must be publish or skip`);
        continue;
      }
      if (surface.disposition === "skip") {
        try { validateSemver(surface.retained_version, `${name} retained_version`); }
        catch (error) { errors.push(error.message); }
        if (surface.retained_version === version) errors.push(`${name} skip retained_version must differ from the release version`);
      } else if ("retained_version" in surface) {
        errors.push(`${name} retained_version is only valid for skip`);
      }
    }
    if (surfaces.go && !["pre_build", "resolved"].includes(surfaces.go.lock_phase)) {
      errors.push("go lock_phase must be pre_build or resolved");
    }
    if (surfaces.go?.disposition === "skip" && surfaces.go.lock_phase !== "resolved") {
      errors.push("skipped go surface must use resolved lock_phase");
    }
    if (
      surfaces.typescript?.lock_phase !== undefined &&
      !["resolved", "pre_registry"].includes(surfaces.typescript.lock_phase)
    ) {
      errors.push("typescript lock_phase is retired; omit it");
    }
  }
  if (errors.length) fail(errors.join("; "));
  return plan;
}

function plannedVersion(surface, releaseVersion) {
  return surface.disposition === "publish" ? releaseVersion : surface.retained_version;
}

function writeJsonAtomic(path, value) {
  writeTextAtomic(path, `${JSON.stringify(value, null, 2)}\n`);
}

function writeTextAtomic(path, value) {
  const temporary = `${path}.version-pack-${process.pid}`;
  writeFileSync(temporary, value);
  renameSync(temporary, path);
}

function validateSemver(value, label = "version") {
  if (!semverPattern.test(value)) {
    fail(`${label} is not canonical SemVer: ${JSON.stringify(value)}`);
  }
  return value;
}

function readCanonicalVersion(root) {
  const contents = readFileSync(join(root, "VERSION"), "utf8");
  const match = contents.match(/^([^\r\n]+)\n$/);
  if (!match) {
    fail("VERSION must contain one canonical SemVer followed by LF");
  }
  return validateSemver(match[1], "VERSION");
}

function run(root, command, args, options = {}) {
  const result = spawnSync(command, args, {
    cwd: root,
    encoding: "utf8",
    ...options,
  });
  if (result.error) {
    fail(`cannot run ${command}: ${result.error.message}`);
  }
  if (result.status !== 0) {
    const detail = `${result.stderr || ""}${result.stdout || ""}`.trim();
    fail(
      `${command} ${args.join(" ")} failed${detail ? `:\n${detail}` : ""}`,
    );
  }
  return result.stdout;
}

function ownedPathsForRoot(root) {
  const paths = [...baseOwnedPaths];
  if (existsSync(join(root, "go.mod"))) {
    paths.push("go.mod");
  }
  if (existsSync(join(root, "bindings/go/ipcprims"))) {
    paths.push(...legacyGoOwnedPaths);
  }
  return paths;
}

function preflight(root) {
  const owned = ownedPathsForRoot(root);
  for (const relativePath of owned) {
    const path = join(root, relativePath);
    if (!existsSync(path)) {
      fail(`required version-pack path is missing: ${relativePath}`);
    }
  }

  for (const relativePath of owned.filter((path) => path.endsWith(".json"))) {
    readJson(join(root, relativePath));
  }

  run(root, "cargo", ["set-version", "-V"]);
  const metadata = JSON.parse(
    run(root, "cargo", ["metadata", "--no-deps", "--format-version", "1"]),
  );
  const paths = new Set(owned);
  const canonicalRoot = realpathSync(root);
  for (const pkg of metadata.packages) {
    const manifestPath = relative(
      canonicalRoot,
      realpathSync(pkg.manifest_path),
    );
    if (manifestPath.startsWith("..")) {
      fail(`workspace manifest escapes repository root: ${pkg.manifest_path}`);
    }
    paths.add(manifestPath);
  }
  return [...paths];
}

function cargoMetadata(root, locked = true) {
  const args = ["metadata", "--no-deps", "--format-version", "1"];
  if (locked) {
    args.push("--locked");
  }
  return JSON.parse(run(root, "cargo", args));
}

function checkCargo(root, expected, errors) {
  let metadata;
  try {
    metadata = cargoMetadata(root);
  } catch (error) {
    errors.push(`Cargo workspace/lock metadata is stale: ${error.message}`);
    return;
  }

  const workspaceMembers = new Set(metadata.workspace_members);
  const workspacePackages = metadata.packages.filter((pkg) =>
    workspaceMembers.has(pkg.id),
  );
  if (workspacePackages.length === 0) {
    errors.push("Cargo metadata returned no workspace packages");
    return;
  }

  for (const pkg of workspacePackages) {
    if (pkg.version !== expected) {
      errors.push(
        `Cargo workspace package ${pkg.name} is ${pkg.version}, expected ${expected}`,
      );
    }
    for (const dependency of pkg.dependencies) {
      if (
        (dependency.name === "ipcprims" || dependency.name.startsWith("ipcprims-")) &&
        dependency.source === null &&
        dependency.req !== "*" &&
        dependency.req !== expected &&
        dependency.req !== `=${expected}` &&
        dependency.req !== `^${expected}`
      ) {
        errors.push(
          `Cargo internal dependency ${pkg.name} -> ${dependency.name} pins ${dependency.req}, expected ${expected}`,
        );
      }
    }
  }
}

function checkNoOptionalPins(value, label, errors) {
  if (value !== undefined) {
    errors.push(`${label} must be absent; platform pins are injected at publish time`);
  }
}

const registryTarballPrefix = "https://registry.npmjs.org/";
const unscopedSegment = "[a-z0-9~-](?:[a-z0-9._~-]*[a-z0-9_~-])?";
const scopedSegment = "[a-z0-9_~-](?:[a-z0-9._~-]*[a-z0-9_~-])?";
const packageNamePattern = `(?:@${scopedSegment}/${scopedSegment}|${unscopedSegment})`;
const packageNameRe = new RegExp(`^${packageNamePattern}$`);
const installPathRe = new RegExp(
  `^node_modules/${packageNamePattern}(?:/node_modules/${packageNamePattern})*$`,
);
const sha512Re = /^sha512-[A-Za-z0-9+/]{86}==$/;
const semverRe = /^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?$/;
const dotIdentifiers = "[0-9A-Za-z-]+(?:\\.[0-9A-Za-z-]+)*";
const partialVersion = `v?(?:[0-9]+|[xX*])(?:\\.(?:[0-9]+|[xX*])){0,2}(?:-${dotIdentifiers})?(?:\\+${dotIdentifiers})?`;
const comparator = `(?:[<>]=?|=|\\^|~)?\\s*${partialVersion}`;
const rangeSet = `(?:${partialVersion}\\s+-\\s+${partialVersion}|${comparator}(?:\\s+${comparator})*)`;
const registryRangeRe = new RegExp(`^\\s*${rangeSet}(?:\\s*\\|\\|\\s*${rangeSet})*\\s*$`);
const distTagRe = /^[A-Za-z][A-Za-z0-9_-]*$/;
const tarballSuffixRe = /\.(?:tgz|tar\.gz|tar)\s*$/i;
const isRegistrySpec = (spec) =>
  !tarballSuffixRe.test(spec) &&
  (spec === "" || registryRangeRe.test(spec) || distTagRe.test(spec));

function lockFolderName(key) {
  const rest = key.startsWith("node_modules/") ? key.slice("node_modules/".length) : key;
  const separator = rest.lastIndexOf("/node_modules/");
  return separator < 0 ? rest : rest.slice(separator + "/node_modules/".length);
}

function registryTarballUrl(name, version) {
  return `${registryTarballPrefix}${name}/-/${name.split("/").at(-1)}-${version}.tgz`;
}

function lockShapeErrors(packages) {
  const errors = [];
  for (const [key, entry] of Object.entries(packages ?? {})) {
    if (key === "") continue;
    if (!installPathRe.test(key)) {
      errors.push(`package-lock key ${JSON.stringify(key)} is not a canonical registry install path`);
      continue;
    }
    if (entry === null || typeof entry !== "object" || Object.hasOwn(entry, "link")) {
      errors.push(`package-lock entry ${key} is a link or malformed; only registry packages are allowed`);
      continue;
    }
    const realName = entry.name ?? lockFolderName(key);
    if (typeof realName !== "string" || !packageNameRe.test(realName)) {
      errors.push(`package-lock entry ${key} has an invalid package name ${JSON.stringify(entry.name)}`);
      continue;
    }
    const expectedUrl = typeof entry.version === "string" && semverRe.test(entry.version)
      ? registryTarballUrl(realName, entry.version)
      : null;
    if (
      expectedUrl === null ||
      entry.resolved !== expectedUrl ||
      typeof entry.integrity !== "string" ||
      !sha512Re.test(entry.integrity)
    ) {
      errors.push(`package-lock entry ${key} lacks a registry tarball and sha512 integrity matching ${realName}`);
      continue;
    }
  }
  return errors;
}

export function platformLockEntries(packages) {
  const platformSet = new Set(platformNames);
  const hits = [];
  for (const [key, entry] of Object.entries(packages ?? {})) {
    if (key === "") continue;
    const candidates = [lockFolderName(key)];
    if (typeof entry?.name === "string") candidates.push(entry.name);
    if (typeof entry?.resolved === "string" && entry.resolved.startsWith(registryTarballPrefix)) {
      const path = entry.resolved.slice(registryTarballPrefix.length).split("/-/")[0];
      try { candidates.push(decodeURIComponent(path)); } catch { candidates.push(path); }
    }
    for (const candidate of candidates) {
      const normalized = candidate.toLowerCase().replace(/\.+$/, "");
      if (platformSet.has(normalized)) hits.push([key, candidate]);
    }
  }
  return hits;
}

const dependencyMapFields = [
  "dependencies",
  "devDependencies",
  "peerDependencies",
  "optionalDependencies",
];
const bundleFields = ["bundleDependencies", "bundledDependencies"];

export function checkManifestPlatformDeps(manifest, label, errors) {
  const platformSet = new Set(platformNames);
  const isPlatform = (name) => platformSet.has(name.toLowerCase().replace(/\.+$/, ""));
  if (manifest && Object.hasOwn(manifest, "overrides")) {
    errors.push(`${label}.overrides is not allowed`);
  }
  for (const field of bundleFields) {
    const value = manifest?.[field];
    if (value === undefined || typeof value === "boolean") continue;
    if (!Array.isArray(value)) {
      errors.push(`${label}.${field} must be a boolean or a list of names`);
      continue;
    }
    for (const name of value) {
      if (typeof name !== "string" || !packageNameRe.test(name) || isPlatform(name)) {
        errors.push(`${label}.${field} must not name platform package ${name}`);
      }
    }
  }
  for (const field of dependencyMapFields) {
    const deps = manifest?.[field];
    if (deps === undefined) continue;
    if (deps === null || typeof deps !== "object" || Array.isArray(deps)) {
      errors.push(`${label}.${field} is malformed; expected a name-to-spec map`);
      continue;
    }
    for (const [name, spec] of Object.entries(deps)) {
      if (isPlatform(name)) {
        errors.push(`${label}.${field} must not name platform package ${name}`);
        continue;
      }
      if (typeof spec !== "string") {
        errors.push(`${label}.${field}.${name} has a non-string spec`);
        continue;
      }
      const alias = spec.match(/^npm:(.+)@([^@]+)$/i);
      if (alias) {
        if (isPlatform(alias[1])) {
          errors.push(`${label}.${field} must not name platform package ${alias[1]}`);
        } else if (!packageNameRe.test(alias[1]) || !isRegistrySpec(alias[2])) {
          errors.push(`${label}.${field}.${name} has an unsupported alias spec ${JSON.stringify(spec)}`);
        }
      } else if (!isRegistrySpec(spec)) {
        errors.push(`${label}.${field}.${name} has an unsupported spec ${JSON.stringify(spec)}; use a registry range`);
      }
    }
  }
}

const npmInstallOverrideFiles = ["npm-shrinkwrap.json", ".npmrc", "binding.gyp"];
const npmInstallLifecycleScripts = [
  "preinstall",
  "install",
  "postinstall",
  "dependencies",
  "preprepare",
  "prepare",
  "postprepare",
  "prepublish",
  "prepublishOnly",
  "publish",
  "postpublish",
  "prepack",
  "postpack",
];

export function checkNpmInstallSurface(packageDir, manifest, errors) {
  for (const file of npmInstallOverrideFiles) {
    if (existsSync(join(packageDir, file))) {
      errors.push(`TypeScript package must not contain ${file}`);
    }
  }
  const scripts = manifest?.scripts;
  if (scripts !== undefined && (scripts === null || typeof scripts !== "object" || Array.isArray(scripts))) {
    errors.push("TypeScript root package scripts is malformed");
    return;
  }
  for (const name of npmInstallLifecycleScripts) {
    if (scripts && Object.hasOwn(scripts, name)) {
      errors.push(`TypeScript root package must not define the ${name} install lifecycle script`);
    }
  }
}

function checkJson(root, expected, plan, errors) {
  const typescriptVersion = plannedVersion(plan.surfaces.typescript, expected);
  const rootPackage = readJson(join(root, "bindings/typescript/package.json"));
  if (rootPackage.name !== "@3leaps/ipcprims") {
    errors.push("TypeScript root package name is not @3leaps/ipcprims");
  }
  if (rootPackage.version !== typescriptVersion) {
    errors.push(
      `TypeScript root package is ${rootPackage.version}, expected ${typescriptVersion}`,
    );
  }
  checkNoOptionalPins(
    rootPackage.optionalDependencies,
    "TypeScript root optionalDependencies",
    errors,
  );
  checkManifestPlatformDeps(rootPackage, "TypeScript root package", errors);
  checkNpmInstallSurface(join(root, "bindings/typescript"), rootPackage, errors);

  for (let index = 0; index < nativeDirectories.length; index += 1) {
    const directory = nativeDirectories[index];
    const expectedName = platformNames[index];
    const nativePackage = readJson(
      join(root, "bindings/typescript/npm", directory, "package.json"),
    );
    if (nativePackage.name !== expectedName) {
      errors.push(
        `TypeScript native package ${directory} is named ${JSON.stringify(nativePackage.name)}, expected ${expectedName}`,
      );
    }
    if (nativePackage.version !== typescriptVersion) {
      errors.push(
        `TypeScript native package ${expectedName} is ${nativePackage.version}, expected ${typescriptVersion}`,
      );
    }
  }

  const lock = readJson(join(root, "bindings/typescript/package-lock.json"));
  if (lock.name !== "@3leaps/ipcprims") {
    errors.push("package-lock root name is not @3leaps/ipcprims");
  }
  if (lock.version !== typescriptVersion) {
    errors.push(
      `package-lock authored root version is ${lock.version}, expected ${typescriptVersion}`,
    );
  }
  const lockRoot = lock.packages?.[""];
  if (!lockRoot) {
    errors.push('package-lock authored packages[""] entry is missing');
  } else {
    if (lockRoot.name !== "@3leaps/ipcprims") {
      errors.push('package-lock packages[""] name is not @3leaps/ipcprims');
    }
    if (lockRoot.version !== typescriptVersion) {
      errors.push(
        `package-lock packages[""] version is ${lockRoot.version}, expected ${typescriptVersion}`,
      );
    }
    checkNoOptionalPins(
      lockRoot.optionalDependencies,
      'package-lock packages[""].optionalDependencies',
      errors,
    );
  }

  checkManifestPlatformDeps(lockRoot, 'package-lock packages[""]', errors);
  errors.push(...lockShapeErrors(lock.packages));
  for (const [key, identity] of platformLockEntries(lock.packages)) {
    errors.push(
      `package-lock must not resolve platform package ${identity} (at ${key}); platform pins are injected at publish time`,
    );
  }
}

function checkGo(root, _expected, _plan, errors) {
  const rootGoModPath = join(root, "go.mod");
  if (existsSync(rootGoModPath)) {
    const rootGoMod = readFileSync(rootGoModPath, "utf8");
    const rootModuleLines = rootGoMod.match(/^module\s+(.+)$/gm) ?? [];
    if (rootModuleLines.length !== 1 || rootModuleLines[0] !== `module ${rootGoModulePath}`) {
      errors.push(`Root Go module path must be exactly ${rootGoModulePath}`);
    }
    if (/^\s*replace\b/m.test(rootGoMod)) {
      errors.push("root go.mod must not contain replace directives");
    }
  }

  const bindingsDir = join(root, "bindings/go/ipcprims");
  if (!existsSync(bindingsDir)) {
    if (!existsSync(rootGoModPath)) {
      errors.push("root go.mod is missing");
    }
    return;
  }

  const goModPath = join(bindingsDir, "go.mod");
  if (!existsSync(goModPath)) {
    errors.push("bindings/go/ipcprims/go.mod is missing");
    return;
  }
  const goMod = readFileSync(goModPath, "utf8");
  const moduleLines = goMod.match(/^module\s+(.+)$/gm) ?? [];
  if (moduleLines.length !== 1 || moduleLines[0] !== `module ${goModulePath}`) {
    errors.push(`Go module path must be exactly ${goModulePath}`);
  }
  if (/^\s*replace\b/m.test(goMod)) {
    errors.push("bindings/go/ipcprims/go.mod must not contain replace directives");
  }

  const headerPath = join(bindingsDir, "include/ipcprims.h");
  if (!existsSync(headerPath) || statSync(headerPath).size === 0) {
    errors.push("Go prebuilt header bindings/go/ipcprims/include/ipcprims.h is missing or empty");
  }
  for (const platform of goPlatforms) {
    const archivePath = join(bindingsDir, `lib/${platform}/libipcprims_ffi.a`);
    if (!existsSync(archivePath) || statSync(archivePath).size === 0) {
      errors.push(`Go prebuilt static archive bindings/go/ipcprims/lib/${platform}/libipcprims_ffi.a is missing or empty`);
    }
  }
}

function collectErrors(root) {
  const errors = [];
  let expected;
  try {
    expected = readCanonicalVersion(root);
  } catch (error) {
    return [error.message];
  }

  try {
    const { plan } = readReleasePlan(root, expected);
    checkCargo(root, expected, errors);
    checkJson(root, expected, plan, errors);
    checkGo(root, expected, plan, errors);
  } catch (error) {
    errors.push(error.message);
  }
  return errors;
}

function check(root, quiet = false) {
  const errors = collectErrors(root);
  if (errors.length > 0) {
    for (const error of errors) {
      console.error(`[ERROR] ${error}`);
    }
    fail(`version pack has ${errors.length} error(s)`);
  }
  if (!quiet) {
    console.log(`[ok] Version pack is coherent at ${readCanonicalVersion(root)}`);
  }
}

function updateJsonSurfaces(root, version) {
  const { plan } = readReleasePlan(root, version);
  if (plan.surfaces.typescript.disposition === "skip") return;
  const rootPath = join(root, "bindings/typescript/package.json");
  const rootPackage = readJson(rootPath);
  rootPackage.version = version;
  writeJsonAtomic(rootPath, rootPackage);

  for (let index = 0; index < nativeDirectories.length; index += 1) {
    const path = join(
      root,
      "bindings/typescript/npm",
      nativeDirectories[index],
      "package.json",
    );
    const nativePackage = readJson(path);
    if (nativePackage.name !== platformNames[index]) {
      fail(
        `refusing to rewrite unexpected native package ${path}: ${JSON.stringify(nativePackage.name)}`,
      );
    }
    nativePackage.version = version;
    writeJsonAtomic(path, nativePackage);
  }

  const lockPath = join(root, "bindings/typescript/package-lock.json");
  const lock = readJson(lockPath);
  if (!lock.packages?.[""]) {
    fail('package-lock authored packages[""] entry is missing');
  }
  lock.version = version;
  lock.packages[""].version = version;
  for (const [key] of platformLockEntries(lock.packages)) {
    delete lock.packages[key];
  }
  writeJsonAtomic(lockPath, lock);
}

function updateCargoWorkspaceDependencyPins(root, version) {
  const cargoPath = join(root, "Cargo.toml");
  let cargoToml = readFileSync(cargoPath, "utf8");
  let replaced = 0;
  cargoToml = cargoToml.replace(
    /^(ipcprims(?:-[A-Za-z0-9_-]+)?\s*=\s*\{[^\n]*\})$/gm,
    (line) => {
      if (!/\bversion\s*=/.test(line)) {
        fail(`workspace dependency is missing version pin: ${line}`);
      }
      replaced += 1;
      return line.replace(/\bversion\s*=\s*"[^"]+"/, `version = "${version}"`);
    },
  );
  if (replaced === 0) {
    fail("cannot find versioned ipcprims workspace dependency pins");
  }
  writeTextAtomic(cargoPath, cargoToml);
}

function withRollback(root, paths, operation) {
  const backupRoot = mkdtempSync(join(tmpdir(), "ipcprims-version-pack-"));
  try {
    for (const relativePath of paths) {
      const backupPath = join(backupRoot, relativePath);
      mkdirSync(dirname(backupPath), { recursive: true });
      copyFileSync(join(root, relativePath), backupPath);
    }
    try {
      operation();
    } catch (error) {
      for (const relativePath of paths) {
        copyFileSync(join(backupRoot, relativePath), join(root, relativePath));
      }
      throw new Error(`version-pack update rolled back: ${error.message}`);
    }
  } finally {
    rmSync(backupRoot, { recursive: true, force: true });
  }
}

export function synchronize(
  root,
  requestedVersion,
  { afterCargoSetVersion } = {},
) {
  const paths = preflight(root);
  const version = requestedVersion ?? readCanonicalVersion(root);
  validateSemver(version);

  withRollback(root, paths, () => {
    if (requestedVersion !== undefined) {
      writeTextAtomic(join(root, "VERSION"), `${version}\n`);
    }
    run(root, "cargo", ["set-version", "--workspace", version], {
      stdio: "inherit",
    });
    updateCargoWorkspaceDependencyPins(root, version);
    afterCargoSetVersion?.();
    updateJsonSurfaces(root, version);
    check(root, true);
  });

  console.log(`[ok] Version pack synchronized at ${version}`);
}

function bump(root, component) {
  const current = readCanonicalVersion(root);
  if (current.includes("-") || current.includes("+")) {
    fail(`cannot ${component}-bump prerelease/build version ${current}`);
  }
  let [major, minor, patch] = current.split(".").map(Number);
  if (component === "patch") {
    patch += 1;
  } else if (component === "minor") {
    minor += 1;
    patch = 0;
  } else if (component === "major") {
    major += 1;
    minor = 0;
    patch = 0;
  } else {
    fail(`unknown bump component: ${component}`);
  }
  synchronize(root, `${major}.${minor}.${patch}`);
}

function main() {
  const { command, root, values } = parseArguments(process.argv.slice(2));
  switch (command) {
    case "plan-check":
      if (values.length !== 0) fail("plan-check takes no positional arguments");
      readReleasePlan(root);
      console.log(`[ok] Release plan is valid at ${readCanonicalVersion(root)}`);
      break;
    case "check":
      if (values.length !== 0) fail("check takes no positional arguments");
      check(root);
      break;
    case "sync":
      if (values.length !== 0) fail("sync takes no positional arguments");
      synchronize(root);
      break;
    case "set":
      if (values.length !== 1) fail("set requires exactly one SemVer");
      synchronize(root, validateSemver(values[0]));
      break;
    case "bump":
      if (values.length !== 1) {
        fail("bump requires one of: patch, minor, major");
      }
      bump(root, values[0]);
      break;
    case "owned-paths":
      if (values.length !== 0) {
        fail("owned-paths takes no positional arguments");
      }
      console.log(preflight(root).join("\n"));
      break;
    default:
      fail(
        "usage: version-pack.mjs <plan-check|check|sync|set VERSION|bump patch|minor|major|owned-paths> [--root PATH]",
      );
  }
}

if (
  process.argv[1] &&
  existsSync(process.argv[1]) &&
  realpathSync(process.argv[1]) === realpathSync(fileURLToPath(import.meta.url))
) {
  try {
    main();
  } catch (error) {
    console.error(`[ERROR] ${error.message}`);
    process.exitCode = 1;
  }
}
