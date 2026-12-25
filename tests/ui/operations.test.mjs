// A Central de Operações na página real, com o servidor simulado.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

const A = { id: "a", nome: "Loja A", perfil: "seller" };
const person = (more = {}) => ({
  etapa: "pronta", nome: "Fábio", email: "fabio@demo.example", empresa: A, empresas: [A], pode: ["chat", "estoque", "operacoes"],
  impedimento: null, unidades: ["Norte"], recorte: { empresa_toda: false, unidades: [] }, ...more,
});
const NORTE = { id: "n", nome: "Norte" };
const FABIO = { estado: "identificado", id: "f", nome: "Fábio", codigo: null };
const { createOperations, merge } = await import("../../app/static/operations.js");
// O servidor está uma hora à frente: a tela conta o tempo pelo relógio dele.
const SERVER = () => Date.now() + 3_600_000;
const ago = (minutes) => new Date(SERVER() - minutes * 60_000).toISOString();
const sale = (id, more = {}) => ({
  id, numero: `90${id}`, etapa: "aberta", situacao: "Em aberto", unidade: NORTE, vendedor: FABIO, total: "150.50",
  itens: [{ codigo: "BOMBA-1", descricao: "Bomba de drenagem", quantidade: "2", valor: "75.25" }], duvida: null,
  vista_em: ago(5), movimento_em: ago(5), movimento_por: "aviso", conferida_em: ago(5), esperando_desde: null, ...more,
});
const FEED = { conectada: true, avisos: "ligados", ultimo_aviso_em: ago(5), ultima_consulta_em: ago(4), esperando_desde: null, sem_regra_de_abertas: false };
const board = (vendas, more = {}) => ({ completa: true, visiveis: null, cursor: "c1", agora: ago(0), inativa_apos_minutos: 20, pode_configurar: false, fonte: FEED, vendas, incompleta: false, ...more });

