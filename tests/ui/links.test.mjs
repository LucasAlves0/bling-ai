// Vínculos com o Bling, computadores e a escolha da unidade na página real, com a API simulada e sem rede.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, describe, test } from "node:test";

import { JSDOM } from "jsdom";

const HOSTILE = "<img src=x onerror=alert(1)>";
const NORTE = { id: "n", nome: "Norte" };
const SUL = { id: "s", nome: "Sul" };
const WHEN = "2026-12-24T12:00:00Z";
const LINKS = {
  conexao: { ativa: true, geracao: 4, conta_comprovada: false },
  lojas: [
    { id: "l1", codigo: "101", unidade: NORTE, vale: true, confirmado_em: WHEN },
    { id: "l2", codigo: "102", unidade: SUL, vale: false, confirmado_em: WHEN },
  ],
  depositos: [{ id: "d1", codigo: "10", unidade: NORTE, vale: false, confirmado_em: WHEN }],
  pessoas: [
    { id: "p1", tipo: "seller", codigo: "7", id_pessoa: "fabio", pessoa: HOSTILE, vale: true, confirmado_em: WHEN, pode_alterar: true },
    { id: "p2", tipo: "operator", codigo: "8", id_pessoa: "ana", pessoa: "Ana", vale: false, confirmado_em: WHEN, pode_alterar: false },
  ],
  pode_ligar_lojas: true, unidades: [NORTE, SUL], candidatos: [{ id: "fabio", nome: "Fábio" }],
};
const computer = (id, more) => ({
  id, id_pessoa: "fabio", pessoa: "Fábio", nome: `Caixa ${id}`, situacao: "authorized", conferencia: null, unidade: NORTE,
  unidades: [NORTE], vale_ate: WHEN, visto_em: WHEN, pode_alterar: true, ...more,
});
const COMPUTERS = [
  computer("1", { situacao: "pending", conferencia: "012345", unidade: null }),
  computer("2", { situacao: "pending", conferencia: "999000", unidade: null, unidades: [NORTE, SUL] }),
  computer("3", {}),
  computer("4", { pode_alterar: false }),
];
const A = { id: "a", nome: "Loja A", perfil: "owner" };
const view = (more = {}) => ({
  etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa: A, empresas: [A], impedimento: null,
  pode: ["bling", "pedidos", "faturamento", "chat", "pessoas", "unidades", "auditoria"], recorte: { empresa_toda: true, unidades: [] }, ...more,
});
const UNKNOWN = { situacao: "unknown", nome: null, conferencia: null, unidade: null, vale_ate: null };
const refused = (httpStatus, motivo, detail = motivo) => ({ httpStatus, motivo, detail });
const orders = (numero) => ({
  data_inicial: "2026-12-01", data_final: "2026-12-02", pagina: 1, limite: 100, quantidade: 1, tem_mais: false, proxima_pagina: null,
  pedidos: [{ id: numero, numero, data: "2026-12-01", total: "10", situacao: { id: 9 } }],
});

