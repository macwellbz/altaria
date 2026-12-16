// Rules for the page's source that a machine can hold. Run: npm run lint (./test.sh does).
import { readdirSync, readFileSync } from "node:fs";
import { NAME } from "./src/brand.js";

const read = (path) => readFileSync(new URL(path, import.meta.url), "utf8");
const sources = readdirSync(new URL("src", import.meta.url), { recursive: true })
  .filter((f) => /\.jsx?$/.test(f)).map((f) => `src/${f}`);
// A file's code without its comments, line for line. A // after a colon is an address, not a comment.
const code = (text) => text.replace(/\/\*[\s\S]*?\*\//g, (c) => c.replace(/[^\n]/g, " ")).replace(/(^|[^:])\/\/.*$/gm, "$1");

const found = [];
const each = (path, test, why, strip = code) => strip(read(path)).split("\n").forEach((line, i) => test.test(line) && found.push(`${path}:${i + 1}: ${why}`));

// The product's name is written once, in src/brand.js, so the page can't say it two ways.
for (const path of [...sources, "index.html"]) {
  if (path !== "src/brand.js") each(path, new RegExp(`\\b${NAME}\\b`), `take the name from src/brand.js (NAME), or %NAME% in index.html`);
}
// The server and the Worker write errors the page shows, so they take the name from brand.js too (ai.py reads it).
// A Python file's code is the file without its opening docstring and its # comments.
const python = (text) => text.replace(/"""[\s\S]*?"""/, (c) => c.replace(/[^\n]/g, " ")).replace(/#.*$/gm, "");
const beside = (dir, ext) => readdirSync(new URL(dir, import.meta.url)).filter((f) => f.endsWith(ext)).map((f) => `${dir}/${f}`);
for (const path of [...beside("..", ".py"), ...beside("../worker", ".js")]) {
  each(path, new RegExp(`\\b${NAME}\\b`), "take the name from web/src/brand.js (NAME; ai.NAME in Python)", path.endsWith(".py") ? python : code);
}
const manifest = JSON.parse(read("public/site.webmanifest"));
if (manifest.name !== NAME || manifest.short_name !== NAME) found.push(`public/site.webmanifest: its names should be src/brand.js's, ${NAME}`);

// src/scroll.js is the page's one scroll source: Lenis and the fixed header's offset only hold if every move goes through it.
for (const path of sources) {
  if (path !== "src/scroll.js") each(path, /\bscroll(IntoView|To|By)\s*\(/, "scroll with scrollToElement, focusOn or showIn from src/scroll.js");
}

// The page is React, Vite, Lenis and the sky's two libraries: no router, state library, CSS framework or UI kit.
// Another dependency is the owner's call; once it's made, list it here.
const ALLOWED = ["react", "react-dom", "lenis", "three", "vanta", "vite", "@vitejs/plugin-react"];
const pkg = JSON.parse(read("package.json")), deps = { ...pkg.dependencies, ...pkg.devDependencies };
for (const name of Object.keys(deps)) {
  if (!ALLOWED.includes(name)) found.push(`package.json: ${name} is a new dependency, which is the owner's call (see lint.js)`);
}
// The sky's colours depend on these exact versions (src/vantaSky.js).
for (const name of ["three", "vanta"]) {
  if (!/^\d/.test(deps[name] || "")) found.push(`package.json: pin ${name} to an exact version (see src/vantaSky.js)`);
}

if (found.length) {
  console.error(found.join("\n"));
  process.exit(1);
}
