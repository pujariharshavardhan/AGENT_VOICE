// Runs the E2E suite: the parallel "main" project first, then the "serial" project (tests that flip
// global server state such as "Allow web access" must not overlap with tests that need the web).
// Extra CLI args are forwarded to both runs, e.g.  npm run e2e -- -g "voice"
import { spawnSync } from "node:child_process";

const extra = process.argv.slice(2);
let code = 0;
for (const project of ["main", "serial"]) {
  const r = spawnSync("npx", ["playwright", "test", "-c", "e2e", `--project=${project}`, ...extra], {
    stdio: "inherit",
    shell: process.platform === "win32",
    env: { ...process.env, E2E_PROJECT: project },
  });
  if (r.status !== 0) code = r.status ?? 1;
}
process.exit(code);