const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/", pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() { this.open = false; };
const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  const route = `${method} ${path.split("?")[0]}`;
  calls.push({ route, body: body && JSON.parse(body) });
  const reply = await routes.get(route);
  if (reply === undefined) throw new TypeError(`sem resposta: ${route}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
};
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
routes.set("GET /sessao", person({ pode: ["chat"] }));
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const asked = (route) => calls.filter((call) => call.route === route);
const listed = () => [...document.querySelectorAll("#operations-list .rows > li")].map((node) => node.textContent);
const count = (name) => document.querySelector(`#operations-counts [data-stage="${name}"]`);
async function become(next) {
  routes.set("GET /sessao", next);
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
async function show(view, who = person()) {
  routes.set("GET /operacoes", view);
  await become(person({ email: "outra@demo.example", pode: ["chat"] })); // a tela é limpa entre os testes
  await become(who);
}
async function filter(changes) {
  for (const [name, value] of Object.entries(changes)) $("operations-form").elements[name].value = value;
  $("operations-form").dispatchEvent(new window.Event("input", { bubbles: true }));
  await settle();
}
async function click(node) {
  node.focus();
  node.click();
  await settle();
}

beforeEach(() => {
  calls.length = 0;
});

test("quem não consulta pedidos da empresa começa pelas próprias vendas do caixa", async () => {
  await show(board([sale("1")]));
  assert.equal($("operations").hidden, false);
  assert.equal(document.title, "Operações · Teseu");
  assert.equal(asked("GET /produtos/situacao").length, 0); // só a área aberta é carregada
  assert.match(listed()[0], /Pedido 901Aberta/);
  assert.match(listed()[0], /Norte · Fábio · no Bling: Em aberto/);
  assert.match(listed()[0], /2 × Bomba de drenagem \(BOMBA-1\)/);
  assert.match(listed()[0], /R\$\s150,50Mudou há 5 min/);
  assert.equal($("operations-limit").hidden, true);
});

test("parada é tempo sem mudança: não vira cancelada nem finalizada, e o prazo é da empresa", async () => {
  await show(board([sale("1", { movimento_em: ago(19) }), sale("2", { movimento_em: ago(21) }), sale("3", { etapa: "finalizada", movimento_em: ago(300) })]));
  assert.deepEqual(["todas", "aberta", "parada", "finalizada"].map((name) => count(name).textContent), ["Todas: 3", "Abertas: 2", "Paradas: 1", "Finalizadas: 1"]);
  assert.match(listed()[1], /Pedido 902AbertaParada há 21 min/);
  assert.doesNotMatch(listed()[0] + listed()[2], /Parada/);
  await show(board([sale("1", { movimento_em: ago(19) })], { inativa_apos_minutos: 10 }));
  assert.equal(count("parada").textContent, "Paradas: 1");
});

test("cada ausência é dita por extenso", async () => {
  const other = (estado, codigo = null) => ({ estado, id: null, nome: null, codigo });
  await show(board([
    sale("1", { vendedor: other("sem_vendedor") }), sale("2", { vendedor: other("nao_informado"), unidade: null }),
    sale("3", { vendedor: other("nao_ligado", "55") }), sale("4", { etapa: "cancelada" }), sale("5", { etapa: "excluida" }),
    sale("6", { etapa: "desconhecida", numero: null, total: null, itens: [], conferida_em: null, situacao: null, duvida: "O Bling não respondeu na última consulta." }),
  ]));
  const text = listed();
  assert.match(text[0], /Norte · Sem vendedor ·/);
  assert.match(text[1], /Sem unidade ligada · Vendedor não informado/);
  assert.match(text[2], /Vendedor 55 do Bling, sem pessoa ligada/);
  assert.match(text[3], /Cancelada/);
  assert.match(text[4], /Excluída no Bling/);
  assert.doesNotMatch(text[4], /Conferir de novo/);
  assert.match(text[5], /Pedido sem número lidoSituação sem regra.*O Bling não respondeu.*Itens ainda não lidos.*Ainda não lida no Bling.*Não informado/);
});

test("os filtros mudam as contagens, e a etapa muda só a lista", async () => {
  const bruno = { ...FABIO, id: "b", nome: "Bruno" };
  await show(board([sale("1"), sale("2", { vendedor: bruno }), sale("3", { etapa: "finalizada", unidade: null, vendedor: { estado: "sem_vendedor", id: null, nome: null, codigo: null } })]));
  const names = (id) => [...$(id).options].map((option) => option.textContent);
  assert.deepEqual(names("operations-unit"), ["Todas", "Norte", "Sem unidade ligada"]);
  assert.deepEqual(names("operations-seller"), ["Todos", "Bruno", "Fábio", "Sem vendedor identificado"]);
  await filter({ vendedor: "b" });
  assert.equal(count("todas").textContent, "Todas: 1");
  await filter({ vendedor: "sem" });
  assert.match(listed()[0], /Pedido 903/);
  await filter({ vendedor: "", unidade: "sem" });
  assert.equal(listed().length, 1);
  await filter({ unidade: "", texto: "drenagém" }); // sem diferenciar acentos
  assert.equal(listed().length, 3);
  await filter({ texto: "902" });
  assert.equal(listed().length, 1);
  await filter({ texto: "nada disso" });
  assert.match($("operations-list").textContent, /Nenhuma venda com estes filtros/);
  await filter({ texto: "" });
  await click(count("finalizada"));
  assert.equal(listed().length, 1);
  assert.equal(count("todas").textContent, "Todas: 3");
  assert.equal(count("finalizada").getAttribute("aria-pressed"), "true");
  assert.equal(document.activeElement, count("finalizada")); // a lista foi refeita, e o foco ficou
});

test("a situação dos avisos é dita, sem prometer que a lista está em dia", async () => {
  const said = () => $("operations-source").textContent;
  await show(board([]));
  assert.equal(said(), "");
  assert.match($("operations-list").textContent, /só aparece depois de salva no Bling/);
  for (const [more, expected] of [
    [{ avisos: "desligados" }, /avisos do Bling estão desligados/],
    [{ avisos: "confirmar" }, /cadastrar o endereço outra vez/],
    [{ conectada: false }, /não está conectada/],
    [{ esperando_desde: ago(30) }, /pode estar atrasada/],
    [{ sem_regra_de_abertas: true }, /nenhuma venda aparece como aberta/],
  ]) {
    await show(board([], { fonte: { ...FEED, ...more } }));
    assert.match(said(), expected);
  }
  await show(board([sale("1")], { incompleta: true, fonte: { ...FEED, ultimo_aviso_em: null, ultima_consulta_em: null } }));
  assert.match($("operations-list").textContent, /as 1 mais recentes, e as contagens são só delas/);
  assert.match($("operations-when").textContent, /Último aviso do Bling: nenhum. Última leitura no Bling: nenhuma/);
});

test("pedir uma nova consulta responde na própria venda, com o detalhe aberto e o foco no lugar", async () => {
  await show(board([sale("1")]));
  const button = () => document.querySelector('[data-sale="1"] button');
  const details = document.querySelector('[data-sale="1"]');
  details.open = true;
  details.dispatchEvent(new window.Event("toggle"));
  for (const [reply, expected] of [
    [{ pedida: true }, /aparece aqui em alguns segundos/],
    [{ pedida: false }, /Já foi pedida há pouco/],
    [{ httpStatus: 404, detail: "Venda não encontrada." }, /Venda não encontrada/],
  ]) {
    routes.set("POST /operacoes/1/conferencia", reply);
    await click(button());
    assert.match(document.querySelector('[data-sale="1"] [role="status"]').textContent, expected);
    assert.equal(document.querySelector('[data-sale="1"]').open, true);
    assert.equal(document.activeElement, button());
  }
  details.open = false;
  details.dispatchEvent(new window.Event("toggle"));
});

test("atualizar troca os valores, e uma falha mantém a última lista e diz o que houve", async () => {
  await show(board([sale("1")]));
  routes.set("GET /operacoes", board([sale("1", { total: "99.00", etapa: "finalizada" }), sale("2")]));
  await click($("operations-refresh"));
  assert.match(listed()[0], /Finalizada.*R\$\s99,00/);
  assert.equal(listed().length, 2);
  routes.set("GET /operacoes", { httpStatus: 503, detail: "O banco não respondeu." });
  await click($("operations-refresh"));
  assert.equal($("operations-error").textContent, "O banco não respondeu.");
  assert.equal(listed().length, 2);
});

test("só o proprietário vê e muda o prazo", async () => {
  await show(board([sale("1", { movimento_em: ago(15) })], { pode_configurar: true }));
  assert.equal($("operations-limit").hidden, false);
  assert.equal($("operations-limit").elements.minutos.value, "20");
  routes.set("POST /operacoes/inatividade", { resultado: "feito" });
  routes.set("GET /operacoes", board([sale("1", { movimento_em: ago(15) })], { pode_configurar: true, inativa_apos_minutos: 10 }));
  $("operations-limit").elements.minutos.value = "10";
  $("operations-limit").dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
  assert.deepEqual(asked("POST /operacoes/inatividade").map(({ body }) => body), [{ minutos: 10 }]);
  assert.equal($("operations-saved").textContent, "Prazo salvo.");
  assert.equal(count("parada").textContent, "Paradas: 1");
});

// --- a atualização sozinha, com relógio e espera escolhidos pelo teste ---

function machine(answers, chance = () => 0) {
  const asked = [];
  const waits = [];
  let next = null;
  const time = { now: Date.now() };
  const operations = createOperations({
    clock: () => time.now,
    chance,
    timers: { set: (work, delay) => { waits.push(delay); next = work; return work; }, clear: () => { next = null; } },
    async request(path) {
      asked.push(path);
      const answer = await answers.shift();
      if (answer instanceof Error || answer === undefined) throw answer ?? new Error("sem resposta");
      return answer;
    },
  });
  return { operations, asked, waits, time, pending: () => next !== null, async tick() { const work = next; next = null; await work(); } };
}
const change = (vendas, more = {}) => board(vendas, { completa: false, cursor: "c2", ...more });
const ids = ({ state }) => state.view.vendas.map(({ id }) => id);

test("as mudanças entram na lista: trocam, acrescentam, tiram e mantêm a ordem", () => {
  const view = board([sale("1", { movimento_em: ago(1) }), sale("2", { movimento_em: ago(2) })]);
  const names = (answer) => merge(view, answer).vendas.map(({ id, etapa }) => `${id} ${etapa}`);
  assert.deepEqual(names(change([])), ["1 aberta", "2 aberta"]);
  assert.deepEqual(names(change([sale("2", { etapa: "finalizada", movimento_em: ago(0) })])), ["2 finalizada", "1 aberta"]);
  assert.deepEqual(names(change([sale("3", { movimento_em: ago(0) })], { visiveis: ["3", "1"] })), ["3 aberta", "1 aberta"]);
  assert.equal(merge(view, change([], { visiveis: ["1", "9"] })), null); // a 9 é desconhecida: só a lista inteira a traz
  assert.equal(merge(null, change([])), null);
  assert.deepEqual(merge(view, board([])).vendas, []);
});

test("pergunta a cada 5 s só com a área à vista, com o cursor da última resposta", async () => {
  const { operations, asked, waits, pending, tick } = machine([board([sale("1")]), change([sale("2")]), change([], { cursor: "c3" }), change([], { cursor: "c4" })]);
  await operations.start();
  assert.equal(pending(), false); // aberta, mas fora da vista
  operations.watch(true);
  await settle();
  assert.deepEqual(asked, ["/operacoes", "/operacoes/atualizacoes?desde=c1"]);
  assert.deepEqual(ids(operations).sort(), ["1", "2"]);
  await tick();
  assert.equal(asked.at(-1), "/operacoes/atualizacoes?desde=c2");
  assert.deepEqual(waits, [5000, 5000]);
  operations.watch(false);
  assert.equal(pending(), false);
  operations.watch(true);
  operations.watch(false);
  operations.watch(true); // sair e voltar depressa não faz duas perguntas
  await settle();
  assert.equal(asked.length, 4);
});

test("sem resposta, espera cada vez mais, diz desde quando e se recupera sem perder a lista", async () => {
  const down = Array.from({ length: 6 }, () => new Error("caiu"));
  const { operations, waits, time, tick } = machine([board([sale("1")]), ...down, change([sale("2")])], () => 1);
  await operations.start();
  operations.watch(true);
  await settle();
  const since = operations.state.lost;
  for (let turn = 0; turn < 5; turn += 1) {
    time.now += 60_000;
    await tick();
  }
  assert.deepEqual(waits.map((wait) => wait / 1.2), [10_000, 20_000, 40_000, 60_000, 60_000, 60_000]);
  assert.equal(operations.state.lost, since);
  assert.deepEqual(ids(operations), ["1"]);
  await tick();
  assert.equal(operations.state.lost, null);
  assert.deepEqual(ids(operations).sort(), ["1", "2"]);
  assert.equal(waits.at(-1), 6000);
});

test("com uma venda que a tela não conhece, a lista inteira é pedida na hora", async () => {
  const { operations, asked } = machine([board([sale("1")]), change([], { visiveis: ["1", "9"] }), board([sale("1"), sale("9")], { cursor: "c9" })]);
  await operations.start();
  operations.watch(true);
  await settle();
  assert.deepEqual(asked.slice(1), ["/operacoes/atualizacoes?desde=c1", "/operacoes/atualizacoes"]);
  assert.deepEqual(ids(operations), ["1", "9"]);
});

test("uma resposta mais velha que a lista atual, ou de quem já saiu, é descartada", async () => {
  let answer;
  const late = () => new Promise((resolve) => { answer = resolve; });
  const { operations, pending } = machine([board([sale("1")]), late(), board([sale("5")], { cursor: "c5" })]);
  await operations.start();
  operations.watch(true);
  const first = answer;
  await operations.refresh();
  first(change([sale("2")]));
  await settle();
  assert.deepEqual(ids(operations), ["5"]);

  const other = machine([board([sale("1")]), late()]);
  await other.operations.start();
  other.operations.watch(true);
  other.operations.reset();
  answer(change([sale("2")]));
  await settle();
  assert.equal(other.operations.state.view, null);
  assert.equal(other.pending(), false);
  assert.equal(pending(), true);
});

test("trocar de unidade, de empresa ou sair apaga as vendas, e uma resposta atrasada não volta", async () => {
  const B = { id: "b", nome: "Loja B", perfil: "manager" };
  for (const next of [person({ unidades: ["Sul"] }), person({ empresa: B }), person({ pode: ["chat", "estoque"] })]) {
    await show(board([sale("1")]));
    await filter({ texto: "901" });
    let answer;
    routes.set("GET /operacoes", new Promise((resolve) => { answer = resolve; }));
    $("operations-refresh").click();
    await become(next);
    assert.equal(document.body.textContent.includes("Pedido 901"), false);
    assert.equal($("operations-form").elements.texto.value, "");
    answer(board([sale("1")]));
    await settle();
    if (next.unidades?.[0] !== "Sul" && next.empresa !== B) assert.equal(listed().length, 0);
    assert.equal($("operations-when").textContent === "" || listed().length === 1, true);
  }
});

test("na página, a queda aparece por escrito, e uma sessão encerrada apaga tudo", async () => {
  routes.set("GET /operacoes/atualizacoes", { httpStatus: 503, detail: "O banco não respondeu." });
  await become(person());
  await show(board([sale("1")]));
  const visibility = (value) => {
    Object.defineProperty(document, "visibilityState", { value, configurable: true });
    document.dispatchEvent(new window.Event("visibilitychange"));
  };
  visibility("hidden");
  visibility("visible");
  await settle();
  assert.match($("operations-lost").textContent, /não responde desde .* última lista confirmada/);
  assert.equal(listed().length, 1);
  const gone = { httpStatus: 401, detail: "Sua sessão terminou.", motivo: "sessao_encerrada" };
  routes.set("GET /operacoes/atualizacoes", gone);
  routes.set("GET /sessao", person());
  visibility("hidden");
  routes.set("GET /sessao", gone);
  visibility("visible");
  await settle();
  assert.equal($("operations").hidden, true);
  assert.equal(listed().length, 0);
  assert.equal($("operations-lost").textContent, "");
});
