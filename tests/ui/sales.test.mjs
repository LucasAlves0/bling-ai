// Comportamento da interface com a API simulada. Executar: node --test "tests/ui/*.test.mjs"
import assert from "node:assert/strict";
import { test } from "node:test";

import { createRequest } from "../../app/static/http.js";
import { createSales, formatDate, formatMoney, statusLabel } from "../../app/static/sales.js";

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
  const sales = createSales({ request: createRequest({ fetch }), wait: async () => {} });
  const paths = (prefix) => calls.map((call) => call.path).filter((path) => path.startsWith(prefix));
  return { sales, state: sales.state, table, calls, paths };
}

async function connected(routes) {
  const context = setup(routes);
  await context.sales.start();
  await settle();
  return context;
}

test("a próxima página reaproveita período e limite, sem nova pergunta ao modelo", async () => {
  const { sales, state, calls, paths } = await connected({ "GET /pedidos/vendas": [LAST_PAGE, PAGE] });
  await sales.ask("  Pedidos de 01/12/2026 a 07/12/2026  ");
  assert.deepEqual(JSON.parse(calls.find((call) => call.path === "/chat").body), { mensagem: "Pedidos de 01/12/2026 a 07/12/2026" });
  assert.equal(state.results.answer, "Resposta fictícia");

  await sales.nextPage();
  assert.deepEqual(paths("/pedidos/vendas?"), ["/pedidos/vendas?data_inicial=2026-12-01&data_final=2026-12-07&pagina=2&limite=2"]);
  assert.deepEqual(state.results.page, LAST_PAGE);
  assert.equal(state.results.answer, null);

  await sales.nextPage(); // não há próxima
  assert.equal(paths("/pedidos/vendas?").length, 1);
  await sales.previousPage();
  assert.equal(state.results.page.pagina, 1);
  await sales.previousPage(); // já está na primeira
  assert.equal(paths("/pedidos/vendas?").length, 2);
  assert.equal(paths("/chat").length, 1);
});

test("uma falha ao paginar mantém a página atual e permite tentar de novo", async () => {
  const { sales, state } = await connected({ "GET /pedidos/vendas": [{ httpStatus: 502, detail: "Falha fictícia" }, LAST_PAGE] });
  await sales.ask("pergunta");
  await sales.nextPage();
  assert.deepEqual([state.results.page.pagina, state.results.error, state.results.loading], [1, "Falha fictícia", null]);
  await sales.nextPage();
  assert.deepEqual([state.results.page.pagina, state.results.error], [2, null]);
});

test("cliques durante o carregamento não repetem a consulta", async () => {
  let release;
  const { sales, state, paths } = await connected({
    "GET /pedidos/vendas": () => new Promise((resolve) => { release = () => resolve(LAST_PAGE); }),
  });
  await sales.ask("pergunta");
  const first = sales.nextPage();
  assert.equal(state.results.loading, "page");
  await sales.nextPage();
  release();
  await first;
  assert.equal(paths("/pedidos/vendas?").length, 1);
});

test("a conexão em andamento é acompanhada até terminar", async () => {
  const { sales, state, paths } = setup({
    "POST /auth/bling/connect": { status: "running" },
    "GET /auth/bling/status": [{ status: "idle" }, { status: "running" }, { status: "running" }, { status: "succeeded" }],
  });
  await sales.start();
  assert.equal(state.connection.status, "idle");
  await sales.connect();
  assert.equal(state.connection.status, "connected");
  assert.equal(paths("/auth/bling/status").length, 4);
});

test("falha e conexão já em andamento", async () => {
  const { sales, state } = setup({
    "POST /auth/bling/connect": { httpStatus: 409, detail: "Já existe uma conexão em andamento." },
    "GET /auth/bling/status": { status: "failed", error: { stage: "authorization", message: "Motivo fictício" } },
  });
  await sales.connect();
  assert.deepEqual(state.connection, { status: "failed", message: "Motivo fictício", link: null });
});

