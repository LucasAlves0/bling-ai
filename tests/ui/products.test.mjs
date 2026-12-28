// Produtos e estoque na página real, com o servidor simulado.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

const A = { id: "a", nome: "Loja A", perfil: "seller" };
const view = (more = {}) => ({
  etapa: "pronta", nome: "Fábio", email: "fabio@demo.example", empresa: A, empresas: [A], pode: ["chat", "estoque"],
  impedimento: "Os pedidos ainda não estão separados por unidade.", unidades: ["Norte"], recorte: { empresa_toda: false, unidades: [] }, ...more,
});
const READY = { disponivel: true, motivo: null, simulada: true, unidades: [{ id: "n", nome: "Norte" }] };
const deposit = (codigo, more) => ({ codigo, nome: `Depósito ${codigo}`, estado: "disponivel", disponivel: "3", fisico: null, reservado: null, ...more });
const stock = (estado, disponivel, depositos = []) => ({
  estado, disponivel, unidades: depositos.length ? [{ unidade: { id: "n", nome: "Norte" }, estado, disponivel, depositos }] : [],
});
const item = (id, codigo, estoque, more = {}) => ({ id, codigo, descricao: `Peça fictícia ${id}`, ativo: true, preco: null, estoque, ...more });
const page = (produtos, more = {}) => ({
  pagina: 1, tem_mais: false, proxima_pagina: null, produtos, avisos: [], escopo: "Norte", fonte: "Catálogo simulado", simulada: true,
  estoque_em: "2026-12-24T12:00:00Z", defasado: false, ...more,
});

const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/", pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() { this.open = false; };
const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET" } = {}) => {
  const route = `${method} ${path.split("?")[0]}`;
  calls.push({ route, path });
  const reply = await routes.get(route);
  if (reply === undefined) throw new TypeError(`sem resposta: ${route}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
};
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
routes.set("GET /sessao", view());
routes.set("GET /produtos/situacao", READY);
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const asked = () => calls.filter(({ route }) => route === "GET /produtos").map(({ path }) => path);
async function see(next) {
  routes.set("GET /sessao", next);
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
async function search(busca, por = "descricao", unidade = "") {
  const { elements } = $("products-form");
  [elements.busca.value, elements.por.value, elements.unidade.value] = [busca, por, unidade];
  $("products-form").dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
}
await settle();

test.describe("produtos", () => {
  beforeEach(async () => {
    routes.set("GET /produtos/situacao", READY);
    await see(view({ unidades: ["Sul"] })); // outras unidades: a tela recomeça
    await see(view());
    calls.length = 0;
  });

  test("quem não consulta pedidos, mas vê estoque, começa por produtos e sabe por quê", () => {
    assert.deepEqual([$("products").hidden, $("blocked").hidden, $("area-chat").hidden, $("area-sales").hidden], [false, true, true, true]);
    assert.match($("products-note").textContent, /separados por unidade/);
    assert.deepEqual([...$("products-unit").options].map(({ textContent }) => textContent), ["Todas ao meu alcance", "Norte"]);
  });

  test("zero, negativo, desconhecido, parcial e indisponível são ditos por extenso", async () => {
    routes.set("GET /produtos", page([
      item("1", "0012", stock("disponivel", "2.5", [deposit("10", { disponivel: "2.5", fisico: "4", reservado: "1.5" })]), { preco: { valor: "19.9", moeda: "BRL", origem: "Preço de venda" } }),
      item("2", null, stock("zero", "0", [deposit("10", { estado: "zero", disponivel: "0" })])),
      item("3", "12", stock("negativo", "-2")),
      item("4", "13", stock("parcial", null, [deposit("10"), deposit("20", { estado: "desconhecido", disponivel: null })])),
      item("5", "14", stock("sem_deposito", null)),
      item("6", "15", stock("indisponivel", null), { ativo: false }),
    ]));
    await search("peça");
    const lines = [...$("products-list").querySelectorAll(".rows > li")].map(({ textContent }) => textContent);
    const expected = [
      /Código 0012 · ID 1R\$\s19,90 · Preço de venda2,5 disponíveis.*Depósito 10 \(10\): 2,5 disponíveis · físico: 4 · reservado: 1,5/,
      /Código não informado · ID 2Preço não informadoSem estoque disponível \(0\)/,
      /Saldo negativo: -2/, /Falta o saldo de algum depósito.*Saldo não informado pelo Bling/, /Nenhum depósito ligado/,
      /Inativo no Bling.*Estoque indisponível agora/,
    ];
    for (const [index, pattern] of expected.entries()) assert.match(lines[index], pattern);
    assert.equal(document.activeElement.id, "products-results-title");
    assert.match($("products-list").textContent, /Dados simulados/);
  });

  test("a procura vai com o código como foi escrito, e a página seguinte repete a mesma", async () => {
    routes.set("GET /produtos", page([item("1", "0012", stock("zero", "0"))], { tem_mais: true, proxima_pagina: 2, defasado: true, avisos: ["Parecidos ficaram de fora."] }));
    await search(" 0012 ", "codigo", "n");
    assert.match($("products-list").textContent, /Estes saldos são antigos.*Parecidos ficaram de fora/);
    $("products-form").elements.busca.value = "outra coisa";
    [...$("products-list").querySelectorAll("button")].find(({ textContent }) => textContent === "Próxima página").click();
    await settle();
    assert.deepEqual(asked(), ["/produtos?busca=0012&por=codigo&unidade=n&pagina=1", "/produtos?busca=0012&por=codigo&unidade=n&pagina=2"]);
  });

  test("sem fonte comprovada, a tela explica e não oferece a procura", async () => {
    routes.set("GET /produtos/situacao", { disponivel: false, motivo: "Ainda não comprovado.", simulada: false, unidades: [] });
    await see(view({ unidades: ["Leste"] }));
    assert.deepEqual([$("products-form").hidden, $("products-unavailable").textContent], [true, "Ainda não comprovado."]);
  });

  test("uma falha aparece, e a resposta de antes de trocar de unidade não", async () => {
    routes.set("GET /produtos", { httpStatus: 503, detail: "Os depósitos mudaram." });
    await search("peça");
    assert.equal($("products-error").textContent, "Os depósitos mudaram.");
    let answer;
    routes.set("GET /produtos", new Promise((resolve) => { answer = resolve; }));
    await search("peça");
    await see(view({ unidades: ["Sul"] }));
    answer(page([item("1", "0012", stock("zero", "0"))]));
    await settle();
    assert.deepEqual([$("products-list").children.length, $("products-error").textContent], [0, ""]);
  });
});
