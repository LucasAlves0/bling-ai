// A avaliação das vendas na página real, com o servidor simulado.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, test } from "node:test";

import { JSDOM } from "jsdom";

import { OUTCOMES } from "../../app/static/offer-checks-view.js";

let company = 0;
const view = (pode, perfil = "owner") => {
  company += 1; // outra empresa a cada vez: a tela recomeça
  const empresa = { id: `c${company}`, nome: "Loja fictícia", perfil };
  return { etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa, empresas: [empresa], pode, impedimento: null, unidades: [], recorte: { empresa_toda: true, unidades: [] } };
};
const mode = (modo, more = {}) => ({ modo, desde: modo === "off" ? null : "2026-12-24T12:00:00Z", avisos_liberados: false, ...more });
const NOTHING = { medidas: 0, media: null, p50: null, p95: null, p99: null, maximo: null };
const report = (more = {}) => ({
  dias: 7, avaliadas: 0, incompleta: false, esperando: 0, resultados: {}, motivos_das_regras: {}, consultas_de_estoque: 0,
  tempos: { aviso_ate_leitura: NOTHING, leitura_ate_decisao: NOTHING, aviso_ate_decisao: NOTHING, idade_do_estoque: NOTHING }, ...more,
});
const MODE = "/sugestoes/modo";
const REPORT = "/sugestoes/avaliacao?dias=";

