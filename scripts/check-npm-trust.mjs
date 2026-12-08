#!/usr/bin/env node
// Pre-tag npm Trusted Publisher verifier across all 6 @3leaps/ipcprims* packages.
// Queries `npm trust list <pkg> --json` and asserts that each package has an
// active GitHub Actions trusted publisher bound to repository `3leaps/ipcprims`,
// workflow file `registry-publish.yml`, environment `publish-npm`, and direct
// publish permission (`createPackage`) when permissions are reported.

import { spawnSync } from "node:child_process";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

export const EXPECTED_PACKAGES = [
  "@3leaps/ipcprims",
  "@3leaps/ipcprims-darwin-arm64",
  "@3leaps/ipcprims-linux-arm64-gnu",
  "@3leaps/ipcprims-linux-x64-gnu",
  "@3leaps/ipcprims-linux-x64-musl",
  "@3leaps/ipcprims-win32-x64-msvc",
];

export const EXPECTED_REPOSITORY = "3leaps/ipcprims";
export const EXPECTED_WORKFLOW = "registry-publish.yml";
export const EXPECTED_ENVIRONMENT = "publish-npm";

function normalizeWorkflowName(raw) {
  if (typeof raw !== "string") return "";
  return raw.trim().replace(/^\.github\/workflows\//, "");
}

function normalizeRepository(entry) {
  if (typeof entry?.repository === "string" && entry.repository.includes("/")) {
    return entry.repository.trim();
  }
  const owner = entry?.owner ?? entry?.organization ?? entry?.org ?? entry?.attributes?.owner;
  const repo = entry?.repository ?? entry?.repo ?? entry?.attributes?.repository;
  if (typeof owner === "string" && typeof repo === "string" && owner && repo) {
    return `${owner.trim()}/${repo.trim()}`;
  }
  return "";
}

function hasPublishPermission(entry, cfg) {
  const perms = entry.permissions ?? cfg.permissions;
  if (perms === undefined) return true;
  if (!Array.isArray(perms)) return false;
  return perms.includes("createPackage") || perms.includes("publish");
}

export function parseTrustListOutput(pkg, rawText) {
  const text = String(rawText ?? "").trim();
  if (!text) return [];

  // Try single JSON document first (array, wrapper object, or single flat object).
  try {
    const parsed = JSON.parse(text);
    if (Array.isArray(parsed)) return parsed;
    if (parsed && typeof parsed === "object") {
      if (Array.isArray(parsed.configs)) return parsed.configs;
      if (Array.isArray(parsed.publishers)) return parsed.publishers;
      if (Array.isArray(parsed.data)) return parsed.data;
      return [parsed];
    }
    throw new Error(`${pkg}: unexpected npm trust list JSON shape`);
  } catch (singleErr) {
    // npm 11.x `npm trust list --json` prints one pretty-printed JSON object
    // per binding separated by newlines when multiple bindings exist.
    if (!text.startsWith("{")) {
      throw new Error(`${pkg}: npm trust list did not return valid JSON (${singleErr.message})`);
    }
  }

  const objects = [];
  let i = 0;
  while (i < text.length) {
    while (i < text.length && /\s/.test(text[i])) i += 1;
    if (i >= text.length) break;
    if (text[i] !== "{") {
      throw new Error(`${pkg}: npm trust list did not return valid JSON (unexpected token at offset ${i})`);
    }
    const start = i;
    let depth = 0;
    let inString = false;
    let escape = false;
    for (; i < text.length; i += 1) {
      const ch = text[i];
      if (inString) {
        if (escape) {
          escape = false;
        } else if (ch === "\\") {
          escape = true;
        } else if (ch === '"') {
          inString = false;
        }
        continue;
      }
      if (ch === '"') {
        inString = true;
      } else if (ch === "{") {
        depth += 1;
      } else if (ch === "}") {
        depth -= 1;
        if (depth === 0) {
          i += 1;
          break;
        }
      }
    }
    if (depth !== 0) {
      throw new Error(`${pkg}: npm trust list did not return valid JSON (unterminated object)`);
    }
    try {
      const item = JSON.parse(text.slice(start, i));
      if (!item || typeof item !== "object" || Array.isArray(item)) {
        throw new Error("expected object entry");
      }
      objects.push(item);
    } catch (err) {
      throw new Error(`${pkg}: npm trust list did not return valid JSON (${err.message})`);
    }
  }
  return objects;
}

export function matchesExpectedPublisher(entry, {
  repository = EXPECTED_REPOSITORY,
  workflow = EXPECTED_WORKFLOW,
  environment = EXPECTED_ENVIRONMENT,
} = {}) {
  if (!entry || typeof entry !== "object") return false;
  const cfg = entry.oidcConfig ?? entry.github ?? entry.attributes ?? entry;
  const type = String(entry.type ?? entry.provider ?? cfg.type ?? "github").toLowerCase();
  if (type && !type.includes("github")) return false;
  const repo = normalizeRepository(cfg) || normalizeRepository(entry);
  const wf = normalizeWorkflowName(
    cfg.workflow ?? cfg.file ?? cfg.workflowName ?? cfg.workflow_file ?? entry.workflow ?? entry.file,
  );
  const env = String(cfg.environment ?? entry.environment ?? "").trim();
  if (repo !== repository || wf !== workflow || env !== environment) return false;
  return hasPublishPermission(entry, cfg);
}

export function verifyPackageTrustList(pkg, rawJson, expected = {}) {
  const entries = parseTrustListOutput(pkg, rawJson);
  const matching = entries.filter((entry) => matchesExpectedPublisher(entry, expected));
  if (matching.length === 0) {
    const wantRepo = expected.repository ?? EXPECTED_REPOSITORY;
    const wantWf = expected.workflow ?? EXPECTED_WORKFLOW;
    const wantEnv = expected.environment ?? EXPECTED_ENVIRONMENT;
    throw new Error(
      `${pkg}: missing trusted publisher for repo=${wantRepo} workflow=${wantWf} environment=${wantEnv} ` +
        `(fix with: npm trust github ${pkg} --file ${wantWf} --repo ${wantRepo} --env ${wantEnv} --allow-publish -y)`,
    );
  }
  return matching.length;
}

export function checkAllNpmTrust({
  packages = EXPECTED_PACKAGES,
  npmBin = process.env.IPCPRIMS_NPM_BIN || "npm",
  expected = {},
} = {}) {
  for (const pkg of packages) {
    const res = spawnSync(npmBin, ["trust", "list", pkg, "--json"], {
      encoding: "utf8",
    });
    if (res.error) {
      throw new Error(`cannot run ${npmBin}: ${res.error.message}`);
    }
    if (res.status !== 0) {
      const detail = `${res.stderr || ""}${res.stdout || ""}`.trim();
      throw new Error(
        `${pkg}: '${npmBin} trust list ${pkg} --json' failed (requires npm >= 11.10.0 and npm login session)${detail ? `:\n${detail}` : ""}`,
      );
    }
    verifyPackageTrustList(pkg, res.stdout, expected);
  }
}

function main() {
  let workflow = EXPECTED_WORKFLOW;
  let environment = EXPECTED_ENVIRONMENT;
  let repository = EXPECTED_REPOSITORY;
  const argv = process.argv.slice(2);
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i] === "--workflow" && argv[i + 1]) {
      workflow = argv[++i];
    } else if (argv[i] === "--environment" && argv[i + 1]) {
      environment = argv[++i];
    } else if (argv[i] === "--repository" && argv[i + 1]) {
      repository = argv[++i];
    } else {
      throw new Error(`unknown argument: ${argv[i]}`);
    }
  }
  checkAllNpmTrust({ expected: { repository, workflow, environment } });
  console.log(
    `[ok] npm trusted publisher verified across ${EXPECTED_PACKAGES.length} packages (${repository}, ${workflow}, env=${environment})`,
  );
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    main();
  } catch (error) {
    console.error(`error: ${error.message}`);
    process.exitCode = 1;
  }
}
