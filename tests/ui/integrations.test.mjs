// A tela de integrações na página real, com a API simulada e sem rede.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, describe, test } from "node:test";

import { JSDOM } from "jsdom";

const HOSTILE = "<img src=x onerror=alert(1)>";
const WHEN = "2026-12-24T12:00:00Z";
const BLING = {
  id: "bling_mcp", disponivel: true, acesso: "valid", tentativa: "succeeded", problema: null, conectada_em: WHEN, terminou_em: null,
  leitura: true, escrita: false, conta_comprovada: false, revogacao: null, ultima_resposta: WHEN, ultima_falha: null, pausa_em: null,
  duracao_ms: 840, tentativas: 2, contrato: { conferido_em: WHEN, mudou_em: null, paradas: [] },
};
const REST = { ...BLING, id: "bling_rest", disponivel: false, acesso: null, tentativa: null, ultima_resposta: null, contrato: null };
const answer = (more = {}) => ({ conectores: [{ ...BLING, ...more }, REST] });
const LATER = { leitura: null, escrita: null, ultima_resposta: null, duracao_ms: null, tentativas: null, contrato: { conferido_em: null, mudou_em: null, paradas: [] } };
const A = { id: "a", nome: "Loja A", perfil: "owner" };
const ALL = ["bling", "pedidos", "faturamento", "chat", "pessoas", "unidades", "auditoria"];
const view = (more = {}) => ({
  etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa: A, empresas: [A], impedimento: null,
  pode: ALL, recorte: { empresa_toda: true, unidades: [] }, ...more,
});
const UNKNOWN = { situacao: "unknown", nome: null, conferencia: null, unidade: null, vale_ate: null };
const refused = (httpStatus, motivo, detail = motivo) => ({ httpStatus, motivo, detail });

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
  routes.set("GET /integracoes", answer());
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

const integrations = () => $("integrations-list").textContent;
const action = (label) => labelled(`${label}: Bling: pedidos e totais`);
const shown = () => [...$("integrations-list").querySelectorAll("button")].map((node) => node.textContent);