const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/", pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() {
  this.open = false;
  this.dispatchEvent(new window.Event("close"));
};
const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  const route = `${method} ${path.split("?")[0]}`;
  calls.push({ route, path, body: body && JSON.parse(body) });
  let reply = routes.get(route);
  if (typeof reply === "function") reply = reply(path);
  reply = await reply;
  if (reply === undefined) throw new TypeError(`sem resposta: ${route}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => (Array.isArray(reply) ? reply : data) };
};
function defaults() {
  routes.clear();
  routes.set("GET /sessao", view());
  routes.set("POST /sessao/computador", UNKNOWN);
  routes.set("GET /auth/bling/status", { status: "succeeded", error: null });
  routes.set("GET /pedidos/vendas/situacoes", { situacoes: [] });
  routes.set("POST /equipe/pessoas/consulta", { pessoas: [], total: 0, pagina: 1, paginas: 1, concede: { perfis: [], custos: false, curadoria: false } });
  routes.set("GET /equipe/unidades", []);
  routes.set("GET /equipe/vinculos", LINKS);
  routes.set("GET /equipe/computadores", COMPUTERS);
  routes.set("GET /sessao/abertas", [{ id: "1", esta: true, apelido: null, empresa: "Loja A", usada_em: WHEN, aberta_em: WHEN }]);
}
defaults();
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const settle = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));
const sent = (route) => calls.filter((call) => call.route === route);
const labelled = (label) => [...document.querySelectorAll("#team button")].find((node) => node.getAttribute("aria-label") === label);
const lines = (id) => [...$(id).children].map((node) => node.textContent);
async function click(target) {
  (typeof target === "string" ? $(target) : target).click();
  await settle();
}
async function submit(id) {
  $(id).dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
}
async function recheck(answer = view()) {
  routes.set("GET /sessao", answer);
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
// Depois de sair, a página só volta pelo formulário de entrada.
async function enter() {
  routes.set("POST /sessao", { etapa: "pronta" });
  $("email").value = "ana@demo.example";
  $("password").value = "uma frase de teste";
  await submit("sign-in");
}
async function administer(section) {
  await click("area-team");
  await click(`show-${section}`);
}
async function choose(id, value) {
  $(id).value = value;
  $(id).dispatchEvent(new window.Event("change", { bubbles: true }));
  await settle();
}

describe("vínculos e computadores", { concurrency: false }, () => {
  beforeEach(async () => {
    for (const dialog of document.querySelectorAll("dialog")) if (dialog.open) dialog.close();
    await recheck(refused(401, "sem_sessao"));
    defaults();
    calls.length = 0;
    await enter();
  });

  test("lojas e vendedores aparecem como texto, com o que precisa ser confirmado de novo", async () => {
    await administer("links");
    assert.equal($("team-links").hidden, false);
    assert.match(lines("links-list")[0], /^Loja 101: NorteConfirmado em/);
    assert.match(lines("links-list")[1], /Confirme de novo: a empresa conectou/);
    assert.ok(lines("links-people")[0].includes(`Vendedor 7: ${HOSTILE}`));
    assert.equal($("links-people").querySelector("img"), null);
    assert.equal(labelled("Desligar: operador 8"), undefined); // está acima de quem olha
    routes.set("POST /equipe/vinculos/lojas", { resultado: "feito" });
    await click(labelled("Confirmar de novo: a loja 102"));
    assert.deepEqual(sent("POST /equipe/vinculos/lojas")[0].body, { codigo: "102", id_unidade: "s", geracao: 4 });
    assert.equal($("team-notice").textContent, "Loja 102 ligada a Sul.");
  });

  test("um depósito tem o próprio vínculo, mesmo com o código de uma loja", async () => {
    await administer("links");
    assert.match(lines("links-deposits")[0], /^Depósito 10: NorteConfirme de novo/);
    routes.set("POST /equipe/vinculos/depositos", { resultado: "feito" });
    $("deposit-link-form").elements.codigo.value = "101";
    $("deposit-link-unit").value = "s";
    await submit("deposit-link-form");
    assert.deepEqual(sent("POST /equipe/vinculos/depositos")[0].body, { codigo: "101", id_unidade: "s", geracao: 4 });
    assert.equal(sent("POST /equipe/vinculos/lojas").length, 0);
    routes.set("POST /equipe/vinculos/depositos/d1/remocao", { resultado: "feito" });
    await click(labelled("Desligar: o depósito 10"));
    await click("team-confirm-send");
    assert.equal(sent("POST /equipe/vinculos/depositos/d1/remocao").length, 1);
  });

  test("ligar leva a conexão que estava na tela, e uma recusa não apaga o que foi digitado", async () => {
    await administer("links");
    $("store-link-form").elements.codigo.value = " 103 ";
    $("store-link-unit").value = "n";
    routes.set("POST /equipe/vinculos/lojas", refused(422, "corrigir", "Este código já está ligado."));
    await submit("store-link-form");
    assert.deepEqual([$("team-error").textContent, $("store-link-form").elements.codigo.value], ["Este código já está ligado.", " 103 "]);
    routes.set("POST /equipe/vinculos/lojas", { resultado: "feito" });
    await submit("store-link-form");
    assert.deepEqual(sent("POST /equipe/vinculos/lojas").at(-1).body, { codigo: "103", id_unidade: "n", geracao: 4 });
    assert.equal($("store-link-form").elements.codigo.value, "");

    $("person-link-form").elements.tipo.value = "operator";
    $("person-link-form").elements.codigo.value = "9";
    $("person-link-person").value = "fabio";
    routes.set("POST /equipe/vinculos/pessoas", { resultado: "feito" });
    await submit("person-link-form");
    assert.deepEqual(sent("POST /equipe/vinculos/pessoas")[0].body, { tipo: "operator", codigo: "9", id_pessoa: "fabio", geracao: 4 });
    routes.set("POST /equipe/vinculos/pessoas", refused(409, "nao_se_aplica", "A conexão com o Bling mudou."));
    $("person-link-form").elements.codigo.value = "9";
    $("person-link-person").value = "fabio";
    await submit("person-link-form");
    assert.equal($("team-error").textContent, "A conexão com o Bling mudou.");
    assert.equal(sent("GET /equipe/vinculos").length, 4); // abriu, duas mudanças e a recusa: a lista é lida de novo
  });

  test("desligar pergunta antes, e o foco continua na página", async () => {
    await administer("links");
    await click(labelled("Desligar: a loja 101"));
    assert.deepEqual([$("team-confirm").open, document.activeElement.id], [true, "team-confirm-cancel"]);
    await click("team-confirm-cancel");
    assert.equal(sent("POST /equipe/vinculos/lojas/l1/remocao").length, 0);
    routes.set("POST /equipe/vinculos/pessoas/p1/remocao", { resultado: "feito" });
    await click(labelled("Desligar: vendedor 7"));
    await click("team-confirm-send");
    assert.equal(sent("POST /equipe/vinculos/pessoas/p1/remocao").length, 1);
    assert.equal($("team-notice").textContent, "Código 7 desligado.");
  });

  test("sem conexão e sem ser o proprietário, a página explica em vez de oferecer", async () => {
    routes.set("GET /equipe/vinculos", { ...LINKS, conexao: { ativa: false, geracao: 0, conta_comprovada: false }, pode_ligar_lojas: false, pessoas: [] });
    await administer("links");
    assert.match($("links-state").textContent, /não está conectada/);
    assert.deepEqual([$("store-link-form").hidden, $("links-only-owner").hidden, $("sellers-empty").hidden], [true, false, false]);
    assert.equal($("person-link-form").querySelector("button").disabled, true);
    assert.equal(labelled("Confirmar de novo: a loja 102"), undefined);
    routes.set("GET /equipe/vinculos", refused(503, "indisponivel", "Tente de novo."));
    await click("show-links");
    assert.deepEqual([$("team-failed").hidden, $("team-failed-text").textContent], [false, "Tente de novo."]);
  });

  test("autorizar mostra o número e só escolhe a unidade se houver uma", async () => {
    await administer("computers");
    assert.match(lines("computers-list")[0], /^Caixa 1 · FábioPedido em aberto · Número 012 345/);
    assert.match(lines("computers-list")[2], /Autorizado em Norte/);
    assert.equal(labelled("Retirar: Caixa 4, de Fábio"), undefined);
    await click(labelled("Autorizar: Caixa 1, de Fábio"));
    assert.deepEqual([$("authorize").open, $("authorize-check").textContent, $("authorize-unit").value], [true, "012 345", "n"]);
    assert.equal(document.activeElement.id, "authorize-unit");
    await click("authorize-cancel");
    await click(labelled("Autorizar: Caixa 2, de Fábio"));
    assert.equal($("authorize-unit").value, ""); // duas unidades: a página não escolhe pela pessoa
    $("authorize-unit").value = "s";
    routes.set("POST /equipe/computadores/2/autorizacao", refused(422, "corrigir", "Escolha uma unidade em que a pessoa atua."));
    await submit("authorize-form");
    assert.equal($("authorize-error").textContent, "Escolha uma unidade em que a pessoa atua.");
    routes.set("POST /equipe/computadores/2/autorizacao", { resultado: "feito" });
    await submit("authorize-form");
    assert.deepEqual(sent("POST /equipe/computadores/2/autorizacao").at(-1).body, { id_unidade: "s" });
    assert.deepEqual([$("authorize").open, $("team-notice").textContent], [false, "Caixa 2 autorizado."]);
    routes.set("POST /equipe/computadores/3/remocao", { resultado: "feito" });
    await click(labelled("Retirar: Caixa 3, de Fábio"));
    await click("team-confirm-send");
    assert.equal($("team-notice").textContent, "Caixa 3 não está mais autorizado.");
  });

  test("a pessoa pede, vê o número e pode desistir", async () => {
    assert.equal(sent("POST /sessao/computador").length, 1); // ao entrar, uma vez
    await click("open-settings");
    await click("settings-security");
    await click("security-sessions");
    assert.deepEqual([$("own-computer").hidden, $("own-computer-form").hidden, $("own-computer-remove").hidden], [false, false, true]);
    $("own-computer-name").value = "Caixa 1";
    routes.set("POST /sessao/computador/pedido", { resultado: "feito" });
    routes.set("POST /sessao/computador", { ...UNKNOWN, situacao: "pending", nome: "Caixa 1", conferencia: "012345", vale_ate: WHEN });
    await submit("own-computer-form");
    assert.deepEqual(sent("POST /sessao/computador/pedido")[0].body, { nome: "Caixa 1" });
    assert.match($("own-computer-text").textContent, /número 012 345/);
    assert.deepEqual([document.activeElement.id, $("own-computer-remove").textContent], ["own-computer-title", "Cancelar o pedido"]);
    routes.set("POST /sessao/computador", { ...UNKNOWN, situacao: "authorized", nome: "Caixa 1", unidade: "Norte", vale_ate: WHEN });
    await click("security-sessions");
    assert.match($("own-computer-text").textContent, /^Caixa 1 está autorizado em Norte até/);
    routes.set("POST /sessao/computador/remocao", { resultado: "retirado" });
    routes.set("POST /sessao/computador", UNKNOWN);
    await click("own-computer-remove");
    assert.deepEqual([$("own-computer-form").hidden, document.activeElement.id], [false, "own-computer-title"]);
    routes.set("POST /sessao/computador/pedido", refused(422, "corrigir", "O nome precisa ter de 1 a 40 caracteres."));
    $("own-computer-name").value = "x";
    await submit("own-computer-form");
    assert.equal($("own-sessions-error").textContent, "O nome precisa ter de 1 a 40 caracteres.");
    assert.equal($("own-computer-name").value, "x");
  });

  test("sem separação por unidade, a página diz o que mostra e não oferece a escolha", async () => {
    await click("area-sales");
    assert.deepEqual([$("scope").hidden, $("scope-note").hidden], [true, false]);
    assert.match($("scope-note").textContent, /todas as lojas da empresa/);
    routes.set("GET /pedidos/vendas", orders(1));
    await submit("period-form");
    assert.equal(sent("GET /pedidos/vendas")[0].path.includes("unidade"), false);
  });

  test("trocar de unidade limpa a tela e descarta o que ainda ia chegar", async () => {
    await recheck(view({ recorte: { empresa_toda: true, unidades: [NORTE, SUL] } }));
    await click("area-sales");
    assert.deepEqual([...$("scope-unit").options].map(({ text }) => text), ["Empresa toda", "Norte", "Sul"]);
    routes.set("GET /pedidos/vendas", orders(1));
    await submit("period-form");
    assert.match($("listing-results").textContent, /Pedidos de/);
    await choose("scope-unit", "n");
    assert.equal($("listing-results").textContent, "");

    let deliver;
    routes.set("GET /pedidos/vendas", (path) => (path.includes("unidade=n") ? new Promise((resolve) => { deliver = resolve; }) : orders(2)));
    await submit("period-form");
    await choose("scope-unit", "s");
    await submit("period-form");
    deliver(orders(777));
    await settle();
    assert.equal($("listing-results").textContent.includes("777"), false);
    assert.ok(sent("GET /pedidos/vendas").at(-1).path.includes("unidade=s"));

    routes.set("GET /pedidos/vendas/2", { id: 2, numero: 2, total: "10", itens: [] });
    await click($("listing-results").querySelector("button.link"));
    assert.equal(sent("GET /pedidos/vendas/2")[0].path, "/pedidos/vendas/2?unidade=s");
    routes.set("POST /chat", { tipo: "periodo_necessario", resposta: "Informe o período.", consulta: null, total: null });
    $("question").value = "Quantos?";
    await submit("question-form");
    assert.deepEqual(sent("POST /chat")[0].body, { mensagem: "Quantos?", unidade: "s" });
    await choose("scope-unit", "n");
    assert.deepEqual([$("detail").open, $("answer").textContent], [false, ""]);
  });

  test("quem só alcança unidades nunca vê “Empresa toda”, e perder uma limpa tudo", async () => {
    await recheck(view({ empresa: { ...A, perfil: "manager" }, pode: ["pedidos", "faturamento", "chat"], recorte: { empresa_toda: false, unidades: [NORTE, SUL] } }));
    await click("area-sales");
    assert.deepEqual([...$("scope-unit").options].map(({ text }) => text), ["Norte", "Sul"]);
    routes.set("GET /pedidos/vendas", orders(5));
    await submit("period-form");
    assert.ok(sent("GET /pedidos/vendas")[0].path.includes("unidade=n"));
    await recheck(view({ empresa: { ...A, perfil: "manager" }, pode: ["pedidos", "faturamento", "chat"], recorte: { empresa_toda: false, unidades: [SUL] } }));
    assert.deepEqual([$("listing-results").textContent, $("scope-unit").value], ["", "s"]);
  });
});
