// O painel: o que cada número admite não saber, os filtros e a resposta que chega tarde.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

import { SWITCHES } from "../../app/static/controls-view.js";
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
  dias: 7, desde: "2026-12-18T12:00:00Z", ate: "2026-12-25T12:00:00Z", ultimo_aviso_em: null, ultima_consulta_em: "2026-12-25T11:59:00Z", falta: [], cobertura: "completa", lacunas: [],
  indicadores: [one("Finalizadas", "2")], unidades: [group("u1", "Norte")], vendedores: [group(null, "Sem vendedor")],
  filtro_unidades: [{ id: "u1", nome: "Norte" }], filtro_vendedores: [], sem_dados: { Metas: "Nenhuma política." }, ...more,
});

let panel; let view; let asked; let answer; let proofs;
beforeEach(() => {
  [asked, answer, proofs] = [[], () => overview(), []];
  const wanted = { request: async (path) => { asked.push(path); return answer(path); }, askProof: ({ reason }, again) => reason === "confirmar_senha" && Boolean(proofs.push(again)), onChange: (state) => view.render(state) };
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

test("o que não foi acompanhado aparece com data, e nunca como falta de vendas", async () => {
  const lacunas = Array.from({ length: 7 }, (_, index) => ({ desde: `2026-12-1${index}T10:00:00Z`, ate: `2026-12-1${index}T18:00:00Z` }));
  answer = () => overview({ falta: ["O Teseu não acompanhou a loja o tempo todo."], cobertura: "parcial", lacunas });
  await panel.start();
  const listed = [...$("panel-report").querySelectorAll(".message div li")].map((item) => item.textContent);
  assert.equal(listed.length, 6);
  assert.match(listed[0], /^De 16\/12.* a 16\/12/);
  assert.equal(listed[5], "E mais 2, antes destes");
  answer = () => overview({ falta: ["x"], cobertura: "nenhuma", lacunas: lacunas.slice(0, 1), unidades: [], indicadores: [one("Finalizadas", null, { natureza: "inconclusivo" })] });
  await panel.filter({ dias: 30 });
  assert.match(report(), /Isto não quer dizer que não houve vendas/);
  assert.doesNotMatch(report(), /Nenhuma venda acompanhada/);
});

test("o fim que falta conferir aparece como aberto, junto com as paradas", async () => {
  const [parada, fim] = [{ desde: "2026-12-20T10:00:00Z", ate: "2026-12-20T18:00:00Z" }, { desde: "2026-12-25T11:51:00Z", ate: "2026-12-25T12:00:00Z" }];
  const incompleta = { cobertura: "parcial", falta: ["O fim do período ainda não foi conferido."], indicadores: [one("Finalizadas", "0", { natureza: "incompleto", motivo: "Veja o que falta, acima." })] };
  const listed = () => [...$("panel-report").querySelectorAll(".message div li")].map((item) => item.textContent);
  answer = () => overview({ ...incompleta, lacunas: [parada, fim] });
  await panel.start();
  assert.equal(listed().length, 2);
  assert.match(listed()[0], /^De 25\/12.* até agora, ainda sem conferência$/);
  assert.match(listed()[1], /^De 20\/12.* a 20\/12/);
  answer = () => overview({ ...incompleta, lacunas: [fim] });
  await panel.filter({ dias: 1 });
  assert.equal(listed().length, 1);
  assert.equal($("panel-report").querySelector(".tile .status-tag").textContent, "Incompleto");
  answer = () => overview();
  await panel.filter({ dias: 7 });
  assert.equal($("panel-report").querySelector(".message"), null);
  assert.equal($("panel-report").querySelector(".tile .status-tag").textContent, "Fato");
});

const spent = (nome, more = {}) => ({ nome, chamadas: 3, recusadas: 0, sem_contagem: 1, contagem_invalida: 0, acima_da_reserva: 0, estimado: "0.0012", reservado: "0.01", tokens_entrada: 1000, tokens_saida: 200, natureza: "incompleto", ...more });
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

const alert = (id, more = {}) => ({ id, tipo: "nova_venda", titulo: "Venda nova", alta: false, venda: "v1", numero: "501", total: "150.50", unidade: "Norte", aconteceu_em: "2026-12-25T12:00:00Z", criado_em: "2026-12-25T12:00:01Z", outros: 0, visto: false, ...more });
const version = (more = {}) => ({ id: "n1", numero: 1, tipo: "nova_venda", titulo: "Venda nova", unidade: null, unidade_nome: null, valor_minimo: null, minutos: null, para: ["proprietario"], prioridade: "normal", intervalo_minutos: 15, termina_em: null, simulada: false, em_vigor_desde: null, ...more });
const press = async (label) => {
  [...$("panel-report").querySelectorAll("button")].find((button) => button.textContent === label && !button.hidden).click();
  await settle();
};

test("quem só vê alertas não pede as regras, e o nome hostil é texto", async () => {
  answer = () => ({ ligados: true, retidos: 3, alertas: [alert("a1", { titulo: HOSTILE, alta: true, outros: 2 }), alert("a2", { visto: true, total: null, numero: null, unidade: null })] });
  view.allow(["resultados"]);
  await panel.start("alertas");
  assert.deepEqual(asked, ["/painel/alertas"]);
  assert.match(report(), /Outros 3 passaram do limite/);
  assert.match(report(), /Prioridade altaNovo.*Pedido 501.*R\$\s150,50.*Norte.*E mais 2/);
  assert.match(report(), /Pedido sem número · Sem unidade ligada/);
  assert.equal($("panel-report").querySelectorAll("img, form").length, 0);
  await press("Marcar como vistos");
  assert.deepEqual(asked, ["/painel/alertas", "/painel/alertas/vistos", "/painel/alertas"]);
});

test("a atualização sozinha só pede os alertas, e não apaga um formulário recusado", async () => {
  const rules = { ligados: false, regras: [{ regra: "r1", atual: version(), em_vigor: null }], bloqueados: { Meta: "Sem política." } };
  answer = (path) => path === "/equipe/unidades" ? [{ id: "u1", nome: "Norte", ativa: true }, { id: "u2", nome: "Fechada", ativa: false }] : path.endsWith("/regras") ? rules : { ligados: false, retidos: 0, alertas: [] };
  view.allow(["resultados", "regras"]);
  await panel.start("alertas");
  assert.match(report(), /desligados.*Nenhuma regra cria nada.*Meta.*Sem política/);
  asked.length = 0;
  answer = () => ({ ligados: false, retidos: 0, alertas: [alert("a1")] });
  await panel.follow();
  assert.deepEqual(asked, ["/painel/alertas"]);
  assert.match(report(), /Pedido 501.*Regra nova/);
  await press("Regra nova");
  const form = $("panel-report").querySelector("form");
  assert.deepEqual([...form.elements.unidade.options].map((option) => option.textContent), ["Todas", "Norte"]);
  form.elements.titulo.value = "Minha regra";
  form.elements.tipo.value = "valor_alto";
  form.elements.tipo.dispatchEvent(new window.Event("change"));
  const submit = async () => { form.dispatchEvent(new window.Event("submit", { bubbles: true, cancelable: true })); await settle(); };
  await submit();
  assert.equal(form.querySelector('[role="alert"]').textContent, "Diga o valor mínimo.");
  form.elements.valor_minimo.value = "500";
  answer = () => { throw new Error("Já há 20 regras."); };
  await submit();
  assert.equal(asked.at(-1), "/painel/alertas/regras");
  assert.ok($("panel-report").contains(form));
  assert.equal(form.elements.titulo.value, "Minha regra");
  assert.equal(form.querySelector('[role="alert"]').textContent, "Já há 20 regras.");
});

test("uma regra só pode ser ativada depois de simulada", async () => {
  const rules = { ligados: true, regras: [{ regra: "r1", atual: version({ id: "n2", numero: 2 }), em_vigor: version({ em_vigor_desde: "2026-12-25T12:00:00Z", simulada: true }) }], bloqueados: {} };
  answer = (path) => path === "/equipe/unidades" ? [] : path.endsWith("/regras") ? rules : path.endsWith("simulacao") ? { dias: 7, encontradas: 4, no_dia_mais_cheio: 3, sem_confirmacao: 1, exemplos: ["501"], natureza: "estimativa" } : { ligados: true, retidos: 0, alertas: [] };
  view.allow(["resultados", "regras"]);
  await panel.start("alertas");
  const activate = [...$("panel-report").querySelectorAll("button")].find((button) => button.textContent === "Ativar");
  assert.equal(activate.hidden, true);
  assert.match(report(), /A versão 1 está em vigor\. A 2, acima, espera/);
  await press("Simular");
  assert.match(report(), /Estimativa: 4 vendas dos últimos 7 dias.*até 3 em um dia.*1 sem confirmação/);
  assert.equal(activate.hidden, false);
  await press("Ativar");
  assert.ok(asked.includes("/painel/alertas/regras/ativacao"));
});

test("desligar explica o que para, espera a confirmação e repete depois da senha", async () => {
  const shown = (more = {}) => ({
    dias: 7, controles: [{ id: "bling", ligado: true, pode_desligar: true, ...more }, { id: "alertas", ligado: false, pode_desligar: true }, { id: "assistente", ligado: true, pode_desligar: false }],
    trilha: [{ acao: "unit.created", feitas: 2, recusadas: 1, falhas: 0, ultima_em: "2026-12-25T12:00:00Z" }], sessoes: { abertas: 3, pessoas: 2, encerradas: { idle: 1 } }, sem_dados: { Conversas: "São de cada pessoa." },
  });
  answer = () => shown();
  view.allow(["auditoria"]);
  await panel.start("controles");
  assert.match(report(), /3 abertas, de 2 pessoas.*1 porque ficou parada/);
  assert.match(report(), /Conversas.*São de cada pessoa/);
  assert.equal([...$("panel-report").querySelectorAll("button")].length, 1); // só o que está ligado e a pessoa pode
  await press("Desligar");
  assert.match(report(), /Desligar agora\? Ninguém consulta pedidos/);
  await press("Cancelar");
  assert.deepEqual(asked, ["/painel/controles"]);
  assert.doesNotMatch(report(), /Desligar agora/);
  await press("Desligar");
  answer = (path) => { if (path.endsWith("disconnect")) throw Object.assign(new Error("Confirme a senha."), { reason: "confirmar_senha" }); return shown(); };
  await press("Sim, desligar");
  assert.equal(proofs.length, 1);
  assert.equal($("panel-error").textContent, "");
  answer = () => shown({ ligado: false });
  await proofs[0]();
  assert.deepEqual(asked.slice(-2), ["/auth/bling/disconnect", "/painel/controles"]);
  assert.match(report(), /Conexão com o BlingDesligado.*conectando de novo/);
});

test("cada controle da página existe no servidor", async () => {
  const code = await readFile(new URL("../../app/insights/controls.py", import.meta.url), "utf8");
  const known = [...code.slice(code.indexOf("class Switch"), code.indexOf("WHO =")).matchAll(/ = "(\w+)"/g)].map(([, value]) => value);
  assert.deepEqual(Object.keys(SWITCHES), known);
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
