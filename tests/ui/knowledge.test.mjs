// A base técnica na página real, com o servidor simulado.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, test } from "node:test";

import { JSDOM } from "jsdom";

let company = 0;
const session = (pode) => {
  company += 1; // outra empresa a cada vez: a tela recomeça
  const empresa = { id: `c${company}`, nome: "Loja fictícia", perfil: "seller" };
  return { etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa, empresas: [empresa], pode, impedimento: null, unidades: [], recorte: { empresa_toda: true, unidades: [] } };
};
const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/", pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() { this.open = false; };
window.HTMLAnchorElement.prototype.click = function click() { saved.push([this.download, this.href]); };
URL.createObjectURL = (blob) => { blobs.push(blob); return "blob:ficticio"; };
URL.revokeObjectURL = () => {};
const saved = [];
const blobs = [];
let agree = true;
window.confirm = () => agree;
const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  calls.push([`${method} ${path}`, body ? JSON.parse(body) : null]);
  const reply = await (routes.get(`${method} ${path}`) ?? routes.get(`${method} ${path.split("?")[0]}`));
  if (reply === undefined) throw new TypeError(`sem resposta: ${method} ${path}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
};
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();

const BASE = "/base-tecnica";
const NOW = { publicada_em: "2026-12-29T12:00:00Z", valida_ate: "2027-01-20T12:00:00Z", recebida_em: "2026-12-29T12:05:00Z", simulada: true, contagens: { parts: 1, compatibilities: 1234 } };
const field = (nome, rotulo, more = {}) => ({ nome, rotulo, obrigatorio: false, opcoes: [], longo: false, sim_ou_nao: false, ...more });
const FORMS = [
  { tipo: "part", rotulo: "Uma peça", campos: [field("part_name", "Nome da peça", { obrigatorio: true }), field("part_voltage", "Tensão da peça", { opcoes: [{ valor: "127V", rotulo: "127 V" }] }), field("note", "Condição", { longo: true }), field("both", "Vale ao contrário", { sim_ou_nao: true })] },
  { tipo: "correction", rotulo: "Um erro em um registro da base", campos: [field("problem", "O que está errado", { obrigatorio: true, longo: true })] },
];
const status = (more = {}) => ({ ligada: true, publicacao: NOW, curadoria: false, esperando: 0, a_exportar: false, candidatos: null, exploratorio: false, aparelhos: [{ valor: "washing_machine", rotulo: "Lavadora" }], formularios: FORMS, ...more });
const PART = { id: "r1", tipo: "part", codigo: "0012345678", titulo: "Bomba <b>fictícia</b>", marca: "Syn Alfa", aparelho: "Lavadora", exato: true, fontes: ["Manual fictício, página 2"] };
const step = (more = {}) => ({ em: "2026-12-29T12:00:00Z", por: "Fábio", versao: 1, decisao: null, motivo: null, ...more });
const item = (more = {}) => ({
  id: "k1", tipo: "part", rotulo: "Uma peça", aparelho: "washing_machine", situacao: "waiting", versao: 1, conteudo: { part_name: "Bomba <i>x</i>", part_voltage: "127V", both: true },
  evidencia: "Etiqueta", autor: "Fábio", minha: true, enviada_em: "2026-12-29T12:00:00Z", exportada_em: null, historico: [step()], ...more,
});
const list = (contribuicoes = [], tem_mais = false) => ({ contribuicoes, tem_mais });
const QUEUE = `GET ${BASE}/contribuicoes?todas=true&situacao=waiting`;

const $ = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const buttons = (scope = "knowledge") => [...$(scope).querySelectorAll("button")];
async function press(label, scope) {
  const found = buttons(scope).find(({ textContent }) => textContent === label);
  assert.ok(found, `sem o botão ${label}`);
  found.click();
  await settle();
}
async function submit(id) {
  $(id).dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
}
const sent = (path) => calls.filter(([route]) => route === `POST ${BASE}${path}`).map(([, body]) => body);
async function open(view = status(), { mine = list(), queue = list(), pode = ["chat", "estoque", "base"] } = {}) {
  routes.set(`GET ${BASE}`, view);
  routes.set(`GET ${BASE}/contribuicoes`, mine);
  routes.set(QUEUE, queue);
  routes.set("GET /produtos/situacao", { disponivel: true, motivo: null, simulada: true, unidades: [] });
  routes.set("GET /sessao", session(pode));
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
  $("area-knowledge").click();
  await settle();
  calls.length = 0;
}
routes.set("GET /sessao", session(["chat", "estoque"]));
routes.set("GET /produtos/situacao", { disponivel: true, motivo: null, simulada: true, unidades: [] });
await import("../../app/static/app.js");
await settle();

test("com a base desligada, a área não aparece e nada é pedido", () => {
  assert.equal($("area-knowledge").hidden, true);
  assert.equal(calls.some(([route]) => route.includes(BASE)), false);
});

test("a situação diz o que está em vigor, até quando, e que os dados são fictícios", async () => {
  await open();
  assert.match($("knowledge-status").textContent, /Dados fictícios.*1 peça, 0 modelos, 1\.234 compatibilidades.*Vale até/);
  assert.deepEqual([$("knowledge-reading").hidden, $("knowledge-curation").hidden, $("knowledge-exploring").hidden, $("knowledge-answer").hidden], [false, true, true, true]);
  assert.deepEqual([...$("knowledge-kind").options].map(({ value }) => value), ["part"]);
});

test("sem publicação em vigor não há busca, mas dá para contribuir", async () => {
  await open(status({ publicacao: null }));
  assert.match($("knowledge-status").textContent, /Nenhuma publicação em vigor/);
  assert.deepEqual([$("knowledge-reading").hidden, $("knowledge-contributing").hidden], [true, false]);
});

test("a busca mostra a fonte, avisa dos parecidos e nada vira HTML", async () => {
  await open();
  routes.set(`GET ${BASE}/busca`, { registros: [PART, { ...PART, id: "r2", tipo: "model", codigo: "LAV-1", titulo: "LAV-1", aparelho: null, exato: false, fontes: [] }], tem_mais: true, parecidos: [] });
  $("knowledge-search").elements.texto.value = " 0012345678 ";
  await submit("knowledge-search");
  assert.equal(calls[0][0], `GET ${BASE}/busca?texto=0012345678&pagina=1`);
  assert.match($("knowledge-found").textContent, /Peça 0012345678Código exatoBomba <b>fictícia<\/b> · Syn Alfa · Lavadora/);
  assert.equal($("knowledge-found").querySelector("b"), null);
  assert.equal(document.activeElement.id, "knowledge-found-title");
  routes.set(`GET ${BASE}/busca`, { registros: [{ ...PART, id: "r3", codigo: "3" }], tem_mais: false, parecidos: [] });
  await press("Mostrar mais", "knowledge-found");
  assert.equal($("knowledge-found").querySelectorAll(".rows > li").length, 3);
  routes.set(`GET ${BASE}/busca`, { registros: [], tem_mais: false, parecidos: ["12345678"] });
  await submit("knowledge-search");
  assert.match($("knowledge-found").textContent, /Isso não quer dizer.*parecidos, de outros itens: 12345678/);
});

test("consultar envia só o que a pergunta usa e mostra a resposta com a fonte", async () => {
  await open();
  const form = $("knowledge-ask");
  const { elements } = form;
  assert.deepEqual([elements.erro.disabled, elements.outro_codigo.disabled, elements.modelo.disabled], [true, true, false]);
  Object.assign(elements.codigo, { value: "0012345678" });
  Object.assign(elements.modelo, { value: "LAV-0012" });
  Object.assign(elements.tensao, { value: "127V" });
  routes.set(`POST ${BASE}/consulta`, { resultado: "com_condicao", falta: null, texto: "Serve só na versão 02.", tabela: { titulo: null, colunas: ["Peça"], linhas: [["0012345678"], [null]] }, fontes: [["Fonte", "Manual fictício"]], avisos: ["Peça de segurança."] });
  await submit("knowledge-ask");
  assert.deepEqual(sent("/consulta"), [{ assunto: "compatibilidade", codigo: "0012345678", modelo: "LAV-0012", tensao: "127V" }]);
  assert.match($("knowledge-answer").textContent, /Só com uma condiçãoServe só na versão 02\..*Peça de segurança\.FonteManual fictício/);
  assert.equal(document.activeElement.id, "knowledge-answer");
  elements.assunto.value = "erro";
  elements.assunto.dispatchEvent(new window.Event("change"));
  assert.deepEqual([elements.erro.disabled, elements.codigo.disabled], [false, true]);
  routes.set(`POST ${BASE}/consulta`, { httpStatus: 409, detail: "A base saiu de uso." });
  await submit("knowledge-ask");
  assert.deepEqual([$("knowledge-error").textContent, $("knowledge-answer").hidden], ["A base saiu de uso.", true]);
});

test("todo resultado do servidor tem um nome na tela", async () => {
  const python = await readFile(new URL("../../app/knowledge/answers.py", import.meta.url), "utf8");
  const states = [...python.match(/class State\(StrEnum\):([\s\S]*?)\n\n/)[1].matchAll(/= "(\w+)"/g)].map(([, name]) => name);
  assert.equal(states.length, 5);
  await open();
  $("knowledge-ask").elements.codigo.value = "1";
  for (const resultado of states) {
    routes.set(`POST ${BASE}/consulta`, { resultado, falta: null, texto: "Texto.", tabela: null, fontes: [], avisos: [] });
    await submit("knowledge-ask");
    assert.notEqual($("knowledge-answer").querySelector(".status-tag").textContent, resultado);
  }
});

test("um registro preenche a consulta, abre o estoque e pode ser contestado", async () => {
  await open();
  routes.set(`GET ${BASE}/busca`, { registros: [PART], tem_mais: false, parecidos: [] });
  $("knowledge-search").elements.texto.value = "bomba";
  await submit("knowledge-search");
  await press("Consultar", "knowledge-found");
  assert.deepEqual([$("knowledge-ask").elements.codigo.value, $("knowledge-ask").elements.marca_da_peca.value, document.activeElement.name], ["0012345678", "Syn Alfa", "modelo"]);
  await press("Contestar", "knowledge-found");
  assert.match($("knowledge-form-target").textContent, /Peça 0012345678, Syn Alfa/);
  $("knowledge-fields").querySelector("[name=problem]").value = "Tensão trocada";
  $("knowledge-category").value = "washing_machine";
  $("knowledge-form").elements.evidencia.value = "Medida na bancada";
  routes.set(`POST ${BASE}/contribuicoes`, { id: "k9" });
  await submit("knowledge-form");
  assert.deepEqual(sent("/contribuicoes"), [{ aparelho: "washing_machine", conteudo: { problem: "Tensão trocada", target_type: "part", target_id: "r1" }, evidencia: "Medida na bancada", tipo: "correction" }]);
  assert.equal($("knowledge-form").hidden, true);
  assert.match($("knowledge-said").textContent, /não muda as respostas/);
  routes.set("GET /produtos", { pagina: 1, tem_mais: false, proxima_pagina: null, produtos: [], avisos: [], escopo: "Norte", fonte: "x", simulada: true, estoque_em: "2026-12-24T12:00:00Z", defasado: false });
  await press("Ver no estoque", "knowledge-found");
  assert.deepEqual([$("products").hidden, $("products-form").elements.busca.value, $("products-form").elements.por.value], [false, "0012345678", "codigo"]);
});

test("quem não vê estoque não recebe o atalho", async () => {
  await open(status(), { pode: ["chat", "base"] });
  routes.set(`GET ${BASE}/busca`, { registros: [PART], tem_mais: false, parecidos: [] });
  $("knowledge-search").elements.texto.value = "bomba";
  await submit("knowledge-search");
  assert.equal(buttons().some(({ textContent }) => textContent === "Ver no estoque"), false);
});

test("um registro contestado aparece pelo nome, e não pelo identificador", async () => {
  const about = (id, registro) => item({ id, tipo: "correction", registro, conteudo: { problem: "Tensão", target_type: "part", target_id: "r1-interno" } });
  await open(status(), { mine: list([about("k1", "Bomba, W-7700, Syn Alfa"), about("k2", null)]) });
  assert.match($("knowledge-mine").textContent, /Registro contestadoBomba, W-7700, Syn Alfa.*Registro contestadoNão está mais na base/);
  assert.doesNotMatch($("knowledge-mine").textContent, /r1-interno/);
  await press("Corrigir", "knowledge-mine");
  assert.match($("knowledge-form-target").textContent, /W-7700/);
});

test("contribuir, ler o pedido de quem decide, corrigir e retirar", async () => {
  const returned = item({ situacao: "returned", historico: [step(), step({ por: null, decisao: "returned", motivo: "Falta a tensão" })] });
  await open(status(), { mine: list([returned, item({ id: "k2", situacao: "accepted", exportada_em: "2026-12-29T13:00:00Z" })], true) });
  const text = $("knowledge-mine").textContent;
  assert.match(text, /Devolvida para corrigir.*Pedido de quem decide: Falta a tensão.*Tensão da peça127 VVale ao contrárioSim.*alguém que saiu: devolvida para corrigir, porque Falta a tensão/);
  assert.match(text, /Só vale nas respostas se for verificada/);
  assert.equal($("knowledge-mine").querySelector("i"), null);
  routes.set(`GET ${BASE}/contribuicoes?antes=k2`, list([item({ id: "k3" })]));
  await press("Mostrar mais", "knowledge-mine");
  assert.equal($("knowledge-mine").querySelectorAll(".rows > li").length, 3);
  await press("Corrigir", "knowledge-mine");
  const fields = $("knowledge-fields");
  assert.deepEqual([fields.querySelector("[name=part_name]").value, fields.querySelector("[name=part_voltage]").value, fields.querySelector("[name=both]").checked], ["Bomba <i>x</i>", "127V", true]);
  fields.querySelector("[name=both]").checked = false;
  routes.set(`POST ${BASE}/contribuicoes/k1/correcao`, { httpStatus: 409, detail: "A contribuição mudou." });
  await submit("knowledge-form");
  assert.deepEqual([$("knowledge-error").textContent, $("knowledge-form").hidden], ["A contribuição mudou.", false]); // o que foi escrito fica
  routes.set(`POST ${BASE}/contribuicoes/k1/correcao`, { resultado: "feito" });
  await submit("knowledge-form");
  assert.deepEqual(sent("/contribuicoes/k1/correcao").at(-1), { aparelho: "washing_machine", conteudo: { part_name: "Bomba <i>x</i>", part_voltage: "127V" }, evidencia: "Etiqueta", tipo: "part", vista: 1 });
  agree = false;
  await press("Retirar", "knowledge-mine");
  assert.equal(sent("/contribuicoes/k1/retirada").length, 0);
  agree = true;
  routes.set(`POST ${BASE}/contribuicoes/k1/retirada`, { resultado: "feito" });
  await press("Retirar", "knowledge-mine");
  assert.deepEqual(sent("/contribuicoes/k1/retirada"), [{ vista: 1 }]);
  await press("Contribuir");
  await press("Cancelar", "knowledge-contributing");
  assert.deepEqual([$("knowledge-form").hidden, document.activeElement.id], [true, "knowledge-kind"]);
});

test("quem decide vê uma por vez, e devolver ou recusar pede o motivo", async () => {
  await open(status({ curadoria: true, a_exportar: true, esperando: 1 }), { queue: list([item()], true) });
  assert.match($("knowledge-queue").textContent, /De Fábio, em/);
  await press("Recusar", "knowledge-queue");
  assert.match($("knowledge-error").textContent, /Escreva o motivo/);
  assert.equal(sent("/contribuicoes/k1/decisao").length, 0);
  routes.set(`POST ${BASE}/contribuicoes/k1/decisao`, { resultado: "feito" });
  $("knowledge-queue").querySelector("input").value = "Sem foto da etiqueta";
  await press("Devolver", "knowledge-queue");
  routes.set(`${QUEUE}&antes=k1`, list([item({ id: "k4" })]));
  await press("Mostrar mais", "knowledge-queue");
  await press("Aceitar para verificação", "knowledge-queue");
  assert.deepEqual(sent("/contribuicoes/k1/decisao"), [{ vista: 1, decisao: "returned", motivo: "Sem foto da etiqueta" }, { vista: 1, decisao: "accepted", motivo: null }]);
});

test("exportar salva o arquivo; sem nada a exportar, nada é salvo", async () => {
  await open(status({ curadoria: true, a_exportar: true }));
  routes.set(`POST ${BASE}/contribuicoes/exportacao`, { schema: "teseu-kb/contributions@1", contributions: [] });
  await press("Exportar as aceitas");
  assert.deepEqual(saved.at(-1), ["contribuicoes.json", "blob:ficticio"]);
  assert.match(await blobs.at(-1).text(), /contributions@1/);
  const before = saved.length;
  routes.set(`POST ${BASE}/contribuicoes/exportacao`, { httpStatus: 422, detail: "Não há contribuições aceitas para exportar." });
  await press("Exportar todas de novo");
  assert.deepEqual([saved.length, $("knowledge-error").textContent], [before, "Não há contribuições aceitas para exportar."]);
  assert.deepEqual(sent("/contribuicoes/exportacao"), [{ novamente: false }, { novamente: true }]);
});

test("os candidatos ficam separados, com o aviso e as divergências", async () => {
  await open(status({ curadoria: true, exploratorio: true }));
  const one = { id: "c1", tipo: "model", situacao: "conflicting", rotulo: "LAV-0078", marca: "Syn Alfa", aparelho: "Lavadora", tensao: null, mercados: ["BR"], divergencias: { categoria: ["Lavadora", { x: 1 }], tensao: "220V" }, fontes: ["Tabela fictícia"] };
  routes.set(`GET ${BASE}/candidatos`, { candidatos: [one], tem_mais: true });
  await submit("knowledge-explore");
  assert.match($("knowledge-exploring").textContent, /Ninguém verificou.*Nunca use.*As fontes divergem.*mercado: BR.*categoria: Lavadora ou {"x":1}; tensao: 220V/s);
  routes.set(`GET ${BASE}/candidatos`, { candidatos: [], tem_mais: false });
  await press("Mostrar mais", "knowledge-candidates");
  assert.equal(calls.at(-1)[0], `GET ${BASE}/candidatos?texto=&pagina=2`);
  assert.equal($("knowledge-found").hidden, true); // nunca entram na busca do que foi verificado
});

test("uma falha ao abrir é dita e voltar tenta de novo; outra empresa não herda nada", async () => {
  await open({ httpStatus: 503, detail: "Banco indisponível." });
  assert.equal($("knowledge-error").textContent, "Banco indisponível.");
  await open(status(), { mine: list([item()]) });
  assert.match($("knowledge-mine").textContent, /Etiqueta/);
  await open(status());
  assert.doesNotMatch($("knowledge").textContent, /Etiqueta<|Bomba/);
  await press("Contribuir");
  let free = null;
  routes.set(`GET ${BASE}/busca`, new Promise((resolve) => { free = resolve; }));
  $("knowledge-search").elements.texto.value = "bomba";
  await submit("knowledge-search");
  routes.set("GET /sessao", session(["chat", "estoque"]));
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
  free({ registros: [PART], tem_mais: false, parecidos: [] });
  await settle();
  assert.deepEqual([$("knowledge-found").textContent, $("area-knowledge").hidden, $("knowledge").hidden], ["", true, true]);
});