test("o endereço do Bling aparece só enquanto falta autorizar", async () => {
  const seen = [];
  const url = "https://www.bling.com.br/autorizar?state=ficticio";
  const { sales, state } = setup({
    "POST /auth/bling/connect": { status: "running" },
    "GET /auth/bling/status": [
      { status: "running", authorization_url: null },
      () => ({ status: "running", authorization_url: url }),
      () => { seen.push(state.connection.link); return { status: "running", authorization_url: null }; },
      () => { seen.push(state.connection.link); return { status: "succeeded" }; },
    ],
  });
  await sales.connect();
  assert.deepEqual(seen, [url, null]);
  assert.deepEqual(state.connection, { status: "connected", message: null, link: null });
});

test("cancelar mostra a situação que o servidor informar", async () => {
  for (const [answer, after, expected] of [
    [{}, "idle", "idle"],
    [{ httpStatus: 409, detail: "Não há uma conexão em andamento." }, "succeeded", "connected"],
  ]) {
    const { sales, state, table, paths } = setup({ "POST /auth/bling/connect": { status: "running" }, "POST /auth/bling/cancel": answer });
    let release;
    table["GET /auth/bling/status"] = () => new Promise((resolve) => { release = () => resolve({ status: "running" }); });
    const connecting = sales.connect();
    await settle();
    table["GET /auth/bling/status"] = { status: after };
    await sales.cancelConnection();
    assert.equal(state.connection.status, expected);
    release(); // a resposta da pergunta anterior chega depois e não desfaz nada
    await connecting;
    assert.equal(state.connection.status, expected);
    assert.equal(paths("/auth/bling/cancel").length, 1);
    await sales.cancelConnection(); // já não há o que cancelar
    assert.equal(paths("/auth/bling/cancel").length, 1);
  }
});

test("se não der para cancelar, a conexão continua em andamento, com o motivo", async () => {
  const { sales, state, table } = setup({ "POST /auth/bling/connect": { status: "running" }, "POST /auth/bling/cancel": { httpStatus: 503, detail: "Fora do ar" } });
  table["GET /auth/bling/status"] = () => new Promise(() => {});
  void sales.connect();
  await settle();
  await sales.cancelConnection();
  assert.deepEqual(state.connection, { status: "running", message: "Fora do ar", link: null });
});

test("autorização expirada pede para reconectar", async () => {
  const { sales, state, table } = await connected();
  table["POST /chat"] = { httpStatus: 409, detail: "Reconecte por POST /auth/bling/connect." };
  await sales.ask("pergunta");
  assert.equal(state.connection.status, "reconnect");
  assert.match(state.results.error, /Conecte de novo/);
});

// Ciclo de vida da conexão: nada de uma conexão anterior pode continuar ou voltar para a tela.

const NO_RESULTS = { loading: null, answer: null, page: null, total: null, comparison: null, error: null, again: null };
const NO_DETAIL = { open: false, loading: false, id: null, order: null, error: null, temporary: false };
const EXPIRED = { httpStatus: 409, detail: "x" };

// Rota que só responde quando o teste chamar `release`.
function held() {
  const waiting = [];
  return { route: () => new Promise((resolve) => waiting.push(resolve)), release: (reply) => waiting.shift()(reply) };
}

// Conta A com página e total na tela, e autorização expirada ao avançar de página.
async function expired(routes = {}) {
  const context = await connected({
    "GET /pedidos/vendas/total": TOTAL, "GET /pedidos/vendas": EXPIRED,
    "POST /auth/bling/connect": { status: "running" }, ...routes,
  });
  await context.sales.ask("pergunta");
  await context.sales.calculateTotal();
  await context.sales.nextPage();
  assert.equal(context.state.connection.status, "reconnect");
  // Até reconectar, a página que já estava na tela continua disponível.
  assert.deepEqual([context.state.results.page, context.state.results.total], [PAGE, TOTAL]);
  return context;
}

test("reconectar limpa pedidos, totais, respostas e a mensagem de reconexão", async () => {
  const { sales, state, table } = await expired();
  const polling = held();
  table["GET /auth/bling/status"] = polling.route;
  const reconnecting = sales.connect();
  assert.deepEqual([state.connection.status, state.results, state.catalog.names.size], ["running", NO_RESULTS, 0]);
  await settle();
  polling.release({ status: "succeeded" });
  await reconnecting;
  await settle();
  assert.equal(state.connection.status, "connected");
  assert.deepEqual([state.results, state.detail, state.catalog.status], [NO_RESULTS, NO_DETAIL, "ready"]);
});