describe("integrações", { concurrency: false }, () => {
  beforeEach(async () => {
    for (const dialog of document.querySelectorAll("dialog")) if (dialog.open) dialog.close();
    await recheck(refused(401, "sem_sessao"));
    defaults();
    calls.length = 0;
    await enter();
  });

  test("mostra a última resposta, o acesso e o conector que ainda não existe, e abrir não consulta o Bling", async () => {
    await administer("integrations");
    assert.equal($("team-integrations").hidden, false);
    assert.equal($("connection").hidden, false);
    assert.match(integrations(), /Bling: pedidos e totaisConectado/);
    assert.match(integrations(), /Última resposta do Bling24\/12\/2026/);
    assert.match(integrations(), /Permissões do acessoSó leitura/);
    assert.match(integrations(), /Última consulta0,8 s, em 2 tentativas/);
    assert.match(integrations(), /Bling: avisos do caixaAinda não disponível/);
    assert.deepEqual(shown(), ["Verificar agora", "Conectar de novo", "Desconectar"]);
    assert.equal(sent("POST /integracoes/bling/verificacao").length, 0);
  });

  const states = [
    ["nunca conectada", { ...LATER, acesso: "none", tentativa: "idle", conectada_em: null }, /Não conectado.*Nenhuma ainda/, ["Conectar"]],
    ["conectando", { ...LATER, acesso: "none", tentativa: "running" }, /Conectando.*Falta autorizar no Bling/, []],
    ["vencida", { acesso: "expired" }, /Conectado.*será renovado na próxima consulta/, ["Verificar agora", "Conectar de novo", "Desconectar"]],
    ["renovando", { acesso: "renewing" }, /Renovando o acesso/, ["Verificar agora", "Conectar de novo", "Desconectar"]],
    ["retirada no Bling", { ...LATER, acesso: "reconnect", tentativa: "idle" }, /Precisa conectar de novo.*retirado no Bling/, ["Conectar de novo"]],
    ["ilegível", { ...LATER, acesso: "unavailable", tentativa: "failed", problema: "Confira a chave." }, /ilegível.*Confira a chave/, ["Conectar de novo", "Desconectar"]],
    ["desligada dos dois lados", { ...LATER, acesso: "disconnected", tentativa: "idle", terminou_em: WHEN, revogacao: "done" }, /Desconectado.*confirmou.*Terminou em/, ["Conectar de novo"]],
    ["desligada só aqui", { ...LATER, acesso: "disconnected", tentativa: "idle", terminou_em: WHEN, revogacao: "pending" }, /não confirmou.*remova o Teseu/, ["Conectar de novo"]],
    ["tentativa que falhou", { ...LATER, acesso: "none", tentativa: "failed", problema: HOSTILE }, /<img src=x/, ["Conectar"]],
  ];
  for (const [name, more, text, buttons] of states) {
    test(`situação ${name}`, async () => {
      routes.set("GET /integracoes", answer(more));
      await administer("integrations");
      assert.match(integrations(), text);
      assert.deepEqual(shown(), buttons);
      assert.equal($("integrations-list").querySelector("img"), null);
    });
  }

  test("uma falha mais nova não esconde a última resposta, e uma mudança do Bling diz o que parou", async () => {
    routes.set("GET /integracoes", answer({
      ultima_falha: { quando: WHEN, frase: "O Bling recebeu consultas demais agora." }, pausa_em: WHEN, escrita: true,
      contrato: { conferido_em: WHEN, mudou_em: WHEN, paradas: ["Detalhe de um pedido"] },
    }));
    await administer("integrations");
    assert.match(integrations(), /A última consulta falhou em .*consultas demais/);
    assert.match(integrations(), /Parado até o Teseu ser ajustado: Detalhe de um pedido\. O resto continua/);
    assert.match(integrations(), /Leitura e escrita\. O Teseu só usa a leitura/);
    assert.match(integrations(), /Última resposta do Bling24/);
    assert.match(integrations(), /Limite de consultas atingido em/);
  });

  test("verificar pergunta uma vez, avisa enquanto espera e mostra a resposta", async () => {
    await administer("integrations");
    let release;
    routes.set("POST /integracoes/bling/verificacao", () => new Promise((resolve) => { release = resolve; }));
    await click(action("Verificar agora"));
    assert.equal($("team-loading").textContent, "Perguntando ao Bling…");
    await click(action("Verificar agora"));
    assert.equal(sent("POST /integracoes/bling/verificacao").length, 1);
    release(answer({ tentativas: 1, duracao_ms: 1200 }));
    await settle();
    assert.equal($("team-notice").textContent, "O Bling respondeu agora.");
    assert.match(integrations(), /Última consulta1,2 s(?!, em)/);

    routes.set("POST /integracoes/bling/verificacao", refused(503, null, "Tente de novo em 30 segundos."));
    routes.set("GET /integracoes", answer({ ultima_falha: { quando: WHEN, frase: "Tente de novo em instantes." } }));
    await click(action("Verificar agora"));
    assert.equal($("team-error").textContent, "Tente de novo em 30 segundos.");
    assert.equal($("team-notice").textContent, "");
    assert.match(integrations(), /A última consulta falhou/);
  });

  test("desconectar explica o efeito, pede a senha e limpa o que era da conexão", async () => {
    routes.set("GET /pedidos/vendas", { data_inicial: "2026-12-01", data_final: "2026-12-02", pagina: 1, limite: 100, quantidade: 1, tem_mais: false, proxima_pagina: null, pedidos: [{ id: 7, numero: 7, data: "2026-12-01", total: "10", situacao: { id: 9 } }] });
    await click("area-sales");
    await submit("period-form");
    assert.match($("listing-results").textContent, /10,00/);
    await administer("integrations");
    await click(action("Desconectar"));
    assert.match($("team-confirm-text").textContent, /Ninguém da empresa vai conseguir consultar/);
    assert.equal(sent("POST /auth/bling/disconnect").length, 0);

    routes.set("POST /auth/bling/disconnect", refused(403, "confirmar_senha", "Confirme a senha."));
    await click("team-confirm-send");
    assert.equal($("confirm").open, true);
    routes.set("POST /sessao/confirmacao", {});
    routes.set("POST /auth/bling/disconnect", { remote_revocation: "pending" });
    routes.set("GET /auth/bling/status", { status: "idle", error: null });
    routes.set("GET /integracoes", answer({ ...LATER, acesso: "disconnected", tentativa: "idle", terminou_em: WHEN, revogacao: "pending" }));
    $("confirm-password").value = "uma frase de teste";
    await submit("confirm-form");
    await settle(20);
    assert.equal(sent("POST /auth/bling/disconnect").length, 2);
    assert.match($("team-notice").textContent, /desconectada do Bling/);
    assert.match(integrations(), /Desconectado.*não confirmou/);
    assert.equal($("connection-text").textContent, "Bling não conectado");
    assert.equal($("listing-results").textContent, "");
  });

  test("conectar de novo avisa sobre os vínculos, e a tela acompanha até o fim", async () => {
    await administer("integrations");
    await click(action("Conectar de novo"));
    assert.match($("team-confirm-text").textContent, /precisam ser confirmadas de novo/);
    assert.equal(sent("POST /auth/bling/connect").length, 0);
    routes.set("POST /auth/bling/connect", { status: "running" });
    routes.set("GET /auth/bling/status", { status: "running", authorization_url: "https://bling.example/autorizar" });
    routes.set("GET /integracoes", answer({ tentativa: "running" }));
    await click("team-confirm-send");
    await settle(20);
    assert.equal($("team-confirm").open, false);
    assert.match(integrations(), /Conectando/);
    assert.equal($("open-bling").hidden, false);
    routes.set("GET /auth/bling/status", { status: "succeeded", error: null });
    routes.set("GET /integracoes", answer());
    await settle(1600);
    assert.match(integrations(), /pedidos e totaisConectado/);
    assert.equal($("open-bling").hidden, true);
  });

  test("a resposta de antes não aparece para outra empresa nem depois de sair", async () => {
    let release;
    routes.set("GET /integracoes", () => new Promise((resolve) => { release = resolve; }));
    await administer("integrations");
    await recheck(view({ empresa: { ...A, id: "b", nome: "Loja B" } }));
    release(answer({ ultima_falha: { quando: WHEN, frase: "da empresa anterior" } }));
    await settle();
    assert.doesNotMatch(document.body.textContent, /da empresa anterior/);
    await recheck(refused(401, "sem_sessao"));
    assert.equal(integrations(), "");
  });

  test("sem a permissão, a aba não existe; sem resposta, dá para tentar de novo", async () => {
    await recheck(view({ pode: ALL.filter((name) => name !== "bling") }));
    await click("area-team");
    assert.equal($("show-integrations").hidden, true);
    assert.equal($("connection").hidden, true);
    await recheck(view());
    routes.set("GET /integracoes", refused(503, "indisponivel", "Tente de novo em instantes."));
    await administer("integrations");
    assert.equal($("team-failed-text").textContent, "Tente de novo em instantes.");
    routes.set("GET /integracoes", answer());
    await click("team-retry");
    assert.match(integrations(), /Conectado/);
  });
});
