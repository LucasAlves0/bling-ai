// Página real (index.html + app.js), com o proprietário já dentro, em um DOM simulado, com a API simulada e sem rede.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, test } from "node:test";

import { JSDOM } from "jsdom";

const HOSTILE = "<img src=x onerror=alert(1)>";
const ORDER = { id: 1001, numero: 7, data: "2026-12-02", total: 1234.5, situacao: { id: 9 } };
const PAGE = {
  data_inicial: "2026-12-01", data_final: "2026-12-07", pagina: 1, limite: 2, quantidade: 1,
  tem_mais: true, proxima_pagina: 2, pedidos: [ORDER],
};
const TOTAL = {
  data_inicial: "2026-12-01", data_final: "2026-12-07", completo: true, motivo_incompleto: null,
  precisa_reconectar: false, quantidade: 1, valor: "1234.50", pedidos_consultados: 3,
  criterios: { situacoes: ["Atendido"], data: "Data do pedido", valor: "Campo total", lojas: "Todas" },
};
const DETAIL = {
  ...ORDER, dataSaida: "0000-00-00", dataPrevista: "2026-12-05", numeroLoja: "", totalProdutos: 1300, frete: 0,
  outrasDespesas: 0, desconto: { valor: 5, unidade: "PERCENTUAL" },
  itens: [{ codigo: "COD-1", descricao: HOSTILE, unidade: "UN", quantidade: 2, valor: 650, desconto: 0 }],
};

const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/" });
const { window } = dom;
const { document } = window;
after(() => window.close());

// O jsdom não implementa a abertura modal; basta reproduzir o atributo e o evento.
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() {
  this.open = false;
  this.dispatchEvent(new window.Event("close"));
};

const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  calls.push({ method, path, body });
  const reply = routes.get(`${method} ${path.split("?")[0]}`);
  if (reply === undefined) throw new Error(`rota inesperada: ${method} ${path}`);
  const { httpStatus = 200, ...data } = await reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
};
routes.set("GET /sessao", {
  etapa: "pronta", nome: "Ana", email: "ana@demo.example", pode: ["bling", "pedidos", "faturamento", "chat"], impedimento: null,
  empresa: { id: "a", nome: "Loja Fictícia", perfil: "owner" }, empresas: [{ id: "a", nome: "Loja Fictícia", perfil: "owner" }],
});
routes.set("GET /auth/bling/status", { status: "idle", error: null });
routes.set("GET /pedidos/vendas/situacoes", { id_modulo: 20, situacoes: [{ id: 9, nome: HOSTILE }] });

Object.assign(globalThis, { window, document });
// A conferência de um em um minuto não segura o fim dos testes.
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const text = (id) => $(id).textContent.replace(/\s/g, " ");
const button = (label) => [...document.querySelectorAll("button")].find((node) => node.textContent === label);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
async function click(node) {
  node.click();
  await settle();
}
async function ask(question) {
  $("question").value = question;
  $("question-form").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
}
async function connect() {
  routes.set("POST /auth/bling/connect", { status: "running" });
  routes.set("GET /auth/bling/status", { status: "succeeded", error: null });
  if (!$("connect").hidden) await click($("connect"));
  assert.equal($("connection").dataset.status, "connected");
}
async function disconnect() {
  await connect();
  routes.set("POST /chat", { httpStatus: 409, detail: "x" });
  routes.set("GET /auth/bling/status", { status: "idle", error: null });
  await ask("pergunta");
  assert.equal(text("connect"), "Reconectar ao Bling");
}
await settle();
const initial = { connection: text("connection-text"), button: text("connect"), askDisabled: $("ask").disabled };

// A página é uma só, mas cada teste a leva ao estado de que precisa e define as próprias rotas.

test("ao abrir sem conexão, a página orienta a conectar", () => {
  assert.deepEqual(initial, { connection: "Bling não conectado", button: "Conectar ao Bling", askDisabled: true });
});

test("autorizar é um link do Bling, com o foco, e dá para desistir", async () => {
  await disconnect();
  const url = "https://www.bling.com.br/autorizar?state=ficticio";
  routes.set("POST /auth/bling/connect", { status: "running" });
  routes.set("GET /auth/bling/status", { status: "running", authorization_url: url });
  $("connect").focus();
  await click($("connect"));
  const link = $("open-bling");
  assert.deepEqual([link.hidden, link.getAttribute("href"), link.target, link.rel], [false, url, "_blank", "noopener noreferrer"]);
  assert.match(text("connection-help"), /entre na conta da empresa/);

  routes.set("POST /auth/bling/cancel", {});
  routes.set("GET /auth/bling/status", { status: "idle", error: null });
  await click($("cancel-connection"));
  assert.deepEqual([link.hidden, link.hasAttribute("href"), $("cancel-connection").hidden], [true, false, true]);
  assert.equal(text("connect"), "Conectar ao Bling");
});

