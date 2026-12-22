// Comportamento da interface com a API simulada. Executar: node --test "tests/ui/*.test.mjs"
import assert from "node:assert/strict";
import { test } from "node:test";

import { createSession, formatDate, formatMoney, statusLabel } from "../../app/static/session.js";

const PAGE = {
  data_inicial: "2026-12-01", data_final: "2026-12-07", pagina: 1, limite: 2, quantidade: 2,
  tem_mais: true, proxima_pagina: 2, pedidos: [{ id: 1001, numero: 1, situacao: { id: 9 } }],
};
const LAST_PAGE = { ...PAGE, pagina: 2, tem_mais: false, proxima_pagina: null, pedidos: [{ id: 1002, numero: 2 }] };
const TOTAL = { data_inicial: "2026-12-01", data_final: "2026-12-07", completo: true, valor: "10.50", precisa_reconectar: false };
const STATUSES = { id_modulo: 20, situacoes: [{ id: 9, nome: "Situação Fictícia" }] };
const settle = () => new Promise((resolve) => setImmediate(resolve));

// `routes` associa "MÉTODO caminho" (sem a query) a uma resposta, a uma lista delas ou a uma função.
function setup(routes = {}) {
  const table = {
    "GET /auth/bling/status": { status: "succeeded", error: null },
    "GET /pedidos/vendas/situacoes": STATUSES,
    "POST /chat": { tipo: "pedidos", resposta: "Resposta fictícia", consulta: PAGE, total: null },
    ...routes,
  };
  const calls = [];
  const fetch = async (path, { method = "GET", body } = {}) => {
    calls.push({ method, path, body });
    const key = `${method} ${path.split("?")[0]}`;
    let reply = table[key];
    if (Array.isArray(reply)) reply = reply.length > 1 ? reply.shift() : reply[0];
    if (typeof reply === "function") reply = await reply(path);
    if (reply === undefined) throw new Error(`rota inesperada: ${key}`);
    const { httpStatus = 200, ...data } = reply;
    return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
  };
  const session = createSession({ fetch, wait: async () => {} });
  const paths = (prefix) => calls.map((call) => call.path).filter((path) => path.startsWith(prefix));
  return { session, state: session.state, table, calls, paths };
}

async function connected(routes) {
  const context = setup(routes);
  await context.session.start();
  await settle();
  return context;
}

test("a próxima página reaproveita período e limite, sem nova pergunta ao modelo", async () => {
  const { session, state, calls, paths } = await connected({ "GET /pedidos/vendas": [LAST_PAGE, PAGE] });
  await session.ask("  Pedidos de 01/12/2026 a 07/12/2026  ");
  assert.deepEqual(JSON.parse(calls.find((call) => call.path === "/chat").body), { mensagem: "Pedidos de 01/12/2026 a 07/12/2026" });
  assert.equal(state.results.answer, "Resposta fictícia");

  await session.nextPage();
  assert.deepEqual(paths("/pedidos/vendas?"), ["/pedidos/vendas?data_inicial=2026-12-01&data_final=2026-12-07&pagina=2&limite=2"]);
  assert.deepEqual(state.results.page, LAST_PAGE);
  assert.equal(state.results.answer, null);

  await session.nextPage(); // não há próxima
  assert.equal(paths("/pedidos/vendas?").length, 1);
  await session.previousPage();
  assert.equal(state.results.page.pagina, 1);
  await session.previousPage(); // já está na primeira
  assert.equal(paths("/pedidos/vendas?").length, 2);
  assert.equal(paths("/chat").length, 1);
});

test("uma falha ao paginar mantém a página atual e permite tentar de novo", async () => {
  const { session, state } = await connected({ "GET /pedidos/vendas": [{ httpStatus: 502, detail: "Falha fictícia" }, LAST_PAGE] });
  await session.ask("pergunta");
  await session.nextPage();
  assert.deepEqual([state.results.page.pagina, state.results.error, state.results.loading], [1, "Falha fictícia", null]);
  await session.nextPage();
  assert.deepEqual([state.results.page.pagina, state.results.error], [2, null]);
});

test("cliques durante o carregamento não repetem a consulta", async () => {
  let release;
  const { session, state, paths } = await connected({
    "GET /pedidos/vendas": () => new Promise((resolve) => { release = () => resolve(LAST_PAGE); }),
  });
  await session.ask("pergunta");
  const first = session.nextPage();
  assert.equal(state.results.loading, "page");
  await session.nextPage();
  release();
  await first;
  assert.equal(paths("/pedidos/vendas?").length, 1);
});

test("a conexão em andamento é acompanhada até terminar", async () => {
  const { session, state, paths } = setup({
    "POST /auth/bling/connect": { status: "running" },
    "GET /auth/bling/status": [{ status: "idle" }, { status: "running" }, { status: "running" }, { status: "succeeded" }],
  });
  await session.start();
  assert.equal(state.connection.status, "idle");
  await session.connect();
  assert.equal(state.connection.status, "connected");
  assert.equal(paths("/auth/bling/status").length, 4);
});

