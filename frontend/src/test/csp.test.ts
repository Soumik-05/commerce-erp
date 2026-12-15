/** The API sends a strict Content-Security-Policy (R14, app/main.py): the browser runs and styles the page only with
 *  this origin's own files and loads images and fonts only from it. jsdom does not enforce the policy, so what it would
 *  refuse is kept out here (scripts/ci_docker.sh checks the page as served; tests/core/test_app.py the policy). */
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";

const read = (f: string) => readFileSync(join(process.cwd(), f), "utf-8");

it("index.html loads its one script as a file, with no inline script, style or event handler", () => {
  const html = read("index.html");
  const scripts = [...html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/g)];
  expect(scripts.map(([, attrs, body]) => [/\ssrc="/.test(attrs), body.trim()])).toEqual([[true, ""]]);
  expect(html).not.toMatch(/<style\b|\sstyle=|\son[a-z]+=/i);
});

it("the code has no eval, no HTML injection and no address on another origin", () => {
  const files = (readdirSync(join(process.cwd(), "src"), { recursive: true }) as string[])
    .filter((f) => /\.tsx?$/.test(f) && !/^test[\\/]/.test(f));
  expect(files.length).toBeGreaterThan(20);
  const banned = /\beval\(|new Function\(|dangerouslySetInnerHTML|\.(inner|outer)HTML\b|insertAdjacentHTML|document\.write|<style\b|https?:\/\//g;
  expect(files.flatMap((f) => [...read(join("src", f)).matchAll(banned)].map((m) => `${f}: ${m[0]}`))).toEqual([]);
});

it("the build keeps every asset a file: the policy refuses data: URLs for images and fonts", () => {
  expect(read("vite.config.ts")).toMatch(/assetsInlineLimit: 0\b/);
});