test("uma reconexão que falha também não traz de volta os dados anteriores", async () => {
  const { sales, state, table } = await expired();
  table["GET /auth/bling/status"] = { status: "failed", error: { message: "Motivo fictício" } };
  await sales.connect();
  assert.deepEqual(state.connection, { status: "failed", message: "Motivo fictício", link: null });
  assert.deepEqual(state.results, NO_RESULTS);
});

test("depois de trocar de conta só aparecem dados da nova conta", async () => {
  const { sales, state, table } = await expired();
  table["GET /pedidos/vendas/situacoes"] = { id_modulo: 30, situacoes: [{ id: 9, nome: "Situação da conta B" }] };
  const pageB = { ...PAGE, pedidos: [{ id: 5005, numero: 50, situacao: { id: 9 } }] };
  table["POST /chat"] = { resposta: "Resposta da conta B", consulta: pageB, total: null };
  await sales.connect();
  await settle();
  assert.equal(statusLabel(state.catalog, { id: 9 }), "Situação da conta B");
  await sales.nextPage(); // sem página exibida, não há consulta com o período da conta anterior
  await sales.calculateTotal();
  assert.deepEqual(state.results, NO_RESULTS);
  await sales.ask("pergunta");
  assert.deepEqual(state.results, { ...NO_RESULTS, answer: "Resposta da conta B", page: pageB });
});

test("reconectar fecha o detalhe aberto e ignora a resposta atrasada dele", async () => {
  const detail = held();
  const { sales, state } = await expired({ "GET /pedidos/vendas/1001": { id: 1001 }, "GET /pedidos/vendas/1002": detail.route });
  await sales.openDetail(1001);
  assert.equal(state.detail.order.id, 1001);
  const late = sales.openDetail(1002);
  await sales.connect();
  assert.deepEqual(state.detail, NO_DETAIL);
  detail.release({ id: 1002 });
  await late;
  assert.deepEqual(state.detail, NO_DETAIL);
});

test("uma consulta pendente na reconexão não bloqueia a nova conexão nem restaura dados", async () => {
  const [page, total] = [held(), held()];
  for (const [action, pending, reply] of [["nextPage", page, LAST_PAGE], ["calculateTotal", total, TOTAL]]) {
    const { sales, state, table } = await connected({
      "GET /pedidos/vendas": page.route, "GET /pedidos/vendas/total": total.route,
      "POST /auth/bling/connect": { status: "running" },
    });
    await sales.ask("pergunta");
    const late = sales[action]();
    await sales.connect();
    assert.deepEqual(state.results, NO_RESULTS);

    table["POST /chat"] = { resposta: "Nova", consulta: null, total: null };
    await sales.ask("pergunta"); // a consulta antiga ainda não respondeu
    pending.release(reply);
    await late;
    assert.deepEqual(state.results, { ...NO_RESULTS, answer: "Nova" });
  }
});

test("um erro atrasado da conexão anterior não derruba a nova", async () => {
  const [page, detail] = [held(), held()];
  const { sales, state } = await connected({
    "GET /pedidos/vendas": page.route, "GET /pedidos/vendas/1001": detail.route,
    "POST /auth/bling/connect": { status: "running" },
  });
  await sales.ask("pergunta");
  const late = [sales.nextPage(), sales.openDetail(1001)];
  await sales.connect();
  page.release(EXPIRED);
  detail.release(EXPIRED);
  await Promise.all(late);
  assert.deepEqual([state.connection.status, state.results, state.detail], ["connected", NO_RESULTS, NO_DETAIL]);
});

test("reconectar enquanto a recusa ainda é investigada não marca a nova conexão como perdida", async () => {
  const { sales, state, table } = await connected({ "POST /auth/bling/connect": { status: "running" } });
  const checking = held();
  table["POST /chat"] = EXPIRED;
  table["GET /auth/bling/status"] = [checking.route, { status: "succeeded" }];
  const late = sales.ask("pergunta");
  await settle();
  await sales.connect();
  checking.release({ status: "idle" });
  await late;
  assert.deepEqual([state.connection.status, state.results], ["connected", NO_RESULTS]);
});

