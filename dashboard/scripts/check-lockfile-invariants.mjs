#!/usr/bin/env node
/**
 * Verify Dependabot minimatch remediation lockfile invariants.
 *
 * Default mode checks dashboard/package-lock.json.
 * --check-root checks BOTH dashboard/package-lock.json and repository root state:
 * either Option A (both root package.json and package-lock.json absent) or
 * Option B (reviewed root lockfile invariants).
 */

import { existsSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const scriptDir = dirname(fileURLToPath(import.meta.url));
const dashboardRoot = resolve(scriptDir, "..");
const repoRoot = resolve(dashboardRoot, "..");

const failures = [];

function readJsonLock(filePath) {
  if (!existsSync(filePath)) {
    failures.push(`missing lockfile: ${filePath}`);
    return null;
  }
  try {
    const parsed = JSON.parse(readFileSync(filePath, "utf8"));
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
      failures.push(`invalid JSON object in ${filePath}: expected non-null object`);
      return null;
    }
    return parsed;
  } catch (error) {
    failures.push(`invalid JSON in ${filePath}: ${error.message}`);
    return null;
  }
}

function expectEqual(label, actual, expected) {
  if (actual !== expected) {
    failures.push(`${label}: expected ${JSON.stringify(expected)}, got ${JSON.stringify(actual)}`);
  }
}

function packageVersion(lock, packagePath, label) {
  if (lock?.packages === null || typeof lock?.packages !== "object" || Array.isArray(lock?.packages)) {
    failures.push(`${label}: missing lockfile package entry ${packagePath}`);
    return undefined;
  }
  const entry = Object.hasOwn(lock.packages, packagePath) ? lock.packages[packagePath] : undefined;
  if (entry === undefined) {
    failures.push(`${label}: missing lockfile package entry ${packagePath}`);
    return undefined;
  }
  return entry.version;
}

function checkDashboard() {
  const lockPath = resolve(dashboardRoot, "package-lock.json");
  const lock = readJsonLock(lockPath);
  if (lock === null) return;

  expectEqual("dashboard lockfileVersion", lock.lockfileVersion, 2);
  expectEqual(
    "dashboard @raycast/api version",
    packageVersion(lock, "node_modules/@raycast/api", "dashboard @raycast/api"),
    "1.39.3",
  );
  expectEqual(
    "dashboard zod version",
    packageVersion(lock, "node_modules/zod", "dashboard zod"),
    "4.6.6",
  );
  expectEqual(
    "dashboard root minimatch version",
    packageVersion(lock, "node_modules/minimatch", "dashboard minimatch"),
    "3.1.5",
  );
  expectEqual(
    "dashboard @typescript-eslint/typescript-estree minimatch version",
    packageVersion(
      lock,
      "node_modules/@typescript-eslint/typescript-estree/node_modules/minimatch",
      "dashboard nested minimatch",
    ),
    "11.0.8",
  );
}

function checkRoot() {
  const rootPkg = resolve(repoRoot, "package.json");
  const rootLock = resolve(repoRoot, "package-lock.json");

  // Option A: unused root Node package removed entirely.
  if (!existsSync(rootPkg) && !existsSync(rootLock)) {
    return;
  }

  // Option B: reviewed root lockfile invariants.
  if (existsSync(rootPkg) && existsSync(rootLock)) {
    const lock = readJsonLock(rootLock);
    if (lock === null) return;

    expectEqual("root lock name", lock.name, "raycast_ext");
    expectEqual("root lockfileVersion", lock.lockfileVersion, 3);
    expectEqual(
      "root minimatch version",
      packageVersion(lock, "node_modules/minimatch", "root minimatch"),
      "11.0.8",
    );
    expectEqual(
      "root filelist minimatch version",
      packageVersion(lock, "node_modules/filelist/node_modules/minimatch", "root filelist minimatch"),
      "5.1.9",
    );
    return;
  }

  failures.push(
    "root package.json and package-lock.json must both be absent (Option A) or both be present (Option B)",
  );
}

const cliArgs = process.argv.slice(2);
const unknownArgs = cliArgs.filter((arg) => arg !== "--check-root");
if (unknownArgs.length > 0) {
  failures.push(`unknown argument(s): ${unknownArgs.join(", ")}`);
} else {
  checkDashboard();
  if (cliArgs.includes("--check-root")) {
    checkRoot();
  }
}

if (failures.length > 0) {
  for (const failure of failures) {
    console.error(`FAIL: ${failure}`);
  }
  process.exit(1);
}

console.log(
  cliArgs.includes("--check-root")
    ? "OK: dashboard and root lockfile invariants verified (Option A absent or Option B verified)"
    : "OK: dashboard lockfile invariants verified",
);