test("sem conexão não é possível perguntar, e a falha ao conectar é explicada", async () => {
  await disconnect();
  const before = calls.length;
  await ask("pergunta");
  assert.equal(calls.length, before);

  routes.set("POST /auth/bling/connect", { httpStatus: 502, detail: "Motivo fictício" });
  await click($("connect"));
  assert.equal(text("connection-help"), "Motivo fictício");
  assert.equal(text("connect"), "Tentar de novo");
});

test("a lista mostra datas, valores e situação, e textos do Bling nunca viram HTML", async () => {
  await connect();
  routes.set("POST /chat", { tipo: "pedidos", resposta: HOSTILE, consulta: PAGE, total: null });
  await ask("Pedidos de 01/12/2026 a 07/12/2026");
  const cells = [...document.querySelectorAll("#results td")].map((node) => node.textContent.replace(/\s/g, " "));
  assert.deepEqual(cells, ["7", "02/12/2026", HOSTILE, "R$ 1.234,50", "Ver detalhe"]);
  assert.equal(text("answer"), HOSTILE);
  assert.equal(document.querySelectorAll("img").length, 0);
  assert.equal(button("Página anterior").disabled, true);
  assert.equal(button("Próxima página").disabled, false);
});

test("durante a consulta há aviso de carregamento e os botões ficam bloqueados", async () => {
  await connect();
  routes.set("POST /chat", { tipo: "pedidos", resposta: "ok", consulta: PAGE, total: null });
  await ask("pergunta");
  let release;
  routes.set("GET /pedidos/vendas", new Promise((resolve) => { release = resolve; }));
  await click(button("Próxima página"));
  assert.match(text("progress"), /Buscando a página/);
  assert.equal($("ask").disabled, true);
  assert.equal(button("Calcular total do período").disabled, true);

  release({ ...PAGE, pagina: 2, quantidade: 0, tem_mais: false, proxima_pagina: null, pedidos: [] });
  await settle();
  assert.equal(text("progress"), "");
  assert.match(text("results"), /Esta página não tem pedidos/);
  assert.equal(button("Próxima página").disabled, true);
  assert.equal(document.activeElement.id, "page-title"); // leitores de tela seguem para a nova página
});

test("período sem pedidos tem mensagem própria", async () => {
  await connect();
  routes.set("POST /chat", {
    tipo: "pedidos", resposta: "Não encontrei", total: null,
    consulta: { ...PAGE, quantidade: 0, tem_mais: false, proxima_pagina: null, pedidos: [] },
  });
  await ask("pergunta");
  assert.match(text("results"), /Não encontrei pedidos nesse período\. Confira as datas/);
});

test("total completo e total incompleto são visualmente distintos", async () => {
  await connect();
  routes.set("POST /chat", { tipo: "total", resposta: "ok", consulta: null, total: TOTAL });
  await ask("pergunta");
  assert.match(text("results"), /Total do período.*R\$ 1\.234,50.*1 pedido de 3 consultados.*Atendido/);

  routes.set("POST /chat", {
    tipo: "total", resposta: "ok", consulta: null,
    total: { ...TOTAL, completo: false, motivo_incompleto: "A página 2 falhou." },
  });
  await ask("pergunta");
  assert.match(text("results"), /Total incompleto.*Ainda não foi possível calcular.*A página 2 falhou\..*não valem como total/);
  assert.ok(document.querySelector("#results .incomplete .warning"));
});

test("o detalhe abre, trata campos ausentes e fecha", async () => {
  await connect();
  routes.set("POST /chat", { tipo: "pedidos", resposta: "ok", consulta: PAGE, total: null });
  await ask("pergunta");
  routes.set("GET /pedidos/vendas/1001", DETAIL);
  await click(button("Ver detalhe"));
  assert.equal($("detail").open, true);
  assert.equal(text("detail-title"), "Pedido 7");
  assert.match(text("detail-body"), /Data de saídaNão informada.*Número na lojaNão informado.*Desconto5%/);
  assert.match(text("detail-body"), /COD-1 · <img src=x onerror=alert\(1\)>/);
  assert.equal(document.querySelectorAll("img").length, 0);
  await click($("detail-close"));
  assert.equal($("detail").open, false);

  routes.set("GET /pedidos/vendas/1001", { httpStatus: 404, detail: "Registro não encontrado no Bling." });
  await click(button("Ver detalhe"));
  assert.deepEqual([text("detail-body"), text("detail-error"), $("detail-again").hidden], ["", "Registro não encontrado no Bling.", true]);
  await click($("detail-close"));
});

test("erro na pergunta aparece na página e permite tentar de novo", async () => {
  await connect();
  routes.set("POST /chat", { httpStatus: 503, detail: "Configure o modelo." });
  await ask("pergunta");
  assert.equal(text("error"), "Configure o modelo.");
  assert.equal($("ask").disabled, false);
});

test("os exemplos preenchem a pergunta com o ano e não a enviam", async () => {
  const before = calls.length;
  for (const id of ["example-orders", "example-total"]) {
    await click($(id));
    assert.match($("question").value, /entre \d{2}\/\d{2}\/\d{4} e \d{2}\/\d{2}\/\d{4}\?$/);
  }
  assert.equal(calls.length, before);
});

