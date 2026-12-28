// A entrada na página real (index.html + app.js): formulários, menu, foco, senhas e retirada dos dados.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

const HOSTILE = "<img src=x onerror=alert(1)>";
const SECRET = "uma frase de teste";
const A = { id: "a", nome: HOSTILE, perfil: "owner" };
const B = { id: "b", nome: "Loja B", perfil: "seller" };
const ANA = { etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa: A, empresas: [A, B], pode: ["bling", "pedidos", "faturamento", "chat"], impedimento: null };
const CHOOSING = { ...ANA, etapa: "empresa", empresa: null };
const refused = (httpStatus, motivo, detail = motivo, espera = undefined) => ({ httpStatus, motivo, detail, espera });
const NOBODY = refused(401, "sem_sessao");
const PAGE = {
  data_inicial: "2026-12-01", data_final: "2026-12-07", pagina: 1, limite: 2, quantidade: 1,
  tem_mais: false, proxima_pagina: null, pedidos: [{ id: 1, numero: 4321, data: "2026-12-02", total: 10, situacao: { id: 9 } }],
};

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
  if (typeof reply === "function") reply = reply();
  reply = await reply;
  if (reply === undefined || reply === "offline") throw new TypeError(`sem resposta: ${route}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
};
routes.set("GET /sessao", NOBODY);
routes.set("GET /auth/bling/status", { status: "succeeded", error: null });
routes.set("GET /pedidos/vendas/situacoes", { situacoes: [] });

Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const PANELS = ["checking", "unavailable", "sign-in", "email-proof", "company", "leaving", "blocked", "chat", "sales"];
const visible = () => PANELS.filter((id) => !$(id).hidden).join();
const settle = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));
// A contagem é de um segundo, mas uma máquina ocupada atrasa o relógio: espera pelo botão, com um prazo.
const enabled = async (button) => { for (let n = 0; button.disabled && n < 100; n++) await settle(50); };
async function click(id) {
  $(id).click();
  await settle();
}
async function submit(id) {
  $(id).dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
}
async function enter(view = ANA) {
  routes.set("POST /sessao", { etapa: view.etapa });
  routes.set("GET /sessao", view);
  $("email").value = "ana@demo.example";
  $("password").value = SECRET;
  await submit("sign-in");
}
async function ask() {
  routes.set("POST /chat", { resposta: "Resposta fictícia", consulta: PAGE, total: null });
  $("question").value = "pergunta sobre a loja";
  await submit("question-form");
  assert.match($("results").textContent, /4321/);
}
function assertNoData() {
  assert.equal($("results").textContent + $("answer").textContent + $("question").value, "");
  assert.equal($("account").hidden, true);
}
function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

await settle();
const opened = { visible: visible(), focus: document.activeElement.id, notice: $("notice").textContent };

test("sem sessão, a página mostra só a entrada, com o foco no e-mail", () => {
  assert.deepEqual(opened, { visible: "sign-in", focus: "email", notice: "" });
  assert.equal(calls.length, 1); // nada do Bling é consultado antes de saber quem é
  assert.equal($("connection").hidden, true);
});

test("os campos servem ao leitor de tela e ao gerenciador de senhas", () => {
  assert.equal($("email").autocomplete, "username");
  for (const id of ["password", "confirm-password"]) assert.equal($(id).autocomplete, "current-password");
  for (const input of document.querySelectorAll("input")) {
    assert.ok(input.labels.length === 1, `${input.id || input.name} sem rótulo`);
  }
  // Sem JavaScript, o navegador não coloca a senha no endereço.
  for (const id of ["sign-in", "confirm-form"]) assert.equal($(id).getAttribute("method"), "post");
});

test.describe("a cada vez", () => {
  // Cada teste começa fora, com a página como ficaria depois de recarregar.
  beforeEach(async () => {
    routes.set("GET /sessao", NOBODY);
    $("retry-session").click();
    await settle();
    assert.equal(visible(), "sign-in");
    calls.length = 0;
  });

  test("senha recusada: explica, limpa a senha, mantém o e-mail e devolve o foco", async () => {
    routes.set("POST /sessao", refused(401, "senha_recusada", "E-mail ou senha incorretos."));
    $("email").value = "ana@demo.example";
    $("password").value = SECRET;
    await submit("sign-in");
    assert.equal($("sign-in-error").textContent, "E-mail ou senha incorretos.");
    assert.deepEqual([$("password").value, $("email").value], ["", "ana@demo.example"]);
    assert.equal(document.activeElement.id, "password");
    assert.deepEqual(calls.map(({ route }) => route), ["POST /sessao"]);
    await submit("sign-in"); // com o campo vazio, nada é enviado
    assert.equal(calls.length, 1);
  });

  test("durante a entrada o botão avisa e não envia de novo", async () => {
    const answer = deferred();
    routes.set("POST /sessao", answer.promise);
    $("password").value = SECRET;
    await submit("sign-in");
    assert.deepEqual([$("enter").textContent, $("enter").disabled], ["Entrando…", true]);
    assert.equal($("sign-in").getAttribute("aria-busy"), "true");
    await submit("sign-in");
    assert.equal(calls.length, 1);
    answer.resolve(refused(503, "ocupado", "Servidor ocupado."));
    await settle();
    assert.deepEqual([$("enter").textContent, $("enter").disabled], ["Entrar", false]);
  });

  test("a espera segura o botão até o fim, sem nova tentativa sozinha", async () => {
    routes.set("POST /sessao", refused(429, "aguardar", "Muitas tentativas.", 1));
    $("password").value = SECRET;
    await submit("sign-in");
    assert.deepEqual([$("enter").textContent, $("enter").disabled], ["Entrar em 1 s", true]);
    $("password").value = SECRET;
    await submit("sign-in"); // nem com a tecla Enter
    assert.equal(calls.length, 1);
    await enabled($("enter"));
    assert.deepEqual([$("enter").textContent, $("enter").disabled], ["Entrar", false]);
    assert.equal(calls.length, 1);
  });

  test("entrar mostra quem é e a empresa, sem interpretar os nomes como HTML", async () => {
    await enter();
    assert.equal(visible(), "chat");
    assert.equal(document.activeElement.id, "chat-title");
    assert.deepEqual([$("account-name").textContent, $("account-company").textContent], ["Ana", HOSTILE]);
    assert.deepEqual([$("account-email").textContent, $("account-role").textContent], ["ana@demo.example", "Proprietário"]);
    assert.equal($("account-units").textContent, "Todas as unidades");
    assert.equal(document.querySelectorAll("img").length, 0);
    assert.equal($("password").value, "");
    assert.doesNotMatch(document.documentElement.outerHTML, new RegExp(SECRET));
    assert.equal($("connection-text").textContent, "Bling conectado");
    assert.equal(window.localStorage.length + window.sessionStorage.length + document.cookie.length, 0);
  });

  test("e-mail por confirmar: explica, pede o link e segura o botão pelo tempo pedido", async () => {
    const proving = { etapa: "email", nome: null, email: HOSTILE, empresa: null, empresas: [], impedimento: null, envio: null };
    await enter(proving);
    assert.deepEqual([visible(), document.activeElement.id], ["email-proof", "email-proof-title"]);
    assert.equal($("email-proof-address").textContent, HOSTILE);
    assert.equal(document.querySelectorAll("img").length, 0);
    assert.deepEqual([$("account-name").textContent, $("account-role").textContent], [HOSTILE, "Entrada incompleta"]);
    assert.deepEqual([$("leave").disabled, $("leave-everywhere").hidden, $("email-proof-use").hidden], [false, true, true]);
    for (const [envio, shown] of [["waiting", /em instantes/], ["sent", /foi enviada/], ["failed", /não pôde/], ["unknown", /Não sabemos/]]) {
      routes.set("POST /sessao/email/envio", { resultado: "pedido" });
      routes.set("GET /sessao", { ...proving, envio });
      await click("email-proof-send");
      assert.match($("email-proof-text").textContent, shown);
      assert.equal($("email-proof-send").textContent, "Enviar outro link");
    }
    routes.set("POST /sessao/email/envio", refused(429, "aguardar", "Espere um pouco.", 9));
    await click("email-proof-send");
    assert.equal($("email-proof-error").textContent, "Espere um pouco.");
    assert.deepEqual([$("email-proof-send").disabled, $("email-proof-send").textContent], [true, "Enviar outro link em 9 s"]);
  });

  test("mostrar a senha vale só para esta tentativa", async () => {
    const { mostrar } = $("sign-in").elements;
    mostrar.click();
    assert.equal($("password").type, "text");
    mostrar.click();
    assert.equal($("password").type, "password");
    mostrar.click();
    await enter();
    assert.deepEqual([$("password").type, mostrar.checked], ["password", false]);
  });

  test("escolher a empresa, e trocar depois pelo menu", async () => {
    await enter(CHOOSING);
    assert.equal(visible(), "company");
    assert.equal(document.activeElement.id, "company-title");
    const options = () => [...$("company-list").querySelectorAll("button")];
    assert.deepEqual(options().map((node) => node.textContent), [`${HOSTILE}Proprietário`, "Loja BVendedor"]);
    routes.set("POST /sessao/empresa", { etapa: "pronta" });
    routes.set("GET /sessao", ANA);
    options()[0].click();
    await settle();
    assert.equal(visible(), "chat");
    await ask();

    await click("switch-company");
    assert.equal(visible(), "company");
    assert.deepEqual(options().map((node) => node.disabled), [true, false]); // já está na primeira
    await click("company-back");
    assert.equal(visible(), "chat");
    await click("switch-company");
    routes.set("GET /sessao", { ...ANA, empresa: B, pode: ["chat"], impedimento: "Só o proprietário consulta os pedidos." });
    options()[1].click();
    await settle();
    assert.equal(visible(), "blocked");
    assert.equal($("blocked-text").textContent, "Só o proprietário consulta os pedidos.");
    assert.equal($("results").textContent, ""); // os pedidos da outra empresa saíram da página
    assert.deepEqual(calls.filter(({ route }) => route === "POST /sessao/empresa").map(({ body }) => body.empresa), ["a", "b"]);
  });

  test("a conferência automática e uma recusa não tiram o foco da empresa escolhida", async () => {
    await enter(CHOOSING);
    const second = () => $("company-list").querySelectorAll("button")[1];
    const focused = () => document.activeElement === second();
    const node = second();
    node.focus();
    document.dispatchEvent(new window.Event("visibilitychange"));
    await settle();
    // O mesmo botão, e não uma cópia: refazê-lo no meio de um clique perderia o clique.
    assert.deepEqual([focused(), second() === node], [true, true]);

    const answer = deferred();
    routes.set("POST /sessao/empresa", answer.promise);
    second().click();
    await settle();
    assert.deepEqual([focused(), $("company-list").getAttribute("aria-busy")], [true, "true"]);
    second().click(); // o segundo clique não envia de novo
    answer.resolve(refused(403, "sem_permissao", "Você não tem acesso a esta empresa."));
    await settle();
    assert.equal(calls.filter(({ route }) => route === "POST /sessao/empresa").length, 1);
    assert.deepEqual([focused(), $("company-list").getAttribute("aria-busy")], [true, "false"]);
    assert.match($("company-error").textContent, /não tem acesso/);

    routes.set("GET /sessao", { ...CHOOSING, empresas: [{ ...A, nome: "Nova" }, B] }); // a lista mudou de verdade
    document.dispatchEvent(new window.Event("visibilitychange"));
    await settle();
    assert.deepEqual([focused(), $("company-list").textContent.includes("Nova")], [true, true]);
  });

  test("os dados de uma empresa não passam para outra em que a pessoa também consulta pedidos", async () => {
    await enter();
    await ask();
    await click("switch-company");
    routes.set("POST /sessao/empresa", { etapa: "pronta" });
    routes.set("GET /sessao", { ...ANA, empresa: B });
    $("company-list").querySelectorAll("button")[1].click();
    await settle();
    assert.equal(visible(), "chat");
    assert.equal($("results").textContent + $("answer").textContent + $("question").value, "");
  });

  test("quem não pode consultar pedidos nem chega a pedi-los", async () => {
    await enter({ ...ANA, unidades: ["Norte", "Sul"], pode: ["chat"], impedimento: "Só o proprietário consulta os pedidos." });
    assert.equal(visible(), "blocked");
    for (const place of ["blocked-units", "account-units"]) assert.equal($(place).textContent, "Suas unidades: Norte, Sul");
    assert.deepEqual(calls.map(({ route }) => route), ["POST /sessao", "GET /sessao", "POST /sessao/computador"]);
  });

  test("a tela oferece só o que o servidor diz que a pessoa pode", async () => {
    await enter({ ...ANA, pode: ["bling", "pedidos", "chat"] });
    await ask();
    assert.deepEqual([visible(), $("connection").hidden, $("example-total").hidden], ["chat", false, true]);
    assert.match($("results").textContent, /Pedidos de/);
    assert.doesNotMatch($("results").textContent, /Calcular total/);

    // O perfil mudou com os pedidos na tela: eles saem, e o que passou a ser permitido aparece.
    routes.set("GET /sessao", ANA);
    document.dispatchEvent(new window.Event("visibilitychange"));
    await settle();
    assert.deepEqual([$("results").textContent, $("example-total").hidden], ["", false]);
    routes.set("GET /sessao", { ...ANA, pode: ["chat"], impedimento: "Seu perfil consulta só as suas unidades." });
    document.dispatchEvent(new window.Event("visibilitychange"));
    await settle();
    assert.deepEqual([visible(), $("connection").hidden], ["blocked", true]);
  });

  test("quem não está em nenhuma empresa sabe o que fazer e consegue sair", async () => {
    await enter({ ...CHOOSING, empresas: [] });
    assert.match($("company-title").textContent, /não está em uma empresa/);
    assert.equal($("account-role").textContent, "Sem empresa");
    assert.equal($("company-none").hidden, false);
    assert.deepEqual([$("account").hidden, $("switch-company").hidden], [false, true]);
    routes.set("POST /sessao/saida", { resultado: "encerrada" });
    await click("leave");
    assert.equal(visible(), "sign-in");
  });

  test("a confirmação da senha abre, explica o erro, pode ser cancelada e termina a troca", async () => {
    await enter(CHOOSING);
    routes.set("POST /sessao/empresa", refused(403, "confirmar_senha", "Confirme sua senha para continuar."));
    const choose = async () => {
      $("company-list").querySelectorAll("button")[1].click();
      await settle();
    };
    await choose();
    assert.deepEqual([$("confirm").open, $("confirm-text").textContent], [true, "Confirme sua senha para continuar."]);
    assert.equal(document.activeElement.id, "confirm-password");
    routes.set("POST /sessao/confirmacao", refused(403, "senha_recusada", "Senha incorreta."));
    $("confirm-password").value = SECRET;
    await submit("confirm-form");
    assert.deepEqual([$("confirm-error").textContent, $("confirm-password").value], ["Senha incorreta.", ""]);
    $("confirm-password").value = SECRET;
    await click("confirm-cancel");
    assert.deepEqual([$("confirm").open, $("confirm-password").value, visible()], [false, "", "company"]);

    await choose();
    assert.equal($("confirm-error").textContent, "");
    $("confirm").close(); // a tecla Escape
    await settle();
    await choose();
    assert.equal($("confirm").open, true);
    routes.set("POST /sessao/confirmacao", { etapa: "pronta" });
    routes.set("GET /sessao", ANA);
    $("confirm-password").value = SECRET;
    await submit("confirm-form");
    assert.deepEqual([$("confirm").open, visible()], [false, "chat"]);
  });

  test("durante a confirmação, Escape não fecha a janela", async () => {
    await enter(CHOOSING);
    routes.set("POST /sessao/empresa", refused(403, "confirmar_senha"));
    $("company-list").querySelector("button").click();
    await settle();
    const pressEscape = () => {
      const event = new window.Event("cancel", { cancelable: true });
      $("confirm").dispatchEvent(event);
      return event.defaultPrevented;
    };
    assert.equal(pressEscape(), false);
    const answer = deferred();
    routes.set("POST /sessao/confirmacao", answer.promise);
    $("confirm-password").value = SECRET;
    await submit("confirm-form");
    assert.equal(pressEscape(), true);
    answer.resolve({ etapa: "pronta" });
    await settle();
    assert.equal($("confirm").open, false);
  });

  test("sair tira os dados na hora e só diz que saiu depois da resposta", async () => {
    await enter();
    await ask();
    const answer = deferred();
    routes.set("POST /sessao/saida", answer.promise);
    $("account").open = true;
    await click("leave");
    assert.deepEqual([visible(), $("leaving-title").textContent, $("notice").textContent], ["leaving", "Saindo…", ""]);
    assertNoData();
    answer.resolve({ resultado: "encerrada" });
    await settle();
    assert.deepEqual([visible(), $("notice").textContent], ["sign-in", "Você saiu."]);
    assert.equal(document.activeElement.id, "sign-in-title");
    // Nem escondido: o próximo a usar o computador não descobre quem saiu, nem de qual empresa.
    const kept = ["name", "initials", "role", "company", "email", "units"].map((id) => $(`account-${id}`).textContent);
    assert.deepEqual([...kept, $("chat-title").textContent, $("email").value], ["", "", "", "", "", "", "Olá!", ""]);
  });

  test("uma saída sem confirmação avisa, permite repetir ou continuar", async () => {
    await enter();
    routes.set("POST /sessao/saida", refused(503, undefined, "O banco não respondeu."));
    await click("leave");
    assert.deepEqual([$("leaving-title").textContent, $("leaving-text").textContent], ["Sua saída não foi confirmada", "O banco não respondeu."]);
    assert.equal($("leaving-options").hidden, false);
    assertNoData();
    await click("stay");
    assert.equal(visible(), "chat");
    await click("leave");
    routes.set("POST /sessao/saida", { resultado: "encerrada" });
    await click("leave-again");
    assert.equal(visible(), "sign-in");
  });

  test("sair de todos os aparelhos informa quantos", async () => {
    await enter();
    routes.set("POST /sessao/saida-geral", { encerradas: 2 });
    await click("leave-everywhere");
    assert.equal(visible(), "sign-in");
    assert.match($("notice").textContent, /Sessões encerradas: 2/);
  });

  test("a sessão que vence durante uma consulta tira os dados e pede para entrar", async () => {
    await enter();
    await ask();
    routes.set("GET /pedidos/vendas/1", refused(401, "sessao_vencida"));
    routes.set("GET /sessao", refused(401, "sessao_vencida"));
    // Com a janela do detalhe aberta, o resto da página não recebe o foco: ela precisa fechar antes.
    let closedFirst;
    $("sign-in-title").addEventListener("focus", () => { closedFirst = !$("detail").open; }, { once: true });
    [...document.querySelectorAll("#results button")].find((node) => node.textContent === "Ver detalhe").click();
    assert.equal($("detail").open, true);
    await settle();
    assert.equal(visible(), "sign-in");
    assert.deepEqual([closedFirst, document.activeElement.id], [true, "sign-in-title"]);
    assert.match($("notice").textContent, /terminou por tempo/);
    assertNoData();
    assert.equal($("detail").open, false);
  });

  test("o perfil que muda durante o uso perde a tela de pedidos", async () => {
    await enter();
    await ask();
    routes.set("POST /chat", refused(403, "sem_permissao"));
    routes.set("GET /sessao", { ...ANA, empresa: { ...A, perfil: "manager" }, pode: ["chat"], impedimento: "Só o proprietário." });
    $("question").value = "outra";
    await submit("question-form");
    assert.equal(visible(), "blocked");
    assert.equal($("results").textContent, "");
  });

  test("a página guardada pelo navegador vai sem dados e pergunta ao voltar", async () => {
    await enter();
    await ask();
    window.dispatchEvent(new window.Event("pagehide"));
    assert.equal(visible(), "checking");
    assertNoData();
    routes.set("GET /sessao", refused(401, "sessao_encerrada"));
    window.dispatchEvent(Object.assign(new window.Event("pageshow"), { persisted: true }));
    await settle();
    assert.equal(visible(), "sign-in");
  });

  test("voltar à aba confere a sessão; uma queda avisa sem apagar na hora", async () => {
    await enter();
    await ask();
    routes.set("GET /sessao", "offline");
    document.dispatchEvent(new window.Event("visibilitychange"));
    await settle();
    assert.equal(visible(), "chat");
    assert.match($("notice").textContent, /Não foi possível confirmar sua sessão/);
    routes.set("GET /sessao", ANA);
    document.dispatchEvent(new window.Event("visibilitychange"));
    await settle();
    assert.equal($("notice").textContent, "");
    assert.match($("results").textContent, /4321/);
  });

  test("banco fora do ar ao abrir: explica e tenta de novo", async () => {
    routes.set("GET /sessao", refused(503, undefined, "O banco não respondeu."));
    await click("retry-session");
    assert.deepEqual([visible(), $("unavailable-text").textContent], ["unavailable", "O banco não respondeu."]);
    routes.set("GET /sessao", NOBODY);
    await click("retry-session");
    assert.equal(visible(), "sign-in");
  });

  test("o menu fecha com Escape, devolvendo o foco, e com um clique fora", async () => {
    await enter();
    const key = (name) => document.dispatchEvent(new window.KeyboardEvent("keydown", { key: name }));
    $("account").open = true;
    key("Tab");
    assert.equal($("account").open, true);
    key("Escape");
    assert.equal($("account").open, false);
    assert.equal(document.activeElement.tagName, "SUMMARY");
    $("account").open = true;
    $("account-email").click();
    assert.equal($("account").open, true);
    $("question").click();
    assert.equal($("account").open, false);
  });
});
