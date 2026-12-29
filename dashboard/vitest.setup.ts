import { mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const fixtureHome = join(tmpdir(), `raycast-wizard-c-${process.pid}`, "fixture-home");
mkdirSync(fixtureHome, { recursive: true });
process.env.HOME = fixtureHome;
