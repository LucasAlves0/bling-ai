// As conversas: a transmissão cortada em qualquer ponto, parar, tentar de novo e trocar de conversa no meio.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

import { RequestFailed, createStream } from "../../app/static/http.js";
import { readEvents } from "../../app/static/stream.js";
import { createTalks } from "../../app/static/talks.js";
import { installTalksView } from "../../app/static/talks-view.js";

const HOSTILE = "<img src=x onerror=alert(1)>";
const dom = new JSDOM(await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8"));
Object.assign(globalThis, { window: dom.window, document: dom.window.document });
document.getElementById("talks").hidden = false; // a área está aberta
after(() => dom.window.close());
const $ = (id) => document.getElementById(id);
const settle = async (times = 12) => { for (let n = 0; n < times; n += 1) await new Promise((resolve) => setImmediate(resolve)); };

const answer = (more = {}) => ({ id: "r1", tentativa: 1, estado: "concluida", tipo: "geral", texto: "Olá!", detalhes: null, retida: false, falha: null, avaliacao: null, terminou_em: null, ...more });
const turn = (numero, resposta = answer()) => ({ id: `p${numero}`, numero, pergunta: `Pergunta ${numero}`, perguntada_em: "2026-12-24T12:00:00Z", resposta });
const line = (id, more = {}) => ({ id, titulo: `Conversa ${id}`, ultima_em: "2026-12-24T12:00:00Z", fixada: false, arquivada: false, ...more });
const end = (more = {}, mensagem = null) => ({ kind: "fim", data: { conversa: "c1", pergunta: "p1", resposta: "r1", situacao: answer(more), mensagem } });
const MODEL = { id: "m1", nome: "Modelo Um", provedor: "um", simulado: true, le_imagens: true };
const START = { kind: "inicio", data: { conversa: "c1", pergunta: "p1", resposta: "r1", tentativa: 1 } };
const text = (texto) => ({ kind: "texto", data: { texto } });

let routes; let calls; let events; let talks; let view; let copied; let agreed; let waited; const kept = [];
const pause = () => { let go; const gate = new Promise((resolve) => { go = resolve; }); return { gate, go }; };

beforeEach(async () => {
  [routes, calls, events, copied, agreed, waited] = [new Map(), [], [], [], true, 0];
  kept.length = 0;
  routes.set("GET /conversas", { fixadas: [], recentes: [], proximo: null });
  routes.set("POST /conversas", { id: "c1" });
  routes.set("GET /assistente/modelos", { ligado: true, modelos: [MODEL] });
  const request = async (path, { method = "GET", body } = {}) => {
    calls.push([method, path, body]);
    const found = routes.get(`${method} ${path.split("?")[0]}`);
    const value = typeof found === "function" ? await found(path) : found;
    if (value instanceof Error) throw value;
    if (value === undefined) throw new Error(`rota inesperada: ${method} ${path}`);
    return value;
  };
  async function* stream(path, { body, signal }) {
    calls.push(["STREAM", path, body]);
    for (const event of events) {
      const value = typeof event === "function" ? await event(signal) : event;
      if (signal.aborted) throw new Error("abort");
      if (value instanceof Error) throw value;
      if (value) yield value;
    }
  }
  let next = 0;
  talks = createTalks({ request, stream, newId: () => `chave-${++next}`, wait: async () => { waited += 1; }, onChange: (state) => view.render(state) });
  view = view ?? installTalksView({ get state() { return talks.state; }, ...Object.fromEntries(["search", "more", "start", "show", "earlier", "ask", "again", "another", "version", "stop", "rate", "change", "erase", "choose"].map((name) => [name, (...given) => talks[name](...given)])) },
    { clipboard: { writeText: async (value) => { copied.push(value); } }, confirm: () => agreed, files: { state: { kept }, blocked: () => false, ready: () => [], follow: async () => {}, load: async () => {} } });
  view.forget();
  talks.reset();
});

const type = (value) => { $("talk-question").value = value; $("talk-question").dispatchEvent(new window.Event("input")); };
const submit = () => $("talk-form").dispatchEvent(new window.Event("submit", { cancelable: true }));
const shown = () => $("talk-turns").textContent;
const click = (label, root = document) => [...root.querySelectorAll("button")].find((one) => one.textContent.includes(label)).click();

test("a resposta diz de que arquivo e de que dados ela partiu, e o que foi apagado some", async () => {
  const file = (id, confirmado) => ({ id, nome: `${id} ${HOSTILE}`, versao: "ab12cd34", tamanho: 1, dados: [{ campo: "codigo", confirmado }] });
  kept.push(file("a1", "000123"), file("a2", null));
  routes.set("GET /conversas/c1", { ...line("c1"), perguntas: [turn(1, answer({ detalhes: { anexos: ["a1", "a2", "a3"] } }))], anteriores: false });
  await talks.show("c1");
  assert.match(shown(), /a1 .*\(versão ab12cd34\): Código 000123; a2 .*, sem nenhum dado conferido; um arquivo que foi apagado\./);
  assert.equal($("talk-turns").querySelectorAll("img").length, 0);
});

test("uma orientação diz de onde vem e que ainda não foi revisada", async () => {
  const from = (revisada) => answer({ detalhes: { origem: { nome: HOSTILE, versao: 1, revisada } } });
  routes.set("GET /conversas/c1", { ...line("c1"), perguntas: [turn(1, from(false)), turn(2, from(true))], anteriores: null });
  await talks.show("c1");
  assert.ok(shown().includes(`Fonte: ${HOSTILE}, ainda sem a revisão de quem conhece o assunto.`));
  assert.ok(shown().includes(`Fonte: ${HOSTILE}.`));
  assert.equal($("talk-turns").querySelectorAll("img").length, 0);
});

test("os eventos chegam inteiros, cortados em qualquer lugar", async () => {
  const bytes = new TextEncoder().encode('event: inicio\ndata: {"a":1}\n\n: espera\n\nevent: texto\ndata: {"texto":"São\\n\\nevent: fim"}\n\n');
  for (const size of [1, 2, 7, 1000]) {
    const chunks = [];
    for (let at = 0; at < bytes.length; at += size) chunks.push(bytes.slice(at, at + size));
    const found = [];
    for await (const event of readEvents(new Blob(chunks).stream())) found.push(event);
    assert.deepEqual(found, [{ kind: "inicio", data: { a: 1 } }, { kind: "texto", data: { texto: "São\n\nevent: fim" } }]);
  }
  await assert.rejects(async () => { for await (const _ of readEvents(new Blob(["texto solto\n\n"]).stream())); });
});

test("uma recusa antes da transmissão é a mesma de um pedido comum", async () => {
  const told = [];
  const open = (reply) => createStream({ fetch: async () => reply(), onSession: (failure) => told.push(failure.status) })("/x", { body: { a: 1 } });
  const refused = (status, body) => () => new Response(JSON.stringify(body), { status });
  await assert.rejects(open(refused(401, { detail: "Entre de novo.", motivo: "sessao_encerrada" })).next(), { status: 401, message: "Entre de novo." });
  await assert.rejects(open(refused(409, { detail: "Espere." })).next(), { status: 409, message: "Espere." });
  await assert.rejects(open(() => { throw new TypeError("rede"); }).next(), { status: 0 });
  assert.deepEqual(told, [401]);
  const { value } = await open(() => new Response('event: texto\ndata: {"texto":"Oi"}\n\n')).next();
  assert.deepEqual(value, { kind: "texto", data: { texto: "Oi" } });
});

test("a primeira pergunta cria a conversa e mostra a resposta enquanto ela chega", async () => {
  const { gate, go } = pause();
  events = [START, text("Ol"), async () => { await gate; }, text("á!"), end()];
  type("Oi");
  submit();
  await settle();
  assert.equal($("talk-text").textContent, "Ol");
  assert.equal($("talk-stop").hidden, false);
  assert.equal($("talk-question").value, "");
  go();
  await settle();
  assert.match(shown(), /Oi.*Olá!.*Resposta geral do assistente/);
  assert.deepEqual([$("talk-writing").hidden, $("talk-stop").hidden, $("talk-done").textContent], [true, true, "Resposta: Olá!"]);
  assert.deepEqual(calls.filter(([method]) => method !== "GET").map(([, path]) => path), ["/conversas", "/conversas/c1/perguntas"]);
});

test("o texto do modelo e o da pessoa nunca viram HTML", async () => {
  events = [START, { kind: "dados", data: { titulo: HOSTILE, colunas: [HOSTILE], linhas: [[HOSTILE], [null]], nota: HOSTILE } }, end({ texto: HOSTILE, tipo: "consulta", detalhes: { fonte: HOSTILE, em: null, criterios: [["Período", HOSTILE]], avisos: [HOSTILE] } })];
  type(HOSTILE);
  submit();
  await settle();
  assert.equal(document.querySelectorAll("#talk img").length, 0);
  assert.match(shown(), /Não informado/);
  assert.equal($("talk-turns").querySelector("th").scope, "col");
  assert.equal($("talk-turns").querySelector(".scroll").tabIndex, 0);
});

test("uma queda no meio mostra o que o servidor guardou, sem perguntar de novo", async () => {
  events = [START, text("Come"), new TypeError("rede")];
  let reads = 0;
  routes.set("GET /conversas/c1", () => ({ ...line("c1"), anteriores: null, perguntas: [turn(1, answer(++reads < 3 ? { estado: "escrevendo", texto: null, tipo: null } : { estado: "interrompida", texto: null, tipo: null }))] }));
  type("Oi");
  submit();
  await settle(30);
  assert.deepEqual([reads, waited], [3, 2]);
  assert.match(shown(), /interrompida antes de terminar.*Tentar de novo/);
  assert.match($("talk-note").textContent, /caiu antes do fim/);
  assert.equal(calls.filter(([method]) => method === "STREAM").length, 1);
});

test("uma pergunta recusada volta para a caixa", async () => {
  events = [new RequestFailed(503, "O assistente não está ativado.")];
  type("Minha pergunta");
  submit();
  await settle();
  assert.equal($("talk-question").value, "Minha pergunta");
  assert.match($("talk-error").textContent, /não está ativado/);
  events = [START, end()];
  submit();
  await settle();
  assert.equal(calls.filter(([method, path]) => method === "POST" && path === "/conversas").length, 1); // a mesma conversa
});

test("parar pede ao servidor, e vale o que ele disser", async () => {
  const { gate, go } = pause();
  events = [START, text("Come"), async () => { await gate; }, end({ estado: "parada", texto: null, tipo: null }, "Você parou esta resposta.")];
  routes.set("POST /conversas/respostas/r1/parada", () => { go(); return { resultado: "feito" }; });
  type("Oi");
  submit();
  await settle();
  $("talk-stop").click();
  $("talk-stop").click();
  await settle();
  assert.equal(calls.filter(([, path]) => path.endsWith("/parada")).length, 1);
  assert.match(shown(), /Você parou esta resposta/);
  assert.doesNotMatch(shown(), /Come/);
  events = [{ kind: "inicio", data: { ...START.data, resposta: "r2", tentativa: 2 } }, end({ id: "r2", tentativa: 2 })];
  click("Tentar de novo", $("talk-turns"));
  await settle();
  assert.deepEqual(calls.at(-1).slice(0, 2), ["STREAM", "/conversas/c1/perguntas/p1/tentativa"]);
  assert.deepEqual([$("talk-turns").children.length, /Olá!/.test(shown())], [1, true]);
});

test("trocar de conversa no meio não mistura as respostas", async () => {
  const { gate, go } = pause();
  let aborted = false;
  events = [START, async (signal) => { signal.addEventListener("abort", () => { aborted = true; }); await gate; }, text("Tarde"), end({ texto: "Tarde" })];
  routes.set("GET /conversas/c2", { ...line("c2"), anteriores: 5, perguntas: [turn(5), turn(6)] });
  routes.set("GET /conversas/c1", { ...line("c1"), anteriores: null, perguntas: [] });
  type("Oi");
  submit();
  await settle();
  await talks.show("c2");
  go();
  await settle();
  assert.equal(aborted, true);
  assert.doesNotMatch($("talk").textContent, /Tarde/);
  assert.match(shown(), /Pergunta 5.*Pergunta 6/);
  routes.set("GET /conversas/c2", (path) => { assert.match(path, /antes=5/); return { ...line("c2"), anteriores: null, perguntas: [turn(4)] }; });
  $("talk-earlier").click();
  await settle();
  assert.match(shown(), /Pergunta 4.*Pergunta 5.*Pergunta 6/);
  assert.equal($("talk-earlier").hidden, true);
});

test("uma resposta que a pessoa já não pode ver não é mostrada nem copiada", async () => {
  routes.set("GET /conversas/c1", { ...line("c1"), anteriores: null, perguntas: [turn(1, answer({ texto: null, retida: true })), turn(2)] });
  await talks.show("c1");
  assert.match(shown(), /não tem mais acesso/);
  assert.equal(document.querySelectorAll("#talk-turns .answer-actions").length, 1);
  click("Copiar", $("talk-turns"));
  await settle();
  assert.deepEqual(copied, ["Olá!"]);
  routes.set("POST /conversas/respostas/r1/avaliacao", { resultado: "feito" });
  click("Não ajudou", $("talk-turns"));
  await settle();
  assert.deepEqual(calls.at(-1)[2], { valor: -1 });
  assert.equal(document.querySelector('[data-rating="p2 -1"]').getAttribute("aria-pressed"), "true");
});

test("a lista procura, separa as fixadas e pagina", async () => {
  routes.set("GET /conversas", (path) => (path.includes("cursor=") ? { fixadas: [], recentes: [line("c3")], proximo: null } : { fixadas: [line("c1", { fixada: true })], recentes: [line("c2", { titulo: HOSTILE })], proximo: "mais" }));
  await talks.open();
  $("talks-more").click();
  await settle();
  assert.deepEqual([$("talks-pinned").children.length, $("talks-recent").children.length, $("talks-more").hidden], [1, 2, true]);
  assert.equal(document.querySelectorAll("#talks img").length, 0);
  const form = $("talks-search");
  form.elements.busca.value = " máquina ";
  form.elements.arquivadas.checked = true;
  routes.set("GET /conversas", { fixadas: [], recentes: [], proximo: null });
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
  assert.equal(calls.at(-1)[1], "/conversas?busca=m%C3%A1quina&arquivadas=true");
  assert.match($("talks-note").textContent, /Nenhuma conversa com esse texto/);
});

test("renomear, fixar, arquivar e apagar, com confirmação", async () => {
  routes.set("GET /conversas/c1", { ...line("c1"), anteriores: null, perguntas: [turn(1)] });
  routes.set("POST /conversas/c1", () => ({ ...line("c1"), ...{ titulo: "Nova", fixada: true } }));
  routes.set("POST /conversas/c1/exclusao", { resultado: "feito" });
  await talks.show("c1");
  $("talk-name").click();
  $("talk-rename").elements.titulo.value = "Nova";
  $("talk-rename").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
  assert.deepEqual([$("talk-title").textContent, $("talk-rename").hidden, $("talk-pin").textContent], ["Nova", true, "Soltar do topo"]);
  for (const [id, body] of [["talk-pin", { fixada: false }], ["talk-archive", { arquivada: true }]]) {
    $(id).click();
    assert.deepEqual(calls.at(-1)[2], body);
    await settle();
  }
  agreed = false;
  $("talk-erase").click();
  await settle();
  assert.equal(calls.some(([, path]) => path.endsWith("/exclusao")), false);
  agreed = true;
  $("talk-erase").click();
  await settle();
  assert.deepEqual([talks.state.talk, $("talk").dataset.empty], [null, "true"]);
});

test("o teclado envia, quebra a linha e para", async () => {
  const key = (options) => $("talk-question").dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true, ...options }));
  const { gate, go } = pause();
  events = [START, async () => { await gate; }, end()];
  type("Oi");
  key({ shiftKey: true });
  key({ isComposing: true });
  assert.equal(calls.some(([method]) => method === "STREAM"), false);
  key({});
  await settle();
  assert.equal(calls.filter(([method]) => method === "STREAM").length, 1);
  routes.set("POST /conversas/respostas/r1/parada", () => { go(); return {}; });
  $("talk-question").focus();
  document.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape" }));
  await settle();
  assert.equal(calls.some(([, path]) => path.endsWith("/parada")), true);
});

