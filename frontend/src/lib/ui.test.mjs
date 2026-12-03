import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { formatCurrency, navItems, statusTone } from "./ui.js";

test("command center navigation exposes the core operating areas", () => {
  assert.deepEqual(navItems.slice(0, 5), ["Início", "Radar", "Fábrica", "Produtos", "Vendas"]);
});

test("command center hides the old English Sales orbit label", () => {
  const styles = readFileSync(new URL("../workspace.css", import.meta.url), "utf8");
  assert.match(styles, /\.orbit-label\.l3\{[^}]*display:none/);
});

test("currency formatter renders Brazilian money", () => {
  assert.equal(formatCurrency(129.9).replace(/\u00a0/g, " "), "R$ 129,90");
});

test("status tone maps known states to stable UI semantics", () => {
  assert.equal(statusTone("completed"), "success");
  assert.equal(statusTone("running"), "active");
  assert.equal(statusTone("failed"), "danger");
  assert.equal(statusTone("unknown"), "neutral");
});


test("command center opens without any password or API key gate", () => {
  const api = readFileSync(new URL("../api.js", import.meta.url), "utf8");
  const app = readFileSync(new URL("../main.jsx", import.meta.url), "utf8");
  assert.doesNotMatch(app, /AuthGate|Senha privada|Senha do Hermes|auth\/login/);
  assert.doesNotMatch(api, /X-Hermes-API-Key|HERMES_API_KEY|sessionActive/);
  assert.match(app, /useState\(true\)/);
});