test("um catálogo atrasado não substitui o da nova conexão", async () => {
  const catalog = held();
  const { sales, state, table } = await connected({
    "GET /pedidos/vendas/situacoes": catalog.route, "POST /auth/bling/connect": { status: "running" },
  });
  table["GET /pedidos/vendas/situacoes"] = { situacoes: [{ id: 9, nome: "Conta B" }] };
  await sales.connect();
  await settle();
  catalog.release({ situacoes: [{ id: 9, nome: "Conta A" }] });
  await settle();
  assert.equal(statusLabel(state.catalog, { id: 9 }), "Conta B");
});

test("uma conexão iniciada em outra aba também descarta os dados anteriores", async () => {
  const { sales, state, table } = await expired();
  const polling = held();
  table["GET /auth/bling/status"] = [{ status: "running" }, polling.route];
  await sales.nextPage();
  assert.equal(state.connection.status, "running");
  assert.deepEqual([state.results.page, state.results.total], [null, null]);
  assert.match(state.results.error, /em andamento/);
  polling.release({ status: "succeeded" });
  await settle();
  assert.equal(state.connection.status, "connected");
  assert.deepEqual(state.results, NO_RESULTS); // o aviso já não se aplica
});

test("nomes das situações: catálogo, ID ausente e catálogo indisponível", async () => {
  const { sales, state, table, paths } = await connected({ "GET /pedidos/vendas/situacoes": { httpStatus: 502, detail: "x" } });
  assert.equal(statusLabel(state.catalog, { id: 9 }), "Nome indisponível (ID 9)");
  assert.equal(state.connection.status, "connected");

  table["GET /pedidos/vendas/situacoes"] = STATUSES; // tenta de novo na próxima consulta
  await sales.ask("pergunta");
  await settle();
  assert.equal(statusLabel(state.catalog, { id: 9 }), "Situação Fictícia");
  assert.equal(statusLabel(state.catalog, { id: 8 }), "Nome indisponível (ID 8)");
  assert.equal(statusLabel(state.catalog, null), "Não informada");
  await sales.ask("pergunta");
  assert.equal(paths("/pedidos/vendas/situacoes").length, 2); // o catálogo lido é reaproveitado
});

test("o detalhe usa o ID interno e ignora uma resposta atrasada", async () => {
  let releaseFirst;
  const { sales, state } = await connected({
    "GET /pedidos/vendas/1001": () => new Promise((resolve) => { releaseFirst = () => resolve({ id: 1001 }); }),
    "GET /pedidos/vendas/1002": { id: 1002 },
    "GET /pedidos/vendas/1003": { httpStatus: 404, detail: "Registro não encontrado no Bling." },
  });
  const first = sales.openDetail(1001);
  await sales.openDetail(1002);
  releaseFirst();
  await first;
  assert.equal(state.detail.order.id, 1002);
  await sales.openDetail(1003);
  assert.deepEqual([state.detail.order, state.detail.error], [null, "Registro não encontrado no Bling."]);
  sales.closeDetail();
  assert.equal(state.detail.open, false);
});

test("o total usa o período exibido e mantém a página", async () => {
  const { sales, state, paths } = await connected({ "GET /pedidos/vendas/total": [TOTAL, { ...TOTAL, completo: false, precisa_reconectar: true }] });
  await sales.ask("pergunta");
  await sales.calculateTotal();
  assert.deepEqual(paths("/pedidos/vendas/total"), ["/pedidos/vendas/total?data_inicial=2026-12-01&data_final=2026-12-07"]);
  assert.deepEqual([state.results.total, state.results.page], [TOTAL, PAGE]);
  await sales.calculateTotal();
  assert.equal(state.results.total.completo, false);
  assert.equal(state.connection.status, "reconnect");
});

test("servidor fora do ar", async () => {
  const { sales, state } = setup({ "GET /auth/bling/status": () => { throw new TypeError("rede"); } });
  await sales.start();
  assert.equal(state.connection.status, "offline");
  assert.match(state.connection.message, /falar com a aplicação/);
});

test("resposta que não é JSON vira uma mensagem genérica", async () => {
  const fetch = async () => ({ ok: false, status: 500, json: async () => { throw new SyntaxError("html"); } });
  const sales = createSales({ request: createRequest({ fetch }) });
  await sales.ask("pergunta");
  assert.equal(sales.state.results.error, "A aplicação respondeu com um erro (HTTP 500).");
});