test("sair apaga tudo da tela, e o que chega depois não volta", async () => {
  const { gate, go } = pause();
  routes.set("GET /conversas/c1", async () => { await gate; return { ...line("c1"), anteriores: null, perguntas: [turn(1)] }; });
  const opening = talks.show("c1");
  talks.reset();
  view.forget();
  go();
  await opening;
  assert.deepEqual([talks.state.talk, shown(), $("talks-recent").children.length], [null, "", 0]);
});

test("uma conversa temporária não pede nem guarda nada além da resposta", async () => {
  $("talk-temporary").click();
  assert.deepEqual([$("talk-passing").hidden, $("talk-title").textContent, $("talk-temporary").getAttribute("aria-pressed")], [false, "Conversa temporária", "true"]);
  const criteria = { ferramenta: "x", data_inicial: "2026-12-01" };
  events = [START, end({ tipo: "consulta", texto: "Foram 3 pedidos.", consulta: criteria })];
  type("Pedidos?");
  submit();
  await settle();
  const later = (event) => ({ ...event, data: { ...event.data, pergunta: "p2" } });
  events = [later(START), text("Pela me"), later(end({ estado: "falhou", texto: null }, "Tente de novo."))];
  type("E agora?");
  submit();
  await settle();
  const sent = calls.filter(([method]) => method !== "GET");
  assert.deepEqual(sent, [
    ["STREAM", "/conversa-temporaria", { chave: "chave-1", mensagem: "Pedidos?", anteriores: [] }],
    // O resultado da consulta não volta: só o que foi perguntado e com quais critérios.
    ["STREAM", "/conversa-temporaria", { chave: "chave-2", mensagem: "E agora?", anteriores: [{ pergunta: "Pedidos?", tipo: "consulta", resposta: "", consulta: criteria }] }],
  ]);
  assert.deepEqual([$("talk-menu").hidden, shown().includes("Ajudou")], [true, false]);
  events = [later(START), later(end())];
  click("Tentar de novo");
  await settle();
  assert.equal(talks.state.talk.turns.length, 2);
  assert.equal(calls.at(-1)[2].chave, "chave-2"); // tentar de novo é a mesma pergunta, com o mesmo limite
  assert.equal(calls.some(([, path]) => path.startsWith("/conversas/")), false);
  $("talk-new").click();
  assert.deepEqual([$("talk-passing").hidden, shown()], [true, ""]);
});