test("falha e conexão já em andamento", async () => {
  const { session, state } = setup({
    "POST /auth/bling/connect": { httpStatus: 409, detail: "Já existe uma conexão em andamento." },
    "GET /auth/bling/status": { status: "failed", error: { stage: "authorization", message: "Motivo fictício" } },
  });
  await session.connect();
  assert.deepEqual(state.connection, { status: "failed", message: "Motivo fictício" });
});

test("autorização expirada pede para reconectar", async () => {
  const { session, state, table } = await connected();
  table["POST /chat"] = { httpStatus: 409, detail: "Reconecte por POST /auth/bling/connect." };
  await session.ask("pergunta");
  assert.equal(state.connection.status, "reconnect");
  assert.match(state.results.error, /Conecte de novo/);
});

test("nomes das situações: catálogo, ID ausente e catálogo indisponível", async () => {
  const { session, state, table, paths } = await connected({ "GET /pedidos/vendas/situacoes": { httpStatus: 502, detail: "x" } });
  assert.equal(statusLabel(state.catalog, { id: 9 }), "Nome indisponível (ID 9)");
  assert.equal(state.connection.status, "connected");

  table["GET /pedidos/vendas/situacoes"] = STATUSES; // tenta de novo na próxima consulta
  await session.ask("pergunta");
  await settle();
  assert.equal(statusLabel(state.catalog, { id: 9 }), "Situação Fictícia");
  assert.equal(statusLabel(state.catalog, { id: 8 }), "Nome indisponível (ID 8)");
  assert.equal(statusLabel(state.catalog, null), "Não informada");
  await session.ask("pergunta");
  assert.equal(paths("/pedidos/vendas/situacoes").length, 2); // o catálogo lido é reaproveitado
});

test("o detalhe usa o ID interno e ignora uma resposta atrasada", async () => {
  let releaseFirst;
  const { session, state } = await connected({
    "GET /pedidos/vendas/1001": () => new Promise((resolve) => { releaseFirst = () => resolve({ id: 1001 }); }),
    "GET /pedidos/vendas/1002": { id: 1002 },
    "GET /pedidos/vendas/1003": { httpStatus: 404, detail: "Registro não encontrado no Bling." },
  });
  const first = session.openDetail(1001);
  await session.openDetail(1002);
  releaseFirst();
  await first;
  assert.equal(state.detail.order.id, 1002);
  await session.openDetail(1003);
  assert.deepEqual([state.detail.order, state.detail.error], [null, "Registro não encontrado no Bling."]);
  session.closeDetail();
  assert.equal(state.detail.open, false);
});

test("o total usa o período exibido e mantém a página", async () => {
  const { session, state, paths } = await connected({ "GET /pedidos/vendas/total": [TOTAL, { ...TOTAL, completo: false, precisa_reconectar: true }] });
  await session.ask("pergunta");
  await session.calculateTotal();
  assert.deepEqual(paths("/pedidos/vendas/total"), ["/pedidos/vendas/total?data_inicial=2026-12-01&data_final=2026-12-07"]);
  assert.deepEqual([state.results.total, state.results.page], [TOTAL, PAGE]);
  await session.calculateTotal();
  assert.equal(state.results.total.completo, false);
  assert.equal(state.connection.status, "reconnect");
});

test("servidor fora do ar", async () => {
  const { session, state } = setup({ "GET /auth/bling/status": () => { throw new TypeError("rede"); } });
  await session.start();
  assert.equal(state.connection.status, "offline");
  assert.match(state.connection.message, /servidor está em execução/);
});

test("resposta que não é JSON vira uma mensagem genérica", async () => {
  const fetch = async () => ({ ok: false, status: 500, json: async () => { throw new SyntaxError("html"); } });
  const session = createSession({ fetch });
  await session.ask("pergunta");
  assert.equal(session.state.results.error, "A aplicação respondeu com um erro (HTTP 500).");
});

test("consulta feita durante a autorização orienta a concluí-la", async () => {
  const { session, state, table } = await connected();
  table["POST /chat"] = { httpStatus: 409, detail: "x" };
  table["GET /auth/bling/status"] = [{ status: "running" }, { status: "running" }, { status: "succeeded" }];
  await session.ask("pergunta");
  assert.match(state.results.error, /em andamento/);
  await settle();
  assert.equal(state.connection.status, "connected");
});

test("falha ao iniciar a conexão distingue recusa de servidor fora do ar", async () => {
  const { session, state, table } = setup({ "POST /auth/bling/connect": { httpStatus: 403, detail: "Origem não permitida." } });
  await session.connect();
  assert.deepEqual(state.connection, { status: "failed", message: "Origem não permitida." });
  table["POST /auth/bling/connect"] = () => { throw new TypeError("rede"); };
  await session.connect();
  assert.equal(state.connection.status, "offline");
});

test("formatação de datas e valores", () => {
  assert.equal(formatDate("2026-12-07"), "07/12/2026");
  assert.equal(formatDate("0000-00-00"), "Não informada");
  assert.equal(formatMoney("1234.50").replace(/\s/g, " "), "R$ 1.234,50");
  assert.equal(formatMoney(undefined), "Não informado");
});
