// O painel: o que cada número admite não saber, os filtros e a resposta que chega tarde.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

import { createPanel } from "../../app/static/panel.js";
import { installPanelView, NATURES, STATES } from "../../app/static/panel-view.js";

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
  view.allow(["resultados", "auditoria"]);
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

const spent = (nome, more = {}) => ({ nome, chamadas: 3, recusadas: 0, sem_contagem: 1, estimado: "0.0012", reservado: "0.01", tokens_entrada: 1000, tokens_saida: 200, natureza: "incompleto", ...more });
const used = (more = {}) => ({
  dias: 30, moeda: "USD", total: spent("Total"), por_provedor: [spent("simulado")], por_modelo: [spent("Simulado")], por_recurso: [spent("Conversas")], por_pessoa: [spent(HOSTILE)],
  limites: [{ nome: "Últimas 24 horas", limite: "1", usado: "0.9", resta: "0.1", situacao: "perto" }, { nome: "Últimos 30 dias", limite: null, usado: "0.9", resta: null, situacao: "sem_limite" }],
  avisar_em: 80, tabelas: [{ versao: "simulado-1", modelos: ["Simulado"], fonte: "Inventado", simulada: true }], so_simuladas: true, sem_dados: { "Custo por mil sugestões": "Não usam IA." }, ...more,
});

test("o uso separa estimado, reservado e desconhecido, e um preço de teste não parece cobrança", async () => {
  answer = () => used();
  view.allow(["assistente"]);
  await view.start();
  assert.deepEqual(asked, ["/painel/uso"]);
  assert.match(report(), /simuladas, com preços inventados\. Nada disto foi cobrado/);
  assert.match(report(), /Restam US\$ 0,10.*Perto do limite.*Usados US\$ 0,90 de US\$ 1,00/);
  assert.match(report(), /Sem limite definido/);
  assert.match(report(), /US\$ 0,0012US\$ 0,011/);
  assert.equal($("panel-report").querySelectorAll("img").length, 0);
  answer = () => used({ total: spent("Total", { estimado: null }) });
  await panel.refresh();
  assert.match(report(), /TotalTotal|Total3Sem dados/);
  answer = () => used({ total: spent("Total", { chamadas: 0, recusadas: 0 }), so_simuladas: false });
  await panel.refresh();
  assert.match(report(), /Nenhum uso de IA no período/);
});

test("mudar quando avisar relê a tela, e uma recusa aparece", async () => {
  answer = () => used();
  view.allow(["assistente"]);
  await view.start();
  const change = async () => {
    const select = $("panel-report").querySelector('[name="avisar_em"]');
    select.value = "60";
    select.dispatchEvent(new window.Event("change", { bubbles: true }));
    await settle();
  };
  await change();
  assert.deepEqual(asked, ["/painel/uso", "/painel/uso/aviso", "/painel/uso"]);
  answer = (path) => { if (path.endsWith("aviso")) throw new Error("Defina antes os limites."); return used(); };
  await change();
  assert.equal($("panel-error").textContent, "Defina antes os limites.");
  assert.equal($("panel-report").querySelector('[name="avisar_em"]').value, "80");
});

test("as naturezas são as do servidor", async () => {
  const source = await readFile(new URL("../../app/insights/overview.py", import.meta.url), "utf8");
  const [, names] = /class Nature\(StrEnum\):([\s\S]*?)\n\n\n/.exec(source);
  assert.deepEqual([...names.matchAll(/^ {4}[A-Z]+ = "(\w+)"/gm)].map(([, name]) => name), Object.keys(NATURES));
});

const part = (id, estado, more = {}) => ({
  id, nome: id, estado, motivo: "motivo", ultima_vez_em: null, total: null, por_hora: null, falhas: null, tipos_de_falha: {}, esperando: null,
  esperando_desde: null, medidas: null, p50_segundos: null, p95_segundos: null, ...more,
});

test("a saúde separa parado, sem movimento e desligado, e diz de quantas medidas são os tempos", async () => {
  answer = () => ({ horas: 24, agora: "2026-12-25T12:00:00Z", partes: [
    part("worker", "indisponivel"), part("arquivos", "desligado"),
    part("vendas", "degradado", { total: 48, por_hora: 2, falhas: 3, tipos_de_falha: { [HOSTILE]: 3 }, esperando: 4, esperando_desde: "2026-12-25T11:00:00Z", medidas: 19, p50_segundos: 1.5 }),
    part("sugestoes", "funcionando", { total: 100, por_hora: 4.2, falhas: 0, esperando: 0, medidas: 100, p50_segundos: 1.5, p95_segundos: 4 }),
  ] });
  await panel.start("saude");
  assert.deepEqual(asked, ["/painel/saude"]);
  assert.deepEqual([...$("panel-report").querySelectorAll(".status-tag")].map((tag) => tag.textContent), ["Parado", "Desligado", "Com problemas", "Funcionando"]);
  assert.match(report(), /48 no período, 2 por hora.*4 esperando, desde.*3 com falha.*até 1,5 s; poucas medidas.*\(19 medidas\)/);
  assert.match(report(), /95% em até 4 s \(100 medidas\)/);
  assert.equal($("panel-report").querySelectorAll("img").length, 0);
  assert.equal($("panel-form").hidden, true);
  assert.equal($("panel-show-saude").getAttribute("aria-current"), "page");
});

test("as situações são as do servidor", async () => {
  const source = await readFile(new URL("../../app/insights/health.py", import.meta.url), "utf8");
  const [, names] = /class State\(StrEnum\):([\s\S]*?)\n\n\n/.exec(source);
  assert.deepEqual([...names.matchAll(/^ {4}[A-Z]+ = "(\w+)"/gm)].map(([, name]) => name), Object.keys(STATES));
});

test("cada parte só aparece para quem o servidor atende, e a tela abre na primeira permitida", async () => {
  answer = () => ({ horas: 24, agora: "2026-12-25T12:00:00Z", partes: [] });
  view.allow(["auditoria"]);
  assert.deepEqual([$("panel-show-visao").hidden, $("panel-show-saude").hidden], [true, false]);
  await view.start();
  assert.deepEqual(asked, ["/painel/saude"]);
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
