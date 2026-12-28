import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const main = readFileSync(new URL("./src/main.jsx", import.meta.url), "utf8");
const proxy = readFileSync(new URL("../api/hermes.js", import.meta.url), "utf8");
const vercel = JSON.parse(readFileSync(new URL("../vercel.json", import.meta.url), "utf8"));

assert.match(main, /import\s*\{\s*call\s*,\s*diagnose\s*\}\s*from\s*["']\.\/api\.js["']/, 
  "main.jsx must use the resilient API client from src/api.js");
assert.doesNotMatch(main, /const\s+call\s*=\s*async\s*\(/,
  "main.jsx must not define its own fetch client");

assert.doesNotMatch(main, /chave privada|private key/i,
  "The browser interface must never ask for or mention a private key");
assert.match(main, /call\("\/api\/youtube\/connection\/status"\)/,
  "The YouTube guide must read the actual server-side connection status");
assert.match(proxy, /ALLOWED_API_PATHS\.has\(target\.pathname\)/,
  "The server-side proxy must explicitly allow the read-only YouTube connection status route");
assert.equal(vercel.rewrites.some(rule => rule.source === "/api/:path*"), false,
  "Vercel must not rewrite the /api/hermes serverless proxy to the backend");
assert.ok(vercel.rewrites.some(rule => rule.source === "/ready" && rule.destination.includes("hermes-pro-youtube-api.onrender.com")),
  "Vercel readiness must target the dedicated production API");

console.log("API routing and credential-surface regression tests passed");