const versioned = (attempt, all, more = {}) => ({ ...turn(1, answer({ id: `r${attempt}`, tentativa: attempt, texto: `Versão ${attempt}` })), versoes: all, pendente: null, ...more });
const versionButtons = () => [...document.querySelectorAll('[aria-label="Versões da resposta"] button')];

test("outra versão só vem com um gesto, guarda a anterior e a que falha não toma o lugar dela", async () => {
  routes.set("GET /conversas/c1", { ...line("c1"), perguntas: [versioned(1, [1])], anteriores: null });
  await talks.show("c1");
  assert.equal(calls.some(([method]) => method === "STREAM"), false);
  assert.equal(versionButtons().length, 0); // com uma só, não há o que escolher
  events = [START, end({ id: "r2", tentativa: 2, texto: "Versão 2" })];
  click("Gerar outra resposta");
  await settle();
  assert.deepEqual(calls.at(-1), ["STREAM", "/conversas/c1/perguntas/p1/tentativa", { tentativa: 1, outra_versao: true }]);
  assert.match(shown(), /Versão 2.*Versão 2 de 2/);
  events = [START, { kind: "fim", data: { ...end().data, situacao: answer({ id: "r3", tentativa: 3, estado: "falhou", tipo: null, texto: null }), mensagem: "O provedor não respondeu." } }];
  click("Gerar outra resposta");
  await settle();
  assert.match(shown(), /Versão 2.*Outra versão: O provedor não respondeu\..*Versão 2 de 2/);
  assert.equal($("talk-done").textContent, "O provedor não respondeu.");
  events = [START, end({ id: "r4", tentativa: 4, texto: "Versão 4" })];
  click("Gerar outra resposta");
  await settle();
  assert.equal(calls.at(-1)[2].tentativa, 3); // a que falhou também conta: dois cliques não geram duas
  assert.match(shown(), /Versão 4.*Versão 3 de 3/);
  assert.equal(shown().includes("Outra versão:"), false);
});

