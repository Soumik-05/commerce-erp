/** npm run dev serves the UI on its own port and forwards API calls to the backend (vite.config.ts). Every path the
 *  API client calls must be forwarded, or that screen fails only in development. */
import { readFileSync } from "node:fs";
import { join } from "node:path";

const read = (f: string) => readFileSync(join(process.cwd(), f), "utf-8");

it("every path the API client calls is forwarded by the dev server", () => {
  const config = read("vite.config.ts");
  const proxied = new Set([...config.slice(config.indexOf("const paths")).split(";")[0].matchAll(/"(\/[a-z-]+)"/g)].map((m) => m[1]));
  const called = new Set([...read("src/api.ts").matchAll(/["`](\/[a-z-]+)[/?"`$]/g)].map((m) => m[1]));
  expect(called.size).toBeGreaterThan(5);
  expect([...called].filter((p) => !proxied.has(p))).toEqual([]);
});
