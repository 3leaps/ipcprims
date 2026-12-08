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

test("matchesExpectedPublisher accepts flat, nested oidcConfig, and .github/workflows/ prefix forms", () => {
  assert.equal(
    matchesExpectedPublisher({
      type: "github",
      repository: "3leaps/ipcprims",
      workflow: "registry-publish.yml",
      environment: "publish-npm",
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
      },
    }),
    true,
  );
  assert.equal(
    matchesExpectedPublisher({
      type: "github",
      repository: "3leaps/ipcprims",
      workflow: "typescript-publish-npm.yml",
      environment: "publish-npm",
    }),
    false,
  );
  assert.equal(
    matchesExpectedPublisher({
      type: "github",
      repository: "3leaps/ipcprims",
      workflow: "registry-publish.yml",
      environment: "",
    }),
    false,
  );
});

test("verifyPackageTrustList rejects invalid JSON, wrong workflow, and missing environment", () => {
  assert.throws(
    () => verifyPackageTrustList("@3leaps/ipcprims", "not-json"),
    /did not return valid JSON/,
  );
  assert.throws(
    () =>
      verifyPackageTrustList(
        "@3leaps/ipcprims",
        JSON.stringify([
          {
            type: "github",
            repository: "3leaps/ipcprims",
            file: "typescript-publish-npm.yml",
            environment: "publish-npm",
          },
        ]),
      ),
    /missing trusted publisher.*npm trust github @3leaps\/ipcprims --file registry-publish\.yml/,
  );
});

test("checkAllNpmTrust queries all 6 packages via npm trust list --json", () => {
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
  console.log(JSON.stringify([{ type: "github", repository: "3leaps/ipcprims", file: "old.yml", environment: "publish-npm" }]));
  process.exit(0);
}
console.log(JSON.stringify([{ type: "github", owner: "3leaps", repository: "ipcprims", workflow: "registry-publish.yml", environment: "publish-npm" }]));
`,
  );
  chmodSync(fakeNpm, 0o755);

  assert.doesNotThrow(() => checkAllNpmTrust({ npmBin: fakeNpm }));
  process.env.FAIL_PKG = "@3leaps/ipcprims-linux-x64-musl";
  try {
    assert.throws(
      () => checkAllNpmTrust({ npmBin: fakeNpm }),
      /@3leaps\/ipcprims-linux-x64-musl: missing trusted publisher/,
    );
  } finally {
    delete process.env.FAIL_PKG;
  }
});
