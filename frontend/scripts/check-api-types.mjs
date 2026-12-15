// Fails when lib/api/schema.ts is stale relative to ../contracts/openapi.json.
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const fresh = join(mkdtempSync(join(tmpdir(), "wi-api-")), "schema.ts");
execFileSync("npx", ["openapi-typescript", "../contracts/openapi.json", "-o", fresh], {
  stdio: "ignore",
});
if (readFileSync(fresh, "utf8") !== readFileSync("lib/api/schema.ts", "utf8")) {
  console.error("lib/api/schema.ts is stale: run `npm run gen:api`");
  process.exit(1);
}
console.log("API types match contracts/openapi.json");
