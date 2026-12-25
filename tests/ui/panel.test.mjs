// O painel: o que cada número admite não saber, os filtros e a resposta que chega tarde.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

import { createPanel } from "../../app/static/panel.js";
import { installPanelView, NATURES } from "../../app/static/panel-view.js";

const HOSTILE = "<img src=x onerror=alert(1)>";
const dom = new JSDOM(await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8"));
Object.assign(globalThis, { window: dom.window, document: dom.window.document });
after(() => dom.window.close());
const $ = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setImmediate(resolve));
const report = () => $("panel-report").textContent;

const one = (id, valor, more = {}) => ({ id, nome: id, valor, de: null, unidade: "quantidade", natureza: "fato", criterio: "critério", motivo: null, ...more });
const group = (id, nome, more = {}) => ({ id, nome, finalizadas: 2, total: "1234.50", ticket_medio: "617.25", canceladas: 0, sem_confirmacao: 1, ...more });
const overview = (more = {}) => ({
  dias: 7, desde: "2026-12-18T12:00:00Z", ate: "2026-12-25T12:00:00Z", ultimo_aviso_em: null, ultima_consulta_em: "2026-12-25T11:59:00Z", falta: [],
  indicadores: [one("Finalizadas", "2")], unidades: [group("u1", "Norte")], vendedores: [group(null, "Sem vendedor")],
  filtro_unidades: [{ id: "u1", nome: "Norte" }], filtro_vendedores: [], sem_dados: { Metas: "Nenhuma política." }, ...more,
});

let panel; let view; let asked; let answer;
beforeEach(() => {
  [asked, answer] = [[], () => overview()];
  const wanted = { request: async (path) => { asked.push(path); return answer(path); }, onChange: (state) => view.render(state) };
  const made = createPanel(wanted);
  panel = made;
  view ??= installPanelView(new Proxy({}, { get: (_, name) => panel[name] }));
  view.forget();
  panel.reset();
});

test("cada número diz o que é, e a falta de um não vira zero", async () => {
  answer = () => overview({
    falta: ["Os avisos do Bling não estão ligados."],
    indicadores: [
      one("Total", "0.30", { unidade: "BRL", natureza: "incompleto", motivo: "1 sem valor." }), one("Médio", null, { unidade: "BRL", natureza: "inconclusivo" }),
      one("Incluídas", "1", { de: 4, natureza: "inconclusivo" }), one("Zero", "0"),
    ],
  });
  await panel.start();
  assert.deepEqual(asked, ["/painel/visao?dias=7"]);
  const tiles = [...$("panel-report").querySelectorAll(".tile")].map((tile) => [tile.querySelector(".figure").textContent, tile.querySelector(".status-tag").textContent]);
  assert.deepEqual(tiles, [["R$\u00a00,30", "Incompleto"], ["Sem dados", "Inconclusivo"], ["1 de 4", "Inconclusivo"], ["0", "Fato"]]);
  assert.match(report(), /O que falta nestes números.*avisos do Bling não estão ligados/);
  assert.match(report(), /não mostra.*Metas.*Nenhuma política/);
});

test("as naturezas são as do servidor", async () => {
  const source = await readFile(new URL("../../app/insights/overview.py", import.meta.url), "utf8");
  const [, names] = /class Nature\(StrEnum\):([\s\S]*?)\n\n\n/.exec(source);
  assert.deepEqual([...names.matchAll(/^ {4}[A-Z]+ = "(\w+)"/gm)].map(([, name]) => name), Object.keys(NATURES));
});

test("um filtro refaz a leitura, e quem não tem identificador não é um filtro", async () => {
  await panel.start();
  const [byUnit] = $("panel-report").querySelectorAll("table button");
  assert.equal($("panel-report").querySelectorAll("table button").length, 1);
  byUnit.click();
  await settle();
  assert.equal(asked.at(-1), "/painel/visao?dias=7&unidade=u1");
  assert.equal($("panel-unit").value, "u1");
  answer = () => overview({ unidades: [], vendedores: [], filtro_unidades: [] });
  $("panel-days").value = "1";
  $("panel-days").dispatchEvent(new window.Event("change", { bubbles: true }));
  await settle();
  assert.equal(asked.at(-1), "/painel/visao?dias=1&unidade=u1");
  assert.equal($("panel-unit").selectedOptions[0].textContent, "Sem vendas neste período");
  assert.match(report(), /Nenhuma venda acompanhada com estes filtros/);
});

test("uma resposta de outro filtro ou de outra pessoa não chega à tela", async () => {
  let release;
  answer = (path) => (path.includes("dias=30") ? new Promise((resolve) => { release = () => resolve(overview({ indicadores: [one("Velho", "9")] })); }) : overview());
  await panel.start();
  void panel.filter({ dias: "30" });
  await panel.filter({ dias: "1" });
  release();
  await settle();
  assert.doesNotMatch(report(), /Velho/);
  void panel.filter({ dias: "30" });
  view.forget();
  panel.reset();
  release();
  await settle();
  assert.deepEqual([report(), panel.state.data], ["", null]);
});

test("um erro tira os números da tela, e um nome hostil é só texto", async () => {
  answer = () => overview({ unidades: [group("u1", HOSTILE)], falta: [HOSTILE] });
  await panel.start();
  assert.ok(report().includes(HOSTILE));
  assert.equal($("panel-report").querySelectorAll("img").length, 0);
  answer = () => { throw new Error("Sem conexão."); };
  $("panel-refresh").click();
  await settle();
  assert.deepEqual([report(), $("panel-error").textContent], ["", "Sem conexão."]);
});
