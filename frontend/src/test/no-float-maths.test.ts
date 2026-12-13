/** Money and quantities stay strings and BigInt (decimal.ts): no float maths anywhere in the app's source. Ids from
 *  forms and URLs go through toId (ids.ts), the one place that may make a number from text. */
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";

const SRC = join(process.cwd(), "src");                 // vitest runs in frontend/
const FLOAT_MATHS = /\bNumber\s*\(|\bparseFloat\s*\(|\bparseInt\s*\(|\.toFixed\s*\(|\bMath\.(round|floor|ceil|trunc)\s*\(|\bNumber\.parse/;
const ALLOWED = new Set(["ids.ts"]);

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    if (statSync(path).isDirectory()) return name === "test" ? [] : sources(path);
    return /\.tsx?$/.test(name) ? [path] : [];
  });
}

describe("no float maths in the app", () => {
  it("the pattern catches each way of making a float", () => {
    for (const bad of ['Number(l.qty)', 'parseFloat(x)', 'parseInt(id, 10)', 'v.toFixed(2)', 'Math.round(x)', 'Number.parseFloat(x)'])
      expect(FLOAT_MATHS.test(bad)).toBe(true);
    for (const ok of ['isPositive(v, 4)', 'compare(a, b)', 'toId(useParams().id)', 'NumberField']) expect(FLOAT_MATHS.test(ok)).toBe(false);
  });
  it("no source file outside ids.ts uses it", () => {
    const found = sources(SRC).filter((f) => !ALLOWED.has(relative(SRC, f).replaceAll("\\", "/")))
      .flatMap((f) => readFileSync(f, "utf-8").split("\n").map((line, i) => ({ f, i, line })))
      .filter(({ line }) => FLOAT_MATHS.test(line)).map(({ f, i }) => `${relative(SRC, f)}:${i + 1}`);
    expect(found).toEqual([]);
  });
});
