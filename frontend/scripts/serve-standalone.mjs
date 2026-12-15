// Runs the production standalone server exactly as the Docker image does, after
// copying the static assets that `output: "standalone"` leaves out.
import { spawn } from "node:child_process";
import { cpSync, existsSync } from "node:fs";

const root = ".next/standalone";
if (!existsSync(`${root}/server.js`)) {
  console.error("Run `npm run build` first.");
  process.exit(1);
}
cpSync("public", `${root}/public`, { recursive: true });
cpSync(".next/static", `${root}/.next/static`, { recursive: true });
const server = spawn(process.execPath, [`${root}/server.js`], { stdio: "inherit" });
for (const signal of ["SIGINT", "SIGTERM"]) {
  process.on(signal, () => server.kill(signal));
}
server.on("exit", (code) => process.exit(code ?? 0));
