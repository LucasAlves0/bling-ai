// A seção do assistente na administração, na página real, com a API simulada e sem rede.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, describe, test } from "node:test";

import { JSDOM } from "jsdom";

const HOSTILE = "<img src=x onerror=alert(1)>";
const model = (id, nome, more = {}) => ({ id, nome, provedor: "um", simulado: false, le_imagens: true, aprovado: false, instalado: true, ...more });
const LIMITS = { por_pergunta: "0.05", pessoa_por_dia: "0.5", empresa_por_dia: "1", empresa_por_mes: "10", perguntas_por_minuto: 20 };
const used = (more = {}) => ({ nome: null, chamadas: 0, recusadas: 0, sem_contagem: 0, contagem_invalida: 0, acima_da_reserva: 0, estimado: "0", reservado: "0", tokens_entrada: 0, tokens_saida: 0, ...more });
const usage = (more = {}) => ({ dia: used(), mes: used(), modelos: [], pessoas: [], limites: LIMITS, ...more });
const settings = (more = {}) => ({
  versao: 3, ligado: true, reserva: false, limites: LIMITS,
  modelos: [model("um", "Modelo Um", { aprovado: true }), model("dois", HOSTILE), model("tres", "Modelo Três", { instalado: false })], ...more,
});
const searches = (more = {}) => ({ pesquisas: 0, sem_resposta: 0, repetidas: 0, custo: "0", ...more });
const internet = (more = {}) => ({ versao: 2, instalada: true, modo: "manual", perfis: ["owner", "seller"], pessoa_por_dia: 20, empresa_por_dia: 100, dia: searches(), mes: searches(), ...more });
const A = { id: "a", nome: "Loja A", perfil: "owner" };
const view = (more = {}) => ({
  etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa: A, empresas: [A], impedimento: null,
  pode: ["bling", "pedidos", "faturamento", "chat", "pessoas", "unidades", "auditoria", "regras", "assistente"], recorte: { empresa_toda: true, unidades: [] }, ...more,
});
const refused = (httpStatus, motivo, detail = motivo) => ({ httpStatus, motivo, detail });