test("reconectar tira da página os dados e os avisos da conexão anterior", async () => {
  await connect();
  routes.set("POST /chat", { tipo: "total", resposta: "Resposta anterior", consulta: PAGE, total: TOTAL });
  await ask("pergunta");
  routes.set("GET /pedidos/vendas/1001", DETAIL);
  await click(button("Ver detalhe"));
  routes.set("GET /pedidos/vendas", { httpStatus: 409, detail: "x" });
  routes.set("GET /auth/bling/status", { status: "idle", error: null });
  await click(button("Próxima página"));
  assert.match(text("error"), /Conecte de novo/);
  assert.equal($("detail").open, true);

  await connect();
  assert.deepEqual([text("results"), text("answer"), text("error"), text("progress")], ["", "", "", ""]);
  assert.deepEqual([$("detail").open, text("detail-body")], [false, ""]);
  assert.equal($("ask").disabled, false);
});

test("uma falha temporária oferece repetir, só com um clique, sem apagar a pergunta", async () => {
  await connect();
  routes.set("POST /chat", { httpStatus: 504, detail: "O Bling demorou demais." });
  await ask("quais pedidos?");
  const sent = () => calls.filter((call) => call.path === "/chat").length;
  const before = sent();
  assert.deepEqual([$("again").hidden, $("question").value, text("done")], [false, "quais pedidos?", ""]);
  await click($("again"));
  assert.deepEqual([sent(), document.activeElement.id, $("question").value], [before + 1, "again", "quais pedidos?"]);
  routes.set("POST /chat", { tipo: "pedidos", resposta: "ok", consulta: PAGE, total: null });
  await click($("again"));
  assert.deepEqual([sent(), $("again").hidden, text("error"), $("question").value], [before + 2, true, "", ""]);
  assert.equal(document.activeElement.id, "page-title");
});

test("uma recusa que não muda sozinha não convida a repetir", async () => {
  await connect();
  routes.set("POST /chat", { httpStatus: 422, detail: "Informe as datas com o ano." });
  await ask("pergunta");
  assert.deepEqual([text("error"), $("again").hidden], ["Informe as datas com o ano.", true]);
});

test("o total leva o foco ao resultado, e o incompleto pode ser calculado de novo", async () => {
  await connect();
  routes.set("POST /chat", { tipo: "pedidos", resposta: "ok", consulta: PAGE, total: null });
  await ask("pergunta");
  routes.set("GET /pedidos/vendas/total", { ...TOTAL, completo: false, motivo_incompleto: "A página 2 falhou." });
  await click(button("Calcular total do período"));
  assert.deepEqual([document.activeElement.id, text("done")], ["total-title", "Página 1, com 1 pedido. O total do período está incompleto."]);
  routes.set("GET /pedidos/vendas/total", TOTAL);
  await click(button("Calcular de novo"));
  assert.deepEqual([document.activeElement.id, text("done")], ["total-title", "Página 1, com 1 pedido. Total do período: R$ 1.234,50."]);
});

test("o detalhe que falhou pode ser pedido de novo sem perder o foco", async () => {
  await connect();
  routes.set("POST /chat", { tipo: "pedidos", resposta: "ok", consulta: PAGE, total: null });
  await ask("pergunta");
  routes.set("GET /pedidos/vendas/1001", { httpStatus: 502, detail: "O Bling não conseguiu executar a consulta." });
  await click(button("Ver detalhe"));
  assert.deepEqual([$("detail-again").hidden, text("detail-error")], [false, "O Bling não conseguiu executar a consulta."]);
  routes.set("GET /pedidos/vendas/1001", DETAIL);
  await click($("detail-again"));
  assert.deepEqual([$("detail-again").hidden, text("detail-title"), text("detail-done"), document.activeElement.id], [true, "Pedido 7", "Pedido carregado.", "detail-close"]);
  await click($("detail-close"));
});

test("a tabela pode ser alcançada pelo teclado e tem nome", () => {
  const region = document.querySelector("#results .table");
  assert.deepEqual([region.getAttribute("role"), region.tabIndex], ["region", 0]);
  for (const head of region.querySelectorAll("th")) assert.ok(head.textContent.trim() && head.scope === "col");
});

test("uma aba parada em outra empresa não age: a recusa e a volta à aba perguntam de novo onde ela está", async () => {
  await connect();
  const here = await routes.get("GET /sessao");
  const known = () => calls.filter(({ path }) => path === "/sessao").length;
  let before = known();
  routes.set("POST /chat", { httpStatus: 409, motivo: "contexto_mudou", detail: "A empresa mudou em outra aba." });
  await ask("Pedidos de 01/12/2026");
  assert.equal(known(), before + 1);

  before = known();
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
  assert.equal(known(), document.visibilityState === "visible" ? before + 1 : before);
  routes.set("GET /sessao", here);
});