test("trocar de versão pede ao servidor, mantém o foco e não perde a tabela desta tela", async () => {
  routes.set("GET /conversas/c1", { ...line("c1"), perguntas: [versioned(1, [1])], anteriores: null });
  await talks.show("c1");
  events = [START, { kind: "dados", data: { titulo: "Tabela", colunas: ["A"], linhas: [[HOSTILE]], nota: null } }, end({ id: "r2", tentativa: 2, texto: "Versão 2" })];
  await talks.another();
  routes.set("POST /conversas/c1/perguntas/p1/versao", versioned(1, [1, 2]));
  versionButtons()[0].focus();
  versionButtons()[0].click();
  await settle();
  assert.deepEqual(calls.at(-1).slice(0, 2), ["POST", "/conversas/c1/perguntas/p1/versao"]);
  assert.match(shown(), /Versão 1.*Versão 1 de 2/);
  assert.equal($("talk-turns").querySelector("table"), null);
  assert.equal(document.activeElement, versionButtons()[0]);
  const before = calls.length;
  versionButtons()[0].click(); // já é a primeira
  assert.equal(calls.length, before);
  routes.set("POST /conversas/c1/perguntas/p1/versao", versioned(2, [1, 2]));
  versionButtons()[1].click();
  await settle();
  assert.equal($("talk-turns").querySelector("td").textContent, HOSTILE);
  routes.set("POST /conversas/c1/perguntas/p1/versao", new Error("Esta conversa não existe mais."));
  versionButtons()[0].click();
  await settle();
  assert.equal($("talk-note").textContent, "Esta conversa não existe mais.");
});