const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const { window } = new JSDOM(html, { url: "http://bling-ai.localhost:8000/", pretendToBeVisual: true });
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
  calls.push({ route, body: body && JSON.parse(body) });
  const reply = await routes.get(route);
  if (reply === undefined) throw new TypeError(`sem resposta: ${route}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => (Array.isArray(reply) ? reply : data) };
};
function defaults() {
  routes.clear();
  routes.set("GET /sessao", view());
  routes.set("POST /sessao/computador", { situacao: "unknown", nome: null, conferencia: null, unidade: null, vale_ate: null });
  routes.set("GET /auth/bling/status", { status: "succeeded", error: null });
  routes.set("GET /pedidos/vendas/situacoes", { situacoes: [] });
  routes.set("POST /equipe/pessoas/consulta", { pessoas: [], total: 0, pagina: 1, paginas: 1, concede: { perfis: [], custos: false, curadoria: false } });
  routes.set("GET /equipe/unidades", []);
  routes.set("GET /sessao/abertas", []);
  routes.set("GET /assistente/configuracao", settings());
  routes.set("GET /assistente/consumo", usage());
  routes.set("GET /assistente/pesquisa", internet());
}
defaults();
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const settle = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));
const sent = (route) => calls.filter((call) => call.route === route).map(({ body }) => body);
async function click(target) {
  (typeof target === "string" ? $(target) : target).click();
  await settle();
}
async function submit(id) {
  $(id).dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
}
const recheck = async (reply) => {
  routes.set("GET /sessao", reply);
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
};
const names = () => [...document.querySelectorAll("#assistant-list label")].map((one) => one.textContent.trim());
const row = (index) => $("assistant-list").children[index];
const inRow = (index, label) => [...row(index).querySelectorAll("button")].find((one) => one.textContent === label);

async function openAssistant() {
  await click("area-team");
  await click("show-assistant");
}

describe("configuração do assistente", { concurrency: false }, () => {
  beforeEach(async () => {
    for (const dialog of document.querySelectorAll("dialog")) if (dialog.open) dialog.close();
    await recheck(refused(401, "sem_sessao"));
    defaults();
    calls.length = 0;
    routes.set("POST /sessao", { etapa: "pronta" });
    $("email").value = "ana@demo.example";
    $("password").value = "uma frase de teste";
    await submit("sign-in");
  });

  test("a ordem da tela é a que é gravada, e só os marcados vão", async () => {
    await openAssistant();
    assert.deepEqual(names(), ["Modelo Um", HOSTILE, "Modelo Três"]);
    assert.equal(document.querySelector("#team-assistant img"), null);
    assert.match(row(2).textContent, /ainda não está ligado nesta instalação/);
    assert.equal(inRow(0, "Subir").disabled, true);
    await click(inRow(1, "Subir"));
    assert.deepEqual(names().slice(0, 2), [HOSTILE, "Modelo Um"]);
    assert.ok(row(0).contains(document.activeElement)); // chegou ao topo: o foco continua na mesma linha
    row(0).querySelector("input").click();
    routes.set("POST /assistente/configuracao", { resultado: "feito" });
    await submit("assistant-form");
    assert.deepEqual(sent("POST /assistente/configuracao"), [{ versao: 3, ligado: true, reserva: false, modelos: ["dois", "um"], limites: LIMITS }]);
    assert.match($("team-notice").textContent, /gravada/);
  });

  test("a pesquisa na internet é decidida à parte, com quem e até quanto", async () => {
    routes.set("GET /assistente/pesquisa", internet({ mes: searches({ pesquisas: 3, sem_resposta: 1, custo: "0.02" }) }));
    await openAssistant();
    const form = $("web-form");
    const box = (value) => form.querySelector(`[name="perfis"][value="${value}"]`);
    assert.deepEqual(["owner", "admin", "manager", "seller"].map((one) => box(one).checked), [true, false, false, true]);
    assert.match($("web-usage").textContent, /24 horas: 0 pesquisas\. Últimos 30 dias: 3 pesquisas, 1 sem resposta, US\$ 0,02\./);
    form.elements.pessoa_por_dia.value = "200";
    await submit("web-form");
    assert.match($("web-form-error").textContent, /precisa caber/);
    form.elements.pessoa_por_dia.value = "5";
    box("owner").checked = box("seller").checked = false;
    await submit("web-form");
    assert.match($("web-form-error").textContent, /ao menos um perfil/);
    assert.deepEqual(sent("POST /assistente/pesquisa"), []);
    box("manager").checked = true;
    form.elements.modo.value = "automatic";
    routes.set("POST /assistente/pesquisa", { resultado: "feito" });
    await submit("web-form");
    assert.deepEqual(sent("POST /assistente/pesquisa"), [{ versao: 2, modo: "automatic", perfis: ["manager"], pessoa_por_dia: 5, empresa_por_dia: 100 }]);
  });

  test("sem um buscador no servidor, a pesquisa só pode ficar desligada", async () => {
    routes.set("GET /assistente/pesquisa", internet({ instalada: false, modo: "off" }));
    await openAssistant();
    assert.match($("web-state").textContent, /Falta configurar/);
    assert.deepEqual([...$("web-form").elements.modo.options].map((one) => one.disabled), [false, true, true]);
  });

  test("não liga sem um modelo aprovado", async () => {
    routes.set("GET /assistente/configuracao", settings({ ligado: false, modelos: [model("um", "Modelo Um")] }));
    await openAssistant();
    assert.equal($("assistant-off").hidden, true);
    $("assistant-on").checked = true;
    await submit("assistant-form");
    assert.match($("assistant-form-error").textContent, /Aprove ao menos um/);
    assert.deepEqual(sent("POST /assistente/configuracao"), []);
  });

  test("sem limites não liga, e eles vão todos ou nenhum, em ordem", async () => {
    routes.set("GET /assistente/configuracao", settings({ ligado: false, limites: null }));
    await openAssistant();
    const { elements } = $("assistant-form");
    const says = async (pattern, values) => {
      for (const [name, value] of Object.entries(values)) elements[name].value = value;
      await submit("assistant-form");
      assert.match($("assistant-form-error").textContent, pattern);
      assert.deepEqual(sent("POST /assistente/configuracao"), []);
    };
    $("assistant-on").checked = true;
    await says(/Defina os limites/, {});
    await says(/todos os limites, ou nenhum/, { por_pergunta: "0.05" });
    await says(/caber no seguinte/, { ...LIMITS, pessoa_por_dia: "0.01" });
    elements.pessoa_por_dia.value = "0.5";
    routes.set("POST /assistente/configuracao", { resultado: "feito" });
    await submit("assistant-form");
    assert.deepEqual(sent("POST /assistente/configuracao")[0].limites, LIMITS);
  });

  test("o uso separa o estimado do reservado e do que ficou sem contagem", async () => {
    const some = used({ nome: HOSTILE, chamadas: 3, recusadas: 1, sem_contagem: 2, contagem_invalida: 1, acima_da_reserva: 1, estimado: "0.0123", reservado: "0.0200", tokens_entrada: 1500, tokens_saida: 40 });
    routes.set("GET /assistente/consumo", usage({ dia: some, mes: some, pessoas: [some] }));
    await openAssistant();
    const text = $("assistant-usage").textContent;
    for (const part of ["US$ 0,0123 estimados em 3 chamadas", "até US$ 0,02 reservados", "2 chamadas sem contagem", "1 delas veio com números que não fecham", "1 chamada passou da reserva", "1 recusada pelo provedor, sem custo", "1.500 de entrada", "Limite da empresa: US$ 10,00", HOSTILE]) assert.ok(text.includes(part), part);
    assert.equal(document.querySelector("#assistant-usage img"), null);
  });

  test("desligar agora pede uma confirmação, e não a versão da tela", async () => {
    await openAssistant();
    routes.set("POST /assistente/desligamento", { resultado: "feito" });
    await click("assistant-off");
    assert.deepEqual(sent("POST /assistente/desligamento"), []);
    routes.set("GET /assistente/configuracao", settings({ ligado: false, versao: 4 }));
    await click("team-confirm-send");
    assert.equal(sent("POST /assistente/desligamento").length, 1);
    assert.match($("assistant-state").textContent, /desligado/);
  });

  test("quem não é proprietário não vê a seção", async () => {
    await recheck(view({ pode: ["chat", "pessoas", "auditoria"] }));
    await click("area-team");
    assert.equal($("show-assistant").hidden, true);
  });
});
