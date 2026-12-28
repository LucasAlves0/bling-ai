// As regras de sugestão na página real, com o servidor simulado.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

import { REASONS } from "../../app/static/offer-rules-view.js";

const A = { id: "a", nome: "Loja A", perfil: "owner" };
const view = (more = {}) => ({
  etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa: A, empresas: [A], pode: ["curadoria"],
  impedimento: null, unidades: [], recorte: { empresa_toda: true, unidades: [] }, ...more,
});
const product = (id, descricao) => ({ id, codigo: `COD-${id}`, descricao });
const version = (numero, more = {}) => ({
  id: `v${numero}`, numero, titulo: `Regra ${numero}`, produto_x: product("1", "Bomba fictícia"), produto_y: product("2", "Mangueira fictícia"),
  unidade: null, compatibilidade: "confirmed", evidencia: "Conferida no catálogo", observacao: null, estoque_minimo: "1", prioridade: 50,
  inicio: null, fim: null, criada_por: "Ana", criada_em: "2026-12-24T12:00:00Z", publicada_por: null, publicada_em: null, terminou_em: null, conexao_atual: true, ...more,
});
const PUBLISHED = version(1, { publicada_por: "Ana", publicada_em: "2026-12-24T12:00:00Z" });
const list = (regras, more = {}) => ({ regras, produtos_disponiveis: true, motivo: null, unidades: [{ id: "n", nome: "Norte" }], ...more });
const DONE = { resultado: "feito" };
const RULES = "/sugestoes/regras";