test("as versões de uma conversa temporária ficam só na página, e a escolhida vai com a próxima pergunta", async () => {
  talks.start({ temporary: true });
  events = [START, end({ id: "r1", texto: "Primeira", tipo: "geral" })];
  await talks.ask("Oi");
  events = [{ ...START, data: { ...START.data, pergunta: "p9" } }, { ...end({ id: "r9", texto: "Segunda", tipo: "geral" }), data: { ...end({ id: "r9", texto: "Segunda", tipo: "geral" }).data, pergunta: "p9" } }];
  await talks.another();
  assert.deepEqual(calls.at(-1), ["STREAM", "/conversa-temporaria", { chave: "chave-1", mensagem: "Oi", anteriores: [] }]);
  assert.equal(talks.state.talk.turns.length, 1);
  assert.match(shown(), /Segunda.*Versão 2 de 2/);
  versionButtons()[0].click();
  assert.match(shown(), /Primeira.*Versão 1 de 2/);
  events = [START, end({ texto: "Ok" })];
  await talks.ask("E agora?");
  assert.equal(calls.at(-1)[2].anteriores[0].resposta, "Primeira");
  assert.equal(calls.some(([method]) => method === "POST"), false);
});

test("uma conversa temporária que cai devolve a pergunta para a caixa", async () => {
  talks.start({ temporary: true });
  const { gate, go } = pause();
  events = [START, async () => { await gate; }, new Error("rede")];
  type("Pergunta longa");
  submit();
  await settle();
  routes.set("POST /conversa-temporaria/r1/parada", {});
  await talks.stop();
  go();
  await settle();
  assert.match($("talk-error").textContent, /não é guardada: pergunte de novo/);
  assert.equal($("talk-question").value, "Pergunta longa");
  assert.equal(calls.at(-1)[1], "/conversa-temporaria/r1/parada");
});

