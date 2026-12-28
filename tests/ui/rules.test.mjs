// A aba das regras de negócio na página real, com a API simulada e sem rede.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, describe, test } from "node:test";

import { JSDOM } from "jsdom";

import { statusRows } from "../../app/static/rules-view.js";

const HOSTILE = "<img src=x onerror=alert(1)>";
const WHEN = "2026-12-24T12:00:00Z";
const PERIODS = { fuso: "America/Sao_Paulo", semana_comeca_em: "segunda", vai_ate: "hoje", anteriores: null };
const rule = (included, more = {}) => ({
  incluidas: included.map((nome) => ({ nome, id: null })), excluidas: [], canceladas: [], abertas: [], valor: "total", data: "data",
  agrupamento: "consolidado", periodos: null, mais_vendidos_por: null, ...more,
});
const version = (numero, regra, more = {}) => ({
  id: `v${numero}`, numero, regra, publicada_em: WHEN, terminou_em: null, publicada_por: HOSTILE, restaurada_da: null, ...more,
});
const INITIAL = version(0, rule(["Atendido"]), { id: null, publicada_em: null, publicada_por: null });
const DRAFT = { id: "d", regra: rule(["Atendido", "Em aberto"]), versao: WHEN, editado_por: "Ana", restaurada_da: 1 };
const overview = (more = {}) => ({ ativa: INITIAL, rascunho: null, historico: [], pode_alterar: true, ...more });
const CATALOG = [{ id: 9, nome: "Atendido" }, { id: 6, nome: "Em aberto" }, { id: 12, nome: "Cancelado" }];
const total = (valor, quantidade, more = {}) => ({ valor, quantidade, completo: true, motivo_incompleto: null, ...more });
const A = { id: "a", nome: "Loja A", perfil: "owner" };
const view = (more = {}) => ({
  etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa: A, empresas: [A], impedimento: null,
  pode: ["bling", "pedidos", "faturamento", "chat", "pessoas", "unidades", "auditoria", "regras"], recorte: { empresa_toda: true, unidades: [] }, ...more,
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
  routes.set("GET /pedidos/vendas/situacoes", { situacoes: CATALOG });
  routes.set("POST /equipe/pessoas/consulta", { pessoas: [], total: 0, pagina: 1, paginas: 1, concede: { perfis: [], custos: false, curadoria: false } });
  routes.set("GET /equipe/unidades", []);
  routes.set("GET /sessao/abertas", []);
  routes.set("GET /regras", overview());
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
async function recheck(answer) {
  routes.set("GET /sessao", answer);
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
async function openRules(...answers) {
  if (answers.length) routes.set("GET /regras", overview(...answers));
  await click("area-team");
  await click("show-rules");
}
const confirmDialog = () => click("team-confirm-send");
const options = () => [...$("rules-statuses").querySelectorAll("select")].map(({ value }) => value);

describe("regras de negócio", { concurrency: false }, () => {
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

  test("a regra inicial mostra o que ainda não foi definido", async () => {
    await openRules();
    const text = $("rules-active").textContent;
    assert.match(text, /Em vigor: Regra inicial do Teseu/);
    assert.match(text, /Pedidos em abertoAinda não definido/);
    assert.match(text, /este mêsAinda não definido/);
    assert.deepEqual(options(), ["incluidas", "nenhum", "nenhum"]);
    assert.deepEqual([$("rules-publish").hidden, $("rules-simulation-form").hidden, $("rules-empty").hidden], [true, true, false]);
  });

  test("gravar leva o que foi escolhido, e os períodos só valem por inteiro", async () => {
    await openRules();
    routes.set("POST /regras/rascunho", { resultado: "feito" });
    $("rules-status-0").value = "nenhum";
    await submit("rules-form");
    assert.match($("rules-form-error").textContent, /pelo menos uma situação/);
    assert.deepEqual(sent("POST /regras/rascunho"), []);
    $("rules-status-0").value = "incluidas";
    $("rules-status-1").value = "abertas";
    $("rules-status-2").value = "excluidas";
    assert.equal($("rules-zone").disabled, true);
    await click("rules-relative");
    assert.deepEqual([$("rules-relative-row").hidden, $("rules-zone").disabled, $("rules-zone").required], [false, false, true]);
    $("rules-zone").value = PERIODS.fuso;
    $("rules-week").value = "segunda";
    $("rules-end").value = "hoje";
    await submit("rules-form");
    const one = (nome) => [{ nome, id: null }];
    assert.deepEqual(sent("POST /regras/rascunho"), [{
      versao: null, regra: { incluidas: one("Atendido"), excluidas: one("Cancelado"), canceladas: [], abertas: one("Em aberto"), periodos: PERIODS, mais_vendidos_por: null },
    }]);
    // O que a empresa já decidiu volta marcado, e não se perde ao gravar outra coisa.
    await click("rules-relative");
    $("rules-zone").value = PERIODS.fuso;
    $("rules-week").value = "segunda";
    $("rules-end").value = "hoje";
    $("rules-previous").checked = true;
    $("rules-ranking").value = "quantidade";
    await submit("rules-form");
    const { regra } = sent("POST /regras/rascunho").at(-1);
    assert.deepEqual([regra.periodos.anteriores, regra.mais_vendidos_por], ["calendario", "quantidade"]);
    assert.match($("team-notice").textContent, /Rascunho gravado/);
  });

  test("simular, publicar e descartar usam o rascunho que está na tela", async () => {
    const active = version(2, rule(["Atendido"], { periodos: PERIODS }));
    await openRules({ ativa: active, rascunho: DRAFT, historico: [version(1, rule(["Atendido", "Em aberto"]), { terminou_em: WHEN })] });
    assert.match($("rules-draft-state").textContent, /copiado da versão 1/);
    assert.equal($("rules-active").querySelector("img"), null);
    assert.ok($("rules-active").textContent.includes(HOSTILE));
    assert.deepEqual(options(), ["incluidas", "incluidas", "nenhum"]);
    routes.set("POST /regras/rascunho/simulacao", {
      situacoes: [{ id: 9, nome: "Atendido", uso: "entra" }, { id: 12, nome: "Cancelado", uso: "nao_citada" }],
      problemas: [{ nome: "Faturado", problema: "ausente" }], atual: total("10.10", 1),
      rascunho: total("10.30", 2, { completo: false, motivo_incompleto: "A página 2 falhou." }),
    });
    $("rules-simulation-form").elements.de.value = "2026-12-01";
    $("rules-simulation-form").elements.ate.value = "2026-12-07";
    await submit("rules-simulation-form");
    assert.deepEqual(sent("POST /regras/rascunho/simulacao"), [{ data_inicial: "2026-12-01", data_final: "2026-12-07" }]);
    const text = $("rules-simulation").textContent.replace(/\s/g, " ");
    for (const part of ["De 01/12/2026 a 07/12/2026", "“Faturado” não existe na conta", "Comparação incompleta. A página 2 falhou.", "R$ 10,10 em 1 pedido", "R$ 10,30 em 2 pedidos (incompleto)", "CanceladoNão definida, fora do total"]) assert.ok(text.includes(part), part);

    routes.set("POST /regras/rascunho/publicacao", refused(422, "corrigir", "A regra não foi publicada."));
    await click("rules-publish");
    await confirmDialog();
    assert.deepEqual(sent("POST /regras/rascunho/publicacao"), [{ id: "d", versao: WHEN, ativa: "v2" }]);
    routes.set("POST /regras/rascunho/descarte", { resultado: "feito" });
    for (const dialog of document.querySelectorAll("dialog")) if (dialog.open) dialog.close();
    await click("rules-discard");
    await confirmDialog();
    assert.deepEqual(sent("POST /regras/rascunho/descarte"), [{ id: "d", versao: WHEN }]);
    routes.set("POST /regras/v1/restauracao", { resultado: "feito" });
    await click($("rules-list").querySelector("button"));
    await confirmDialog();
    assert.deepEqual(sent("POST /regras/v1/restauracao"), [{ versao: WHEN }]);
  });

  test("uma falha da simulação aparece, e a resposta atrasada de quem saiu não", async () => {
    await openRules({ rascunho: DRAFT });
    routes.set("POST /regras/rascunho/simulacao", refused(502, undefined, "O Bling não respondeu."));
    await submit("rules-simulation-form");
    assert.equal($("team-error").textContent, "O Bling não respondeu.");
    let answer;
    routes.set("POST /regras/rascunho/simulacao", new Promise((resolve) => { answer = resolve; }));
    await submit("rules-simulation-form");
    assert.match($("rules-simulating").textContent, /Lendo/);
    await recheck(refused(401, "sem_sessao"));
    answer({ situacoes: [], problemas: [], atual: total("99", 9), rascunho: null });
    await settle();
    assert.deepEqual([$("rules-simulation").textContent, $("rules-active").textContent, $("rules-statuses").textContent], ["", "", ""]);
  });

  test("quem não é proprietário só vê, e sem o Bling a tela avisa", async () => {
    await openRules({ pode_alterar: false, historico: [version(1, rule(["Atendido"]), { terminou_em: WHEN })] });
    assert.deepEqual([$("rules-draft").hidden, $("rules-only-owner").hidden, $("rules-list").querySelector("button")], [true, false, null]);
    routes.set("GET /pedidos/vendas/situacoes", refused(409, undefined, "Conecte ao Bling."));
    await openRules({ rascunho: DRAFT });
    assert.equal($("rules-offline").hidden, false);
    assert.deepEqual(options(), ["incluidas", "incluidas"]);
    await recheck(view({ pode: ["pessoas"] }));
    assert.equal($("show-rules").hidden, true);
  });

  test("situações com o mesmo nome se distinguem pelo ID, e a que sumiu continua à vista", () => {
    const twins = [{ id: 9, nome: "Atendido" }, { id: 90, nome: "ATENDIDO" }];
    const rows = statusRows({ incluidas: [{ nome: "Atendido", id: 90 }], excluidas: [{ nome: "Faturado", id: null }], canceladas: [], abertas: [] }, twins);
    assert.deepEqual(rows.map(({ id, use, twin, lost }) => [id, use, twin, Boolean(lost)]), [
      [9, "nenhum", true, false], [90, "incluidas", true, false], [null, "excluidas", false, true],
    ]);
  });
});