const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/", pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() { this.open = false; };
const said = [];
let agree = true;
window.confirm = (text) => { said.push(text); return agree; };
const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  const route = `${method} ${path}`;
  calls.push({ route, body: body && JSON.parse(body) });
  const reply = await routes.get(route);
  if (reply === undefined) throw new TypeError(`sem resposta: ${route}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
};
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
routes.set("GET /sessao", view());
routes.set(`GET ${RULES}`, list([]));
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const sent = (path) => calls.filter(({ route }) => route === `POST ${path}`).map(({ body }) => body);
const press = async (text, place = $("offers")) => {
  [...place.querySelectorAll("button")].find(({ textContent }) => textContent === text).click();
  await settle();
};
const submit = async (form) => {
  form.dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
};
async function see(next) {
  routes.set("GET /sessao", next);
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
async function open(answer) {
  await see(view());
  routes.set(`GET ${RULES}`, answer);
  await see(view({ empresa: { ...A, id: "b" }, empresas: [{ ...A, id: "b" }] })); // outra empresa: a tela recomeça
  calls.length = said.length = 0;
  agree = true;
}
await settle();

test.describe("regras de sugestão", () => {
  beforeEach(() => see(view()));

  test("sem regras, a tela diz que nada é sugerido, e o rascunho leva só o que foi escrito", async () => {
    await open(list([]));
    assert.deepEqual([$("offers").hidden, $("offer-simulation-form").hidden, $("offer-form").hidden], [false, true, true]);
    assert.match($("offer-rules-list").textContent, /Sem regras, o Teseu não sugere nada/);
    await press("Nova regra");
    const { elements } = $("offer-form");
    assert.equal(document.activeElement, elements.titulo);
    for (const [name, value] of Object.entries({ titulo: " Bomba e mangueira ", produto_x: "1", produto_y: "2", evidencia: " ", unidade: "n", inicio: "2026-12-24T10:00" })) elements[name].value = value;
    routes.set(`POST ${RULES}`, DONE);
    routes.set(`GET ${RULES}`, list([{ id: "r", revisao: 1, pausada: false, publicada: null, rascunho: version(1, { compatibilidade: "unknown", evidencia: null }) }]));
    await submit($("offer-form"));
    assert.deepEqual(sent(RULES), [{
      titulo: "Bomba e mangueira", produto_x: "1", produto_y: "2", unidade: "n", compatibilidade: "unknown", evidencia: null, observacao: null,
      estoque_minimo: "1", prioridade: 50, inicio: new Date("2026-12-24T10:00").toISOString(), fim: null, regra: null, revisao: 0,
    }]);
    assert.deepEqual([$("offer-form").hidden, document.activeElement.id], [true, "offers-rules-title"]);
    assert.match($("offer-rules-list").textContent, /Só rascunho.*Bomba fictícia \(código COD-1, ID 1\).*Compatibilidade não confirmada/);
  });

  test("publicar, pausar e arquivar levam a revisão mostrada, e as que não voltam pedem confirmação", async () => {
    const rule = { id: "r", revisao: 4, pausada: false, publicada: PUBLISHED, rascunho: version(2, { unidade: { id: "n", nome: "Norte" } }) };
    await open(list([rule]));
    for (const path of ["publicacao", "pausa", "arquivamento"]) routes.set(`POST ${RULES}/r/${path}`, DONE);
    agree = false;
    await press("Publicar");
    await press("Arquivar");
    assert.deepEqual([calls.length, said.length], [0, 2]);
    agree = true;
    await press("Publicar");
    await press("Pausar");
    await press("Arquivar");
    assert.deepEqual(sent(`${RULES}/r/publicacao`), [{ revisao: 4, rascunho: "v2" }]);
    assert.deepEqual(sent(`${RULES}/r/pausa`), [{ revisao: 4, pausada: true }]);
    assert.deepEqual(sent(`${RULES}/r/arquivamento`), [{ revisao: 4 }]);
    await open(list([{ ...rule, pausada: true, rascunho: null }]));
    assert.match($("offer-rules-list").textContent, /Pausada/);
    await press("Retomar");
    assert.deepEqual(sent(`${RULES}/r/pausa`), [{ revisao: 4, pausada: false }]);
  });

  test("editar parte do que está gravado, e uma recusa não apaga o que foi escrito", async () => {
    await open(list([{ id: "r", revisao: 7, pausada: false, publicada: { ...PUBLISHED, fim: "2027-01-02T12:00:00Z", conexao_atual: false }, rascunho: null }]));
    assert.match($("offer-rules-list").textContent, /Escolha os produtos outra vez/);
    await press("Editar");
    const { elements } = $("offer-form");
    assert.deepEqual([elements.titulo.value, elements.produto_y.value, elements.evidencia.value], ["Regra 1", "2", "Conferida no catálogo"]);
    elements.produto_y.value = "77";
    routes.set(`POST ${RULES}`, { httpStatus: 422, detail: "O produto 77 não foi encontrado." });
    await submit($("offer-form"));
    const [body] = sent(RULES);
    assert.deepEqual([body.regra, body.revisao, body.fim], ["r", 7, "2027-01-02T12:00:00.000Z"]);
    assert.deepEqual([$("offer-rules-error").textContent, $("offer-form").hidden, elements.produto_y.value], ["O produto 77 não foi encontrado.", false, "77"]);
    await press("Cancelar");
    assert.equal($("offer-form").hidden, true);
  });

  test("as versões antigas continuam à vista", async () => {
    await open(list([{ id: "r", revisao: 1, pausada: false, publicada: version(2, { publicada_em: "2026-12-24T13:00:00Z", publicada_por: null }), rascunho: null }]));
    routes.set(`GET ${RULES}/r/versoes`, { versoes: [version(2, { publicada_em: "2026-12-24T13:00:00Z" }), { ...PUBLISHED, terminou_em: "2026-12-24T13:00:00Z" }] });
    await press("Ver versões");
    const old = [...$("offer-rules-list").querySelectorAll("details li")].map(({ textContent }) => textContent);
    assert.match(old[0], /^Versão 2, por alguém que saiu/);
    assert.match(old[1], /^Versão 1, por Ana em .*, até /);
  });

  test("a simulação diz a escolhida e todos os motivos das outras", async () => {
    const rule = (id, numero) => ({ id, revisao: 1, pausada: false, publicada: null, rascunho: version(numero) });
    await open(list([rule("r", 1), rule("s", 2)]));
    const check = (motivo, passou) => ({ motivo, passou });
    routes.set(`POST ${RULES}/simulacao`, { escolhida: "v1", avaliadas: [
      { regra: "r", versao: "v1", titulo: "Regra 1", rascunho: true, recusada_por: null, conferencias: [check("regra_pausada", true)] },
      { regra: "s", versao: "v2", titulo: "Regra 2", rascunho: false, recusada_por: null, conferencias: [] },
      { regra: "t", versao: "v3", titulo: "Regra 3", rascunho: false, recusada_por: "regra_pausada", conferencias: [check("regra_pausada", false), check("estoque_desconhecido", false)] },
    ] });
    const { elements } = $("offer-simulation-form");
    [elements.produtos.value, elements.estoque.value] = ["1, 9", "3"];
    await submit($("offer-simulation-form"));
    assert.deepEqual(sent(`${RULES}/simulacao`), [{ itens: [{ produto: "1" }, { produto: "9" }], unidade: null, aberta: true, estoque: { 2: "3" } }]);
    const text = $("offer-simulation").textContent;
    assert.match(text, /Sugeriria “Regra 1”.*\(rascunho\).*Só uma sugestão por venda.*Não: a regra está pausada; o estoque do produto sugerido é desconhecido\./);
    routes.set(`POST ${RULES}/simulacao`, { escolhida: null, avaliadas: [] });
    elements.estoque.value = "";
    await submit($("offer-simulation-form"));
    assert.deepEqual(sent(`${RULES}/simulacao`)[1].estoque, {});
    assert.match($("offer-simulation").textContent, /Não sugeriria nada/);
  });

  test("cada motivo do servidor tem uma frase", async () => {
    const engine = await readFile(new URL("../../app/offers/engine.py", import.meta.url), "utf8");
    const block = engine.slice(engine.indexOf("class Reason"), engine.indexOf("class Rule"));
    assert.deepEqual([...block.matchAll(/= "(\w+)"/g)].map(([, name]) => name).sort(), Object.keys(REASONS).sort());
  });

  test("sem a consulta de produtos, a tela explica; sem a curadoria, a área some com tudo", async () => {
    await open(list([], { produtos_disponiveis: false, motivo: "Ainda não comprovada." }));
    assert.deepEqual([$("offer-new").hidden, $("offer-rules-unavailable").hidden], [true, false]);
    assert.match($("offer-rules-unavailable").textContent, /^Ainda não comprovada\./);
    let answer;
    routes.set(`GET ${RULES}`, new Promise((resolve) => { answer = resolve; }));
    await see(view());
    await see(view({ pode: ["estoque"] }));
    answer(list([{ id: "r", revisao: 1, pausada: false, publicada: PUBLISHED, rascunho: null }]));
    await settle();
    assert.deepEqual([$("area-offers").hidden, $("offers").hidden, $("offer-rules-list").textContent], [true, true, ""]);
  });
});