test("consulta feita durante a autorização orienta a concluí-la", async () => {
  const { sales, state, table } = await connected();
  table["POST /chat"] = { httpStatus: 409, detail: "x" };
  table["GET /auth/bling/status"] = [{ status: "running" }, { status: "running" }, { status: "succeeded" }];
  await sales.ask("pergunta");
  assert.match(state.results.error, /em andamento/);
  await settle();
  assert.equal(state.connection.status, "connected");
});

test("falha ao iniciar a conexão distingue recusa de servidor fora do ar", async () => {
  const { sales, state, table } = setup({ "POST /auth/bling/connect": { httpStatus: 403, detail: "Origem não permitida." } });
  await sales.connect();
  assert.deepEqual(state.connection, { status: "failed", message: "Origem não permitida.", link: null });
  table["POST /auth/bling/connect"] = () => { throw new TypeError("rede"); };
  await sales.connect();
  assert.equal(state.connection.status, "offline");
});

test("formatação de datas e valores", () => {
  assert.equal(formatDate("2026-12-07"), "07/12/2026");
  assert.equal(formatDate("0000-00-00"), "Não informada");
  assert.equal(formatMoney("1234.50").replace(/\s/g, " "), "R$ 1.234,50");
  assert.equal(formatMoney(undefined), "Não informado");
});

test("trocar de pessoa apaga tudo e ignora o que chegar depois", async () => {
  let answer;
  const { sales, state, table, paths } = await connected();
  await sales.ask("pergunta");
  table["POST /chat"] = () => new Promise((resolve) => { answer = resolve; });
  table["GET /pedidos/vendas/1001"] = () => new Promise(() => {});
  const late = sales.ask("outra pergunta");
  void sales.openDetail(1001);
  await settle();
  sales.reset();
  assert.deepEqual([state.connection.status, state.catalog.status], ["checking", "idle"]);
  assert.deepEqual([state.results.page, state.results.answer, state.results.loading, state.detail.open], [null, null, null, false]);
  answer({ tipo: "pedidos", resposta: "de quem saiu", consulta: PAGE, total: null });
  await late;
  assert.deepEqual([state.results.page, state.results.answer], [null, null]);
  assert.equal(paths("/auth/bling/status").length, 1); // nada é consultado por quem saiu
});

test("o acompanhamento da conexão para quando a pessoa sai", async () => {
  const waiting = [];
  const answers = [];
  const request = () => new Promise((resolve, reject) => { answers.push({ resolve, reject }); });
  const sales = createSales({ request, wait: () => new Promise((resolve) => { waiting.push(resolve); }) });
  const first = sales.start();
  answers[0].resolve({ status: "running" });
  await settle();
  sales.reset(); // durante o intervalo
  waiting[0]();
  await first;
  assert.deepEqual([answers.length, sales.state.connection.status], [1, "checking"]);

  for (const finish of [({ resolve }) => resolve({ status: "succeeded" }), ({ reject }) => reject(new Error("tarde"))]) {
    const pending = sales.start();
    sales.reset(); // durante a pergunta
    finish(answers.at(-1));
    await pending;
    assert.equal(sales.state.connection.status, "checking");
  }
  for (const finish of [({ resolve }) => resolve({}), ({ reject }) => reject(new Error("tarde"))]) {
    const connecting = sales.connect();
    sales.reset(); // durante o pedido de conexão
    const before = answers.length;
    finish(answers.at(-1));
    await connecting;
    assert.deepEqual([answers.length, sales.state.connection.status], [before, "checking"]);
  }
});

test("o filtro por situação segue nas próximas páginas com os mesmos IDs", async () => {
  const filtered = { ...PAGE, situacoes: [9, 6] };
  const { sales, paths } = await connected({ "GET /pedidos/vendas": [filtered, LAST_PAGE] });
  await sales.listOrders({ data_inicial: "2026-12-01", data_final: "2026-12-07", grupo: "abertas" });
  await sales.nextPage("listing");
  assert.deepEqual(paths("/pedidos/vendas?"), [
    "/pedidos/vendas?data_inicial=2026-12-01&data_final=2026-12-07&grupo=abertas",
    "/pedidos/vendas?data_inicial=2026-12-01&data_final=2026-12-07&pagina=2&limite=2&situacoes=9&situacoes=6",
  ]);
});