const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/", pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() { this.open = false; };
let agree = true;
const said = [];
window.confirm = (text) => { said.push(text); return agree; };
const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  const route = `${method} ${path}`;
  calls.push(body ? `${route} ${body}` : route);
  const reply = await routes.get(route);
  if (reply === undefined) throw new TypeError(`sem resposta: ${route}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
};
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
const OWNER = ["regras", "curadoria", "auditoria"];
routes.set("GET /sessao", view(["curadoria"]));
routes.set("GET /sugestoes/regras", { regras: [], produtos_disponiveis: true, motivo: null, unidades: [] });
routes.set(`GET ${MODE}`, mode("off"));
routes.set(`GET ${REPORT}7`, report());
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const buttons = () => [...$("offer-mode").querySelectorAll("button")].map(({ textContent }) => textContent);
async function press(text) {
  [...$("offer-mode").querySelectorAll("button")].find(({ textContent }) => textContent === text).click();
  await settle();
}
async function open(pode, current, numbers = report()) {
  routes.set(`GET ${MODE}`, current);
  routes.set(`GET ${REPORT}7`, numbers);
  routes.set("GET /sessao", view(pode));
  calls.length = said.length = 0;
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
await settle();

test("só o proprietário liga, e sem o servidor liberar não há como avisar", async () => {
  await open(OWNER, mode("off"));
  assert.match($("offer-mode").textContent, /Desligada.*Nenhuma venda é avaliada/);
  assert.deepEqual(buttons(), ["Avaliar em silêncio"]);
  routes.set(`POST ${MODE}`, { resultado: "feito" });
  routes.set(`GET ${MODE}`, mode("shadow"));
  await press("Avaliar em silêncio");
  assert.equal(calls.filter((call) => call === `POST ${MODE} {"modo":"shadow"}`).length, 1);
  assert.match($("offer-mode").textContent, /Em silêncio desde .*Ninguém é avisado/);
  assert.deepEqual([buttons(), said], [["Desligar"], []]);
  agree = false;
  await press("Desligar");
  assert.deepEqual([said.length, calls.filter((call) => call.startsWith(`POST ${MODE}`)).length], [1, 1]);
  agree = true;
  await open(["auditoria"], mode("shadow", { avisos_liberados: true }));
  assert.deepEqual([buttons(), $("offers-rules").hidden, $("offer-checks-numbers").hidden], [[], true, false]);
  assert.deepEqual([$("areas").hidden, $("area-offers").hidden, $("area-chat").hidden], [false, false, true]);
});

test("avisar pede confirmação, e um servidor com os avisos desligados é dito na tela", async () => {
  await open(OWNER, mode("shadow", { avisos_liberados: true }));
  assert.deepEqual(buttons(), ["Passar a avisar", "Desligar"]);
  routes.set(`POST ${MODE}`, { httpStatus: 422, detail: "Os avisos estão desligados neste servidor." });
  await press("Passar a avisar");
  assert.deepEqual([said.length, $("offer-checks-error").textContent], [1, "Os avisos estão desligados neste servidor."]);
  await open(OWNER, mode("live"));
  assert.match($("offer-mode").textContent, /Avisando.*por enquanto, ninguém recebe nada/);
});

test("os números dizem quantas, por quê e em quanto tempo", async () => {
  const measured = { medidas: 25, media: 2, p50: 1.24, p95: 3.5, p99: null, maximo: 4 };
  const { tempos } = report();
  await open(OWNER, mode("shadow"), report({
    avaliadas: 1025, incompleta: true, esperando: 2, consultas_de_estoque: 9, resultados: { atrasada: 3, em_silencio: 20, algo_novo: 1 },
    motivos_das_regras: { produto_y_ja_incluido: 4 }, tempos: { ...tempos, aviso_ate_decisao: measured },
  }));
  const text = $("offer-checks-report").textContent;
  assert.match(text, /1\.025 avaliações, 2 ainda em andamento, e 9 consultas de estoque.*Nenhuma usa a IA.*Só as mais novas/);
  const items = [...$("offer-checks-report").querySelectorAll("li")].map((item) => item.textContent);
  assert.deepEqual(items, ["20 sugeriria, mas estava em silêncio", "3 o aviso do Bling chegou tarde demais", "1 algo_novo", "4 o produto sugerido já está na venda"]);
  const rows = [...$("offer-checks-report").querySelectorAll("tbody tr")].map((row) => [...row.children].map(({ textContent }) => textContent));
  assert.deepEqual(rows, [["Da mudança na venda até a decisão", "25", "1,2 s", "3,5 s", "poucas medidas", "4 s"]]);
  routes.set(`GET ${REPORT}30`, report());
  $("offer-days").value = "30";
  $("offer-days").dispatchEvent(new window.Event("change"));
  await settle();
  assert.match($("offer-checks-report").textContent, /Nenhuma venda foi avaliada/);
  $("offer-checks-refresh").click();
  await settle();
  assert.equal(calls.filter((call) => call === `GET ${REPORT}30`).length, 2);
});

test("quem só cuida das regras não pede os números, e quem sai não deixa nada na tela", async () => {
  await open(["curadoria"], mode("shadow"));
  assert.deepEqual([calls.some((call) => call.includes("avaliacao")), $("offer-checks-numbers").hidden, $("offers-rules").hidden], [false, true, false]);
  let answer;
  await open(OWNER, new Promise((resolve) => { answer = resolve; }));
  await open(["pessoas"], mode("off"));
  answer(mode("live"));
  await settle();
  assert.deepEqual([$("offers").hidden, $("offer-mode").textContent, $("offer-checks-report").textContent], [true, "", ""]);
});

test("cada fim que o servidor escreve tem uma frase", async () => {
  const read = (path) => readFile(new URL(`../../${path}`, import.meta.url), "utf8");
  const names = (text, from, to) => [...text.slice(text.indexOf(from), text.indexOf(to)).matchAll(/= "(\w+)"/g)].map(([, name]) => name);
  const migrations = await Promise.all(["0033_avaliacao_das_vendas", "0035_caixa_de_sugestoes"].map((name) => read(`app/database/migrations/versions/${name}.py`)));
  const migration = migrations.join("\n");
  const written = [...migration.matchAll(/(?:THEN|ELSE|outcome =|said :=)\s+'(\w+)'/g)].map(([, name]) => name);
  // Os estados de um aviso ao navegador não são fins de uma avaliação.
  const pushes = ["expired", "withdrawn", "unsubscribed", "failed", "skipped", "received", "accepted", "created"];
  const known = [
    ...names(await read("app/offers/engine.py"), "class Reason", "class Rule"),
    ...names(await read("app/offers/evaluation.py"), "class Outcome", "class StockAnswer"),
    ...names(await read("app/integrations/destination.py"), "class Refusal", "class Destination"),
    ...written,
  ];
  assert.ok(written.length >= 9);
  assert.deepEqual(known.filter((name) => !(name in OUTCOMES) && !pushes.includes(name)), []);
});
