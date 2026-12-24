// O link de confirmação aberto na página real: o código sai do endereço e só é usado com um clique.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, test } from "node:test";

import { JSDOM } from "jsdom";

const CODE = "codigo-ficticio-do-link";
const PROVING = { etapa: "email", nome: null, email: "ana@demo.example", empresa: null, empresas: [], impedimento: null, envio: "sent" };
const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: `http://bling-ai.localhost:8000/confirmar-email#${CODE}`, pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());

const calls = [];
let addressAtFirstCall = null;
let view = PROVING;
window.fetch = async (path, { method = "GET", body } = {}) => {
  addressAtFirstCall ??= window.location.href;
  calls.push({ route: `${method} ${path}`, body: body && JSON.parse(body) });
  return { ok: true, status: 200, json: async () => view };
};
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
await import("../../app/static/app.js");
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
await settle();

test("o código sai do endereço antes de qualquer pedido, e abrir não confirma", () => {
  assert.equal(addressAtFirstCall, "http://bling-ai.localhost:8000/");
  assert.deepEqual(calls.map(({ route }) => route), ["GET /sessao"]);
  assert.doesNotMatch(document.documentElement.outerHTML, new RegExp(CODE));
  assert.equal(document.getElementById("email-proof-use").hidden, false);
  assert.match(document.getElementById("email-proof-text").textContent, /Falta só confirmar/);
  assert.equal(document.getElementById("notice").textContent, ""); // já entrou: não há por que pedir que entre
});

test("o clique usa o link uma vez", async () => {
  view = { ...PROVING, etapa: "empresa", nome: "Ana" };
  document.getElementById("email-proof-use").click();
  document.getElementById("email-proof-use").click();
  await settle();
  const used = calls.filter(({ route }) => route === "POST /sessao/email/confirmacao");
  assert.deepEqual(used, [{ route: "POST /sessao/email/confirmacao", body: { codigo: CODE } }]);
  assert.equal(document.getElementById("company").hidden, false);
  assert.equal(document.getElementById("notice").textContent, "E-mail confirmado.");
});
