import assert from "node:assert/strict";
import { chmodSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import {
  EXPECTED_PACKAGES,
  checkAllNpmTrust,
  matchesExpectedPublisher,
  verifyPackageTrustList,
} from "./check-npm-trust.mjs";

const dirs = [];
after(() => {
  for (const d of dirs) rmSync(d, { recursive: true, force: true });
});

test("EXPECTED_PACKAGES covers all 6 @3leaps/ipcprims* packages", () => {
  assert.equal(EXPECTED_PACKAGES.length, 6);
  assert.ok(EXPECTED_PACKAGES.includes("@3leaps/ipcprims"));
  assert.ok(EXPECTED_PACKAGES.includes("@3leaps/ipcprims-win32-x64-msvc"));
});

test("matchesExpectedPublisher enforces GitHub repo, workflow, env, and createPackage permission", () => {
  assert.equal(
    matchesExpectedPublisher({
      id: "trust-1",
      type: "github",
      repository: "3leaps/ipcprims",
      file: "registry-publish.yml",
      environment: "publish-npm",
      permissions: ["createPackage"],
    }),
    true,
  );
  assert.equal(
    matchesExpectedPublisher({
      type: "GitHub Actions",
      oidcConfig: {
        owner: "3leaps",
        repository: "ipcprims",
        file: ".github/workflows/registry-publish.yml",
        environment: "publish-npm",
        permissions: ["createPackage", "createStagedPackage"],
      },
    }),
    true,
  );
  // Stage-only permission is insufficient for direct npm publish.
  assert.equal(
    matchesExpectedPublisher({
      type: "github",
      repository: "3leaps/ipcprims",
      file: "registry-publish.yml",
      environment: "publish-npm",
      permissions: ["createStagedPackage"],
    }),
    false,
  );
  assert.equal(
    matchesExpectedPublisher({
      type: "github",
      repository: "3leaps/ipcprims",
      file: "registry-publish.yml",
      environment: "publish-npm",
      permissions: [],
    }),
    false,
  );
  assert.equal(
    matchesExpectedPublisher({
      type: "github",
      repository: "3leaps/ipcprims",
      workflow: "typescript-publish-npm.yml",
      environment: "publish-npm",
      permissions: ["createPackage"],
    }),
    false,
  );
  assert.equal(
    matchesExpectedPublisher({
      type: "github",
      repository: "3leaps/ipcprims",
      workflow: "registry-publish.yml",
      environment: "",
      permissions: ["createPackage"],
    }),
    false,
  );
});

test("verifyPackageTrustList accepts npm 11.x single-object and concatenated multi-object JSON output", () => {
  const singleFlat = JSON.stringify(
    {
      id: "abc-123",
      type: "github",
      file: "registry-publish.yml",
      repository: "3leaps/ipcprims",
      environment: "publish-npm",
      permissions: ["createPackage"],
    },
    null,
    2,
  );
  assert.equal(verifyPackageTrustList("@3leaps/ipcprims", singleFlat), 1);

  const multiStream =
    JSON.stringify(
      {
        id: "old-1",
        type: "github",
        file: "typescript-publish-npm.yml",
        repository: "3leaps/ipcprims",
        environment: "publish-npm",
        permissions: ["createPackage"],
      },
      null,
      2,
    ) +
    "\n" +
    JSON.stringify(
      {
        id: "new-2",
        type: "github",
        file: "registry-publish.yml",
        repository: "3leaps/ipcprims",
        environment: "publish-npm",
        permissions: ["createPackage"],
      },
      null,
      2,
    ) +
    "\n";
  assert.equal(verifyPackageTrustList("@3leaps/ipcprims", multiStream), 1);
});

test("verifyPackageTrustList rejects invalid JSON, stage-only permissions, and wrong workflow with --allow-publish hint", () => {
  assert.throws(
    () => verifyPackageTrustList("@3leaps/ipcprims", "not-json"),
    /did not return valid JSON/,
  );
  assert.throws(
    () => verifyPackageTrustList("@3leaps/ipcprims", '{"id":"x"}\ntrailing'),
    /did not return valid JSON/,
  );
  const stageOnly = JSON.stringify(
    {
      type: "github",
      file: "registry-publish.yml",
      repository: "3leaps/ipcprims",
      environment: "publish-npm",
      permissions: ["createStagedPackage"],
    },
    null,
    2,
  );
  assert.throws(
    () => verifyPackageTrustList("@3leaps/ipcprims", stageOnly),
    /missing trusted publisher.*--allow-publish -y/,
  );
});

test("checkAllNpmTrust queries all 6 packages via npm trust list --json (npm 11.x flat-object format)", () => {
  const dir = mkdtempSync(join(tmpdir(), "ipcprims-npm-trust-test-"));
  dirs.push(dir);
  const fakeNpm = join(dir, "fake-npm");
  const seenFile = join(dir, "seen.txt");
  writeFileSync(
    fakeNpm,
    `#!/usr/bin/env node
const fs = require("node:fs");
const args = process.argv.slice(2);
if (args[0] !== "trust" || args[1] !== "list" || args[3] !== "--json") process.exit(2);
const pkg = args[2];
fs.appendFileSync(${JSON.stringify(seenFile)}, pkg + "\\n");
if (process.env.FAIL_PKG === pkg) {
  console.log(JSON.stringify({ type: "github", repository: "3leaps/ipcprims", file: "old.yml", environment: "publish-npm", permissions: ["createPackage"] }, null, 2));
  process.exit(0);
}
console.log(JSON.stringify({ id: "t-1", type: "github", repository: "3leaps/ipcprims", file: "registry-publish.yml", environment: "publish-npm", permissions: ["createPackage"] }, null, 2));
`,
  );
  chmodSync(fakeNpm, 0o755);

  assert.doesNotThrow(() => checkAllNpmTrust({ npmBin: fakeNpm }));
  process.env.FAIL_PKG = "@3leaps/ipcprims-linux-x64-musl";
  try {
    assert.throws(
      () => checkAllNpmTrust({ npmBin: fakeNpm }),
      /@3leaps\/ipcprims-linux-x64-musl: missing trusted publisher.*--allow-publish -y/,
    );
  } finally {
    delete process.env.FAIL_PKG;
  }
});
