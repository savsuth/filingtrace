// Fails when the types in lib/api are stale relative to ../contracts.
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

const directory = mkdtempSync(join(tmpdir(), "wi-api-"));
for (const [contract, types] of [
  ["openapi.json", "schema.ts"],
  ["manage.json", "manage-schema.ts"],
]) {
  const fresh = join(directory, types);
  execFileSync("npx", ["openapi-typescript", `../contracts/${contract}`, "-o", fresh], {
    stdio: "ignore",
  });
  if (readFileSync(fresh, "utf8") !== readFileSync(`lib/api/${types}`, "utf8")) {
    console.error(`lib/api/${types} is stale: run \`npm run gen:api\``);
    process.exit(1);
  }
}
console.log("API types match the contracts");