test("a pesquisa na internet mostra o que faz e de que páginas veio, sem abrir nada além de https", async () => {
  let go;
  const page = (url, more = {}) => ({ titulo: HOSTILE, site: "exemplo.com.br", url, acessada_em: "2026-12-30T12:00:00Z", lida: true, ...more });
  const referencias = [page("https://exemplo.com.br/a"), page("https://exemplo.com.br/b", { titulo: "", lida: false }), page("javascript:alert(1)"), page("http://exemplo.com.br/")];
  events = [START, { kind: "andamento", data: { etapa: "pesquisando" } }, () => new Promise((resolve) => { go = () => resolve(end({ tipo: "consulta", detalhes: { fonte: "Internet", referencias } })); })];
  routes.set("GET /assistente/modelos", { ligado: true, internet: true, modelos: [MODEL] });
  talks.reset();
  await talks.open();
  assert.equal($("talk-web").hidden, false);
  type("erro E21");
  $("talk-web").click();
  $("talk-web").click();
  assert.equal($("talk-question").value, "Pesquise na internet: erro E21");
  submit();
  await settle();
  assert.equal($("talk-progress").textContent, "Pesquisando na internet…");
  go();
  await settle();
  const links = [...$("talk-turns").querySelectorAll(".references a")];
  assert.deepEqual(links.map((one) => one.href), ["https://exemplo.com.br/a", "https://exemplo.com.br/b"]);
  assert.deepEqual(links.map((one) => [one.target, one.rel]), Array(2).fill(["_blank", "noopener noreferrer nofollow"]));
  assert.equal(links[0].textContent, HOSTILE);
  assert.match(shown(), /vista no buscador/);
  assert.equal($("talk-turns").querySelectorAll("img").length, 0);
});

