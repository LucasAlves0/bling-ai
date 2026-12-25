// A navegação na página real: lateral, áreas por permissão, campo da pergunta e consulta direta.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

const A = { id: "a", nome: "Loja A", perfil: "owner" };
const B = { id: "b", nome: "Loja B", perfil: "admin" };
const ALL = ["bling", "pedidos", "faturamento", "chat", "pessoas", "unidades", "auditoria"];
const ANA = { etapa: "pronta", nome: "Ana Maria", email: "ana@demo.example", empresa: A, empresas: [A, B], pode: ALL, impedimento: null, unidades: [] };
const PAGE = {
  data_inicial: "2026-12-01", data_final: "2026-12-07", pagina: 1, limite: 2, quantidade: 1,
  tem_mais: true, proxima_pagina: 2, pedidos: [{ id: 1, numero: 4321, data: "2026-12-02", total: 10, situacao: { id: 9 } }],
};
const TOTAL = {
  data_inicial: "2026-12-01", data_final: "2026-12-07", completo: true, motivo_incompleto: null, precisa_reconectar: false,
  quantidade: 1, valor: "10.00", pedidos_consultados: 1,
  criterios: { situacoes: ["Atendido"], data: "Data do pedido", valor: "Campo total", lojas: "Todas" },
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
// O jsdom não mede telas. Este objeto faz o papel da consulta de largura, e o teste escolhe a resposta.
const width = Object.assign(new window.EventTarget(), { matches: false });
window.matchMedia = () => width;
function resize(narrow) {
  width.matches = narrow;
  width.dispatchEvent(new window.Event("change"));
}

const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  const route = `${method} ${path.split("?")[0]}`;
  calls.push({ route, path, body: body && JSON.parse(body) });
  const reply = await routes.get(route);
  if (reply === undefined) throw new TypeError(`sem resposta: ${route}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
};
function defaults() {
  routes.clear();
  routes.set("GET /sessao", ANA);
  routes.set("GET /auth/bling/status", { status: "succeeded", error: null });
  routes.set("GET /pedidos/vendas/situacoes", { situacoes: [{ id: 9, nome: "Atendido" }] });
  routes.set("GET /equipe/pessoas", { pessoas: [], total: 0, pagina: 1, por_pagina: 20 });
  routes.set("GET /equipe/unidades", { unidades: [] });
  routes.set("POST /chat", { resposta: "Resposta fictícia", consulta: PAGE, total: null });
  routes.set("GET /pedidos/vendas", PAGE);
  routes.set("GET /pedidos/vendas/total", TOTAL);
  routes.set("GET /pedidos/vendas/1", { ...PAGE.pedidos[0], itens: [] });
}
defaults();

Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const asked = (route) => calls.filter((call) => call.route === route);
const inside = (id, label) => [...$(id).querySelectorAll("button")].find((node) => node.textContent === label);
async function click(target) {
  (typeof target === "string" ? $(target) : target).click();
  await settle();
}
function press(node, key, more = {}) {
  const event = new window.KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...more });
  node.dispatchEvent(event);
  return event;
}
async function see(view) {
  routes.set("GET /sessao", view);
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
await settle();
const opened = { chat: $("chat").hidden, empty: $("chat").dataset.empty, title: $("chat-title").textContent, company: $("account-company").textContent };

test.describe("navegação", () => {
  beforeEach(async () => {
    defaults();
    resize(false);
    await see({ ...ANA, empresa: B }); // passar por outra empresa limpa o que o teste anterior deixou
    await see(ANA);
    if ($("sidebar").hidden) await click("open-sidebar");
    calls.length = 0;
  });

  test("a página abre no chat, com a pessoa, a empresa e o alcance dela", () => {
    assert.deepEqual(opened, { chat: false, empty: "true", title: "Olá, Ana!", company: "Loja A" });
    assert.equal($("account-units").textContent, "Todas as unidades");
    assert.equal($("account-initials").textContent, "AM");
    assert.equal($("sidebar").contains($("account")), true);
  });

  test("cada perfil vê só as áreas que o servidor permite", async () => {
    const shown = () => ["chat", "sales", "team"].filter((area) => !$(`area-${area}`).hidden);
    assert.deepEqual(shown(), ["chat", "sales", "team"]);
    await see({ ...ANA, pode: ["pedidos", "chat"] });
    assert.deepEqual(shown(), ["chat", "sales"]);
    await see({ ...ANA, empresa: { ...A, perfil: "seller" }, pode: ["chat"], unidades: ["Centro"], impedimento: "Sem pedidos." });
    assert.deepEqual([shown(), $("areas").hidden, $("new-question").hidden, $("blocked").hidden], [[], true, true, false]);
    assert.equal($("account-units").textContent, "Sua unidade: Centro");
  });

  test("a área aberta é marcada, e o foco vai para o título dela", async () => {
    await click("area-sales");
    assert.deepEqual([$("sales").hidden, $("chat").hidden, document.activeElement.id], [false, true, "sales-title"]);
    assert.deepEqual(["chat", "sales"].map((area) => $(`area-${area}`).getAttribute("aria-current")), [null, "page"]);
  });

  test("em uma tela larga, a lateral recolhe e volta, com o foco no botão certo", async () => {
    await click("close-sidebar");
    assert.deepEqual([$("sidebar").hidden, $("open-sidebar").hidden, $("page").inert, document.activeElement.id], [true, false, false, "open-sidebar"]);
    await click("open-sidebar");
    assert.deepEqual([$("sidebar").hidden, $("open-sidebar").hidden, document.activeElement.id], [false, true, "close-sidebar"]);
  });

  test("em uma tela estreita, ela abre por cima e prende o foco até fechar", async () => {
    resize(true);
    assert.deepEqual([$("sidebar").hidden, $("open-sidebar").getAttribute("aria-expanded")], [true, "false"]);
    for (const leave of [
      () => press(document.body, "Escape"),
      () => $("veil").click(),
      () => $("close-sidebar").click(),
    ]) {
      await click("open-sidebar");
      assert.deepEqual([$("sidebar").hidden, $("page").inert, $("veil").hidden, document.activeElement.id], [false, true, false, "close-sidebar"]);
      leave();
      assert.deepEqual([$("sidebar").hidden, $("page").inert, $("veil").hidden, document.activeElement.id], [true, false, true, "open-sidebar"]);
    }
    await click("open-sidebar");
    await click("area-sales");
    assert.deepEqual([$("sidebar").hidden, $("page").inert, document.activeElement.id], [true, false, "sales-title"]);
  });

  test("com o menu da conta aberto na lateral, o primeiro Escape fecha só o menu", async () => {
    resize(true);
    await click("open-sidebar");
    $("account").open = true;
    press(document.body, "Escape");
    assert.deepEqual([$("account").open, $("sidebar").hidden], [false, false]);
    press(document.body, "Escape");
    assert.equal($("sidebar").hidden, true);
  });

  test("Enter envia; com Shift ou durante a composição de um caractere, não", async () => {
    $("question").value = "pergunta";
    assert.equal(press($("question"), "Enter", { shiftKey: true }).defaultPrevented, false);
    assert.equal(press($("question"), "Enter", { isComposing: true }).defaultPrevented, false);
    await settle();
    assert.equal(asked("POST /chat").length, 0);
    press($("question"), "Enter");
    press($("question"), "Enter");
    $("ask").click();
    await settle();
    assert.equal(asked("POST /chat").length, 1);
    assert.deepEqual([$("asked").textContent, $("question").value, $("chat").dataset.empty], ["pergunta", "", "false"]);
  });

  test("só espaços não viram uma pergunta, e o limite aparece antes de chegar", async () => {
    $("question").value = "   \n ";
    press($("question"), "Enter");
    await settle();
    assert.equal(asked("POST /chat").length, 0);
    const type = (length) => {
      $("question").value = "a".repeat(length);
      $("question").dispatchEvent(new window.Event("input"));
      return $("question-left").hidden || $("question-left").textContent;
    };
    assert.deepEqual([type(899), type(990), type(1000)], [true, "Restam 10 caracteres.", "Limite de 1.000 caracteres atingido."]);
  });

  test("em uma falha, a pergunta continua no campo; a página não tenta de novo", async () => {
    routes.set("POST /chat", { httpStatus: 503, detail: "Fora do ar." });
    $("question").value = "pergunta";
    press($("question"), "Enter");
    await settle();
    assert.deepEqual([$("question").value, $("asked").textContent, $("error").textContent], ["pergunta", "pergunta", "Fora do ar."]);
    assert.equal(asked("POST /chat").length, 1);
  });

  test("nova pergunta limpa a resposta, volta ao chat e guarda o que estava sendo escrito", async () => {
    $("question").value = "pergunta";
    press($("question"), "Enter");
    await settle();
    $("question").value = "rascunho";
    await click("area-sales");
    await click("new-question");
    assert.deepEqual([$("chat").hidden, $("chat").dataset.empty, $("results").textContent], [false, "true", ""]);
    assert.deepEqual([$("question").value, document.activeElement.id], ["rascunho", "question"]);
  });

  test("a consulta direta não passa pelo modelo e não se mistura com o chat", async () => {
    await click("area-sales");
    assert.match($("period-start").value, /^\d{4}-\d{2}-\d{2}$/);
    $("period-start").value = "2026-12-01";
    $("period-end").value = "2026-12-07";
    await click("list-orders");
    assert.match($("listing-results").textContent, /4321/);
    assert.match(asked("GET /pedidos/vendas")[0].path, /data_inicial=2026-12-01&data_final=2026-12-07$/);
    await click("period-total");
    assert.match($("listing-results").textContent, /Total do período.*4321/s);
    routes.set("GET /pedidos/vendas", { ...PAGE, pagina: 2, proxima_pagina: null });
    await click(inside("listing-results", "Próxima página"));
    assert.equal(document.activeElement.id, "listing-page-title");
    assert.match($("listing-done").textContent, /^Página 2, com 1 pedido\. Total do período: R\$\s10,00\.$/);
    assert.equal(document.title, "Vendas · Teseu");
    assert.deepEqual([$("results").textContent, asked("POST /chat").length], ["", 0]);
  });

  test("a situação escolhida vai na consulta direta, e continua escolhida depois", async () => {
    await click("area-sales");
    const options = [...$("period-status").options].map(({ value }) => value);
    assert.deepEqual(options.slice(0, 3), ["", "incluidas", "abertas"]);
    routes.set("GET /pedidos/vendas", { ...PAGE, pedidos: [], quantidade: 0, situacoes: [77], proxima_pagina: null, aviso: "Pode estar incompleta." });
    $("period-status").value = options[3];
    await click("list-orders");
    assert.match(asked("GET /pedidos/vendas").at(-1).path, new RegExp(`&situacoes=${options[3]}$`));
    assert.match($("listing-results").textContent, /Só Nome indisponível \(ID 77\).*Pode estar incompleta\./);
    assert.equal($("period-status").value, options[3]);
    $("period-status").value = "abertas";
    await click("list-orders");
    assert.match(asked("GET /pedidos/vendas").at(-1).path, /&grupo=abertas$/);
  });

  test("comparar sugere os dias logo antes e mostra o que não dá para afirmar", async () => {
    await click("area-sales");
    $("period-start").value = "2026-12-01";
    $("period-end").value = "2026-12-07";
    $("period-end").dispatchEvent(new window.Event("change"));
    assert.deepEqual([$("base-start").value, $("base-end").value], ["2026-11-24", "2026-11-30"]);
    const base = { ...TOTAL, data_inicial: "2026-11-24", data_final: "2026-11-30", completo: false, motivo_incompleto: "A página 2 falhou.", ticket_medio: null };
    const answer = { atual: { ...TOTAL, ticket_medio: "5.00" }, base, diferenca_valor: null, diferenca_quantidade: null, variacao_percentual: null, motivo: "Um dos períodos não foi somado.", aviso: null };
    routes.set("GET /pedidos/vendas/comparacao", answer);
    const submit = () => $("comparison-form").dispatchEvent(new window.Event("submit", { cancelable: true }));
    submit();
    await settle();
    assert.match(asked("GET /pedidos/vendas/comparacao")[0].path, /data_inicial=2026-12-01&data_final=2026-12-07&base_inicial=2026-11-24&base_final=2026-11-30$/);
    assert.match($("listing-results").textContent, /Comparação incompleta.*A página 2 falhou\..*Só com o total completo/);
    assert.equal(document.activeElement.id, "listing-comparison-title");
    routes.set("GET /pedidos/vendas/comparacao", { ...answer, base: { ...base, completo: true }, diferenca_valor: "50.30", variacao_percentual: "50.3", motivo: null, aviso: "Dias em comum." });
    submit();
    await settle();
    assert.match($("listing-results").textContent, /Comparação de períodos\+R\$\s50,30\+50,3% sobre.*Dias em comum\..*Sem pedidos/);
  });

  test("os atalhos de período só existem depois que a empresa os define", async () => {
    assert.equal($("period-shortcuts").hidden, true);
    routes.set("GET /pedidos/vendas/periodos", { fuso: "America/Sao_Paulo", periodos: [{ nome: "mes", data_inicial: "2026-12-01", data_final: "2026-12-24" }] });
    await see({ ...ANA, empresa: B });
    await see(ANA);
    calls.length = 0;
    await click("area-sales");
    assert.equal($("period-shortcuts").hidden, false);
    $("period-status").value = "";
    await click($("period-shortcuts").querySelector("[data-period=mes]"));
    assert.deepEqual([$("period-start").value, $("period-end").value], ["2026-12-01", "2026-12-24"]);
    assert.match(asked("GET /pedidos/vendas").at(-1).path, /data_inicial=2026-12-01&data_final=2026-12-24$/);
    await click($("period-shortcuts").querySelector("[data-period=hoje]"));
    assert.equal(asked("GET /pedidos/vendas").length, 1);
  });

  test("o total de outro período não aparece junto dos pedidos do anterior", async () => {
    await click("area-sales");
    $("period-start").value = "2026-12-01";
    $("period-end").value = "2026-12-07";
    await click("list-orders");
    $("period-end").value = "2026-12-06";
    await click("period-total");
    assert.doesNotMatch($("listing-results").textContent, /4321/);
    assert.match($("listing-results").textContent, /Total do período/);
  });

  test("um período ao contrário não chega ao servidor", async () => {
    await click("area-sales");
    $("period-start").value = "2026-12-07";
    $("period-end").value = "2026-12-01";
    $("period-end").dispatchEvent(new window.Event("input"));
    await click("list-orders");
    await click("period-total");
    assert.equal(calls.filter(({ path }) => path.includes("data_inicial")).length, 0);
    $("period-end").value = "2026-12-08";
    $("period-end").dispatchEvent(new window.Event("input"));
  });

  test("abrir e fechar um pedido não refaz a tabela: o botão que o abriu continua lá", async () => {
    await click("area-sales");
    await click("list-orders");
    const opener = inside("listing-results", "Ver detalhe");
    await click(opener);
    await click("detail-close");
    assert.equal(opener.isConnected, true);
  });

  test("trocar de empresa durante uma resposta: a nova começa vazia, e a resposta atrasada some", async () => {
    let answer;
    routes.set("POST /chat", new Promise((resolve) => { answer = resolve; }));
    $("question").value = "pergunta da loja A";
    press($("question"), "Enter");
    await see({ ...ANA, empresa: B });
    answer({ resposta: "Dados da loja A", consulta: PAGE, total: null });
    await settle();
    assert.equal($("question").value + $("asked").textContent + $("answer").textContent + $("results").textContent, "");
    assert.doesNotMatch(document.body.textContent, /Dados da loja A|pergunta da loja A/);
    // Conferir de novo a mesma empresa não mexe no que está na tela.
    $("question").value = "rascunho em B";
    await see({ ...ANA, empresa: B });
    assert.equal($("question").value, "rascunho em B");
  });

  test("nenhum destino que ainda não existe aparece na navegação", () => {
    assert.doesNotMatch($("sidebar").textContent, /biblioteca|alerta|histórico|fixad|recente|anexo|estoque/i);
  });

  test("com o assistente ativado, as conversas tomam o lugar do chat", async () => {
    routes.set("GET /conversas", { fixadas: [], recentes: [], proximo: null });
    await see({ ...ANA, pode: [...ALL, "conversas"] });
    assert.deepEqual([$("area-talks").hidden, $("area-chat").hidden], [false, true]);
    await click("new-question");
    assert.deepEqual([$("talks").hidden, $("chat").hidden, document.activeElement.id], [false, true, "talk-question"]);
    assert.equal(asked("GET /conversas").length, 1);
    $("talk-question").value = "rascunho";
    // A memória só aparece junto com as conversas, e só é lida quando a pessoa a abre.
    routes.set("GET /memoria", { ativa: true, itens: [], maximo: 30 });
    assert.deepEqual([$("settings-memory").hidden, asked("GET /memoria").length], [false, 0]);
    await click("open-settings");
    await click("settings-memory");
    assert.deepEqual([$("memory").hidden, $("memory-on").checked, asked("GET /memoria").length], [false, true, 1]);
    await click("settings-close");
    // Quem só tem o chat, como um vendedor, também conversa. Em outra empresa, a tela começa vazia.
    await see({ ...ANA, empresa: { ...B, perfil: "seller" }, pode: ["chat", "conversas"] });
    assert.deepEqual([$("talks").hidden, $("talk-question").value], [false, ""]);
    await see(ANA);
    assert.deepEqual([$("area-talks").hidden, $("area-chat").hidden, $("talks").hidden], [true, false, true]);
    assert.equal($("settings-memory").hidden, true);
  });

  // Por último: daqui em diante não há mais ninguém dentro.
  test("quem sai com a lateral aberta não deixa a página presa", async () => {
    resize(true);
    await click("open-sidebar");
    await see({ httpStatus: 401, motivo: "sessao_encerrada", detail: "x" });
    assert.deepEqual([$("sidebar").hidden, $("page").inert, $("sign-in").hidden], [true, false, false]);
    assert.equal($("top-account").contains($("account")), true);
  });
});