test("sem a pesquisa ligada, o botão dela não aparece", async () => {
  await talks.open();
  assert.equal($("talk-web").hidden, true);
});

test("a memória usada é dita na resposta", async () => {
  events = [START, end({ detalhes: { memoria: 2 } })];
  type("Oi");
  submit();
  await settle();
  assert.match(shown(), /Usou o que está na sua memória/);
  assert.doesNotMatch(shown(), /De onde veio/);
});

test("escolher um modelo vale para as próximas perguntas, e a resposta diz quem escreveu", async () => {
  await talks.open();
  assert.equal($("talk-model-row").hidden, true); // com um só, não há o que escolher
  const two = { ...MODEL, id: "m2", nome: HOSTILE };
  routes.set("GET /assistente/modelos", { ligado: true, modelos: [MODEL, two] });
  talks.reset();
  await talks.open();
  assert.equal($("talk-model-row").hidden, false);
  assert.deepEqual([...$("talk-model").options].map((one) => one.textContent), ["Automático", "Modelo Um", HOSTILE]);
  assert.equal($("talk-model-absent").hidden, true);
  events = [START, end({ detalhes: { modelo: { id: "m2", nome: HOSTILE } } })];
  await talks.ask("Oi");
  assert.equal("modelo" in calls.find(([method]) => method === "STREAM")[2], false); // automático
  $("talk-model").value = "m2";
  $("talk-model").dispatchEvent(new window.Event("change"));
  await talks.ask("De novo");
  assert.equal(calls.findLast(([method]) => method === "STREAM")[2].modelo, "m2");
  assert.ok(shown().includes(`Respondido por ${HOSTILE}.`));
  assert.equal(document.querySelector("#talks img"), null);
});

test("a troca de modelo e o que falta no servidor são ditos, com texto e nunca como HTML", async () => {
  routes.set("GET /assistente/modelos", {
    ligado: true, modelos: [{ ...MODEL, instavel: true }, { ...MODEL, id: "m2", nome: "Dois" }],
    indisponiveis: [{ nome: HOSTILE, motivo: "sem_provedor" }, { nome: "Outro", motivo: "motivo-novo" }],
  });
  await talks.open();
  assert.deepEqual([...$("talk-model").options].map((one) => one.textContent), ["Automático", "Modelo Um (instável agora)", "Dois"]);
  assert.equal($("talk-model-absent").textContent, `${HOSTILE}: falta configurar no servidor. Outro: indisponível.`);
  const passed = [{ nome: HOSTILE, motivo: "recusou" }, { nome: "Outro", motivo: "motivo-novo" }];
  events = [START, end({ detalhes: { modelo: { id: "m2", nome: "Dois", no_lugar_de: passed } } })];
  await talks.ask("Oi");
  assert.ok(shown().includes(`Respondido por Dois, no lugar de ${HOSTILE} (recusou a pergunta sem responder), Outro (não pôde responder).`));
  assert.equal(document.querySelector("#talks img"), null);
});

test("um modelo retirado sai da lista depois da recusa, e o assistente desligado não recebe perguntas", async () => {
  routes.set("GET /assistente/modelos", { ligado: true, modelos: [MODEL, { ...MODEL, id: "m2", nome: "Dois" }] });
  await talks.open();
  talks.choose("m2");
  routes.set("GET /assistente/modelos", { ligado: false, modelos: [] });
  events = [new RequestFailed(409, "O modelo escolhido não está mais disponível.")];
  type("Minha pergunta");
  submit();
  await settle(30);
  assert.equal(talks.state.model, null);
  assert.match($("talk-error").textContent, /não está mais disponível/);
  assert.equal($("talk-question").value, "Minha pergunta"); // não se perde
  assert.equal($("talk-send").disabled, true);
  const before = calls.length;
  submit();
  await settle();
  assert.equal(calls.length, before);
  talks.start();
  assert.match($("talk-error").textContent, /desligado/);
});
