// A biblioteca da loja na página real, com o servidor simulado.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, test } from "node:test";

import { JSDOM } from "jsdom";

let company = 0;
const session = (pode) => {
  company += 1; // outra empresa a cada vez: a tela recomeça
  const empresa = { id: `c${company}`, nome: "Loja fictícia", perfil: "owner" };
  return { etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa, empresas: [empresa], pode, impedimento: null, unidades: [], recorte: { empresa_toda: true, unidades: [] } };
};
const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/", pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() { this.open = false; };
let agree = true;
const asked = [];
window.confirm = (text) => { asked.push(text); return agree; };
const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  calls.push([`${method} ${path}`, body ? JSON.parse(body) : null]);
  const reply = await (routes.get(`${method} ${path}`) ?? routes.get(`${method} ${path.split("?")[0]}`));
  if (reply === undefined) throw new TypeError(`sem resposta: ${method} ${path}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
};
const uploads = [];
let answer = [200, { id: "d9", versao: 1, em_analise: false }];
class Sending {
  constructor() { this.headers = {}; this.on = {}; this.upload = { addEventListener: (_, work) => { this.progress = work; } }; }
  open(method, path) { this.path = `${method} ${path}`; }
  setRequestHeader(name, value) { this.headers[name] = value; }
  addEventListener(name, work) { this.on[name] = work; }
  abort() { this.on.abort(); }
  send(file) {
    uploads.push(this);
    this.file = file;
    this.progress({ lengthComputable: true, loaded: 1, total: 2 });
    this.shown = $("library-loading").textContent;
    if (answer) this.finish(...answer);
  }
  finish(status, data) { Object.assign(this, { status, responseText: JSON.stringify(data) }); this.on.load(); }
}
Object.assign(globalThis, { window, document, XMLHttpRequest: Sending });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();

const BASE = "/base-tecnica";
const SHELF = `${BASE}/biblioteca`;
const options = (...all) => all.map(([valor, rotulo]) => ({ valor, rotulo }));
const paper = (more = {}) => ({
  id: "d1", titulo: "Troca <b>de peças</b>", tipo: "procedure", aparelho: null, marca: null, modelos: [], unidade: null, publico: "team", origem: "Escrito pela gerência", direito: "own",
  edicao: null, valido_ate: null, versao: 2, vale: 2, situacao: "valendo", motivo: null, no_chat: true, atualizado_em: "2026-12-29T12:00:00Z", ...more,
});
const shelf = (documentos = [], more = {}) => ({
  documentos, tem_mais: false, pdf: false, por_significado: false, curadoria: true, tipos: options(["manual", "Manual"], ["procedure", "Procedimento da loja"]),
  direitos: options(["own", "Escrito pela loja"], ["unknown", "Ninguém sabe"]), aparelhos: options(["washing_machine", "lavadora"]), unidades: options(["u1", "Norte"]), ...more,
});

const $ = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
async function press(label, scope = "library") {
  const found = [...$(scope).querySelectorAll("button")].find(({ textContent, hidden }) => textContent === label && !hidden);
  assert.ok(found, `sem o botão ${label}`);
  found.click();
  await settle();
}
async function submit(id) {
  $(id).dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
}
async function open(view = shelf(), { ligada = true } = {}) {
  uploads.length = 0;
  asked.length = 0;
  answer = [200, { id: "d9", versao: 1, em_analise: false }];
  routes.set(`GET ${BASE}`, { ligada, publicacao: null, curadoria: false, esperando: 0, a_exportar: false, candidatos: null, exploratorio: false, aparelhos: [], formularios: [] });
  routes.set(`GET ${BASE}/contribuicoes`, { contribuicoes: [], tem_mais: false });
  routes.set(`GET ${SHELF}`, view);
  routes.set("GET /sessao", session(["chat", "base", "curadoria"]));
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
  $("area-knowledge").click();
  await settle();
  await settle();
  calls.length = 0;
}
function choose(file) {
  Object.defineProperty($("library-form").elements.arquivo, "files", { value: file ? [file] : [], configurable: true });
}

routes.set("GET /sessao", session(["chat"]));
await import("../../app/static/app.js");
await settle();

test("a biblioteca abre mesmo sem nada publicado, e só com a base ligada", async () => {
  await open(shelf([paper()]));
  assert.equal($("library").hidden, false);
  assert.match($("library-list").textContent, /Troca <b>de peças<\/b>Valendo/); // o título é só texto
  await open(shelf(), { ligada: false });
  assert.equal($("library").hidden, true);
});

test("cada situação é dita, e quem só lê não vê o que não pode fazer", async () => {
  await open(shelf([
    paper({ id: "a", situacao: "recusado", versao: 3, motivo: "O PDF só tem imagens." }), paper({ id: "b", situacao: "em_analise", vale: null, versao: 1 }),
    paper({ id: "c", direito: "unknown", no_chat: false }), paper({ id: "d", publico: "curators", no_chat: false, valido_ate: "2027-01-31", unidade: "Norte", edicao: "2026", modelos: ["LAV-0012"] }),
  ]));
  assert.match($("library-list").textContent, /Recusado.*só tem imagens.*versão 2 continua valendo.*Em análise.*não usa: ninguém sabe.*edição 2026 · só na unidade Norte.*Vale até 31\/01\/2027.*só quem cuida/s);
  await open(shelf([paper()], { curadoria: false, unidades: [] }));
  assert.deepEqual([...$("library").querySelectorAll("button")].filter((one) => !one.hidden && !one.closest("[hidden]")).map((one) => one.textContent), ["Procurar", "Abrir", "Atualizar"]);
});

test("a versão anterior só é dita em uso quando o assistente a usa", async () => {
  await open(shelf([paper({ situacao: "em_analise", versao: 3, no_chat: false })]));
  assert.match($("library-list").textContent, /versão 2 continua guardada, mas o assistente não a usa/);
  assert.doesNotMatch($("library-list").textContent, /continua valendo/);
});

test("a busca mostra o trecho como texto, com a referência, e abre o documento", async () => {
  await open(shelf([paper()]));
  routes.set(`GET ${SHELF}/busca`, { trechos: [
    { documento: "d1", referencia: "Procedimento da loja: Troca, versão 2, seção “Prazo”", texto: "7 dias <img src=x onerror=alert(1)>", exato: false, parecido: true },
    { documento: "d1", referencia: "Manual", texto: "W1", exato: true, parecido: false },
  ] });
  $("library-search").elements.texto.value = "prazo de troca";
  $("library-search").elements.tipo.value = "procedure";
  $("library-search").elements.texto.focus();
  await submit("library-search");
  assert.equal(calls.at(-1)[0], `GET ${SHELF}/busca?texto=prazo+de+troca&tipo=procedure`);
  assert.match($("library-found").textContent, /seção “Prazo”Assunto parecido7 dias <img.*Código exato/s);
  assert.equal($("library-found").querySelector("img"), null);
  assert.equal(document.activeElement.id, "library-found-title");
  const passages = [{ pagina: 3, secao: "Prazo", texto: "Sete dias." }];
  const versoes = [{ versao: 2, titulo: "Troca", edicao: null, situacao: "ready", motivo: null, enviada_em: "2026-12-29T12:00:00Z", por: null }];
  routes.set(`GET ${SHELF}/d1`, { documento: paper(), versoes, trechos: passages, tem_mais: true, paginas_sem_texto: [1, 2, 5] });
  await press("Abrir documento");
  assert.match($("library-open").textContent, /Escrito pela gerência.*Página 3 · Prazo.*Sete dias.*Versão 2, pronta, enviada por alguém que saiu/s);
  assert.match($("library-open").textContent, /Sem texto nas páginas 1, 2 e 5\. O que está em imagem ali não é lido/);
  await press("Mostrar mais", "library-open");
  assert.equal(calls.at(-1)[0], `GET ${SHELF}/d1?pagina=2`);
  await press("Fechar", "library-open");
  assert.deepEqual([$("library-open").hidden, document.activeElement.id], [true, "library-title"]);
  routes.set(`GET ${SHELF}/busca`, { trechos: [] });
  await submit("library-search");
  assert.match($("library-found").textContent, /Nenhum trecho encontrado.*pode não estar aqui/);
});

test("enviar manda só o que foi preenchido, com o arquivo sozinho no corpo", async () => {
  await open(shelf());
  await press("Adicionar documento");
  assert.equal(document.activeElement.id, "library-form-title");
  assert.match($("library-form-hint").textContent, /PDF ainda não está ativado/);
  assert.doesNotMatch($("library-form").elements.arquivo.accept, /pdf/);
  const fields = $("library-form").elements;
  Object.assign(fields.titulo, { value: "Política de troca" });
  fields.tipo.value = "procedure";
  fields.origem.value = "Gerência";
  fields.direito.value = "own";
  fields.modelos.value = "LAV-0012, LAV-0013; ";
  choose(new window.File(["texto"], "política.txt"));
  await submit("library-form");
  const [sent] = uploads;
  assert.equal(sent.path, `POST ${SHELF}`);
  assert.deepEqual(JSON.parse(decodeURIComponent(sent.headers["X-Documento"])), {
    tipo: "procedure", titulo: "Política de troca", origem: "Gerência", direito: "own", publico: "team", modelos: ["LAV-0012", "LAV-0013"], arquivo: "política.txt",
  });
  assert.equal(sent.shown, "Enviando… 50%");
  assert.deepEqual([$("library-form").hidden, $("library-loading").textContent], [true, ""]);
  assert.match($("library-said").textContent, /recebido/);
});

test("trocar diz que versão a tela mostrava, e uma recusa fica à vista", async () => {
  await open(shelf([paper({ aparelho: "lavadora", unidade: "Norte", id_unidade: "u1" })], { pdf: true }));
  await press("Trocar por outra versão");
  const fields = $("library-form").elements;
  assert.deepEqual([fields.titulo.value, fields.aparelho.value, fields.unidade.value], ["Troca <b>de peças</b>", "washing_machine", "u1"]);
  assert.match(fields.arquivo.accept, /pdf/);
  choose(new window.File([], "vazio.pdf"));
  await submit("library-form");
  assert.match($("library-error").textContent, /vazio ou passa de 10 MB/);
  answer = [409, { detail: "Outra pessoa mudou este documento." }];
  fields.titulo.value = "Meu título";
  routes.set(`GET ${SHELF}`, shelf([paper({ versao: 5, unidade: "Norte", id_unidade: "u1" })], { pdf: true }));
  choose(new window.File(["%PDF"], "novo.pdf"));
  await submit("library-form");
  assert.equal(uploads[0].path, `POST ${SHELF}/d1/versao`);
  assert.equal(JSON.parse(decodeURIComponent(uploads[0].headers["X-Documento"])).vista, 2);
  assert.deepEqual([$("library-error").textContent, $("library-form").hidden], ["Outra pessoa mudou este documento.", false]);
  // O que foi digitado fica, e enviar de novo já parte da versão que a lista mostra agora.
  assert.equal(fields.titulo.value, "Meu título");
  choose(new window.File(["%PDF"], "novo.pdf"));
  await submit("library-form");
  assert.equal(JSON.parse(decodeURIComponent(uploads[1].headers["X-Documento"])).vista, 5);
  await press("Cancelar", "library-form");
  assert.equal($("library-form").hidden, true);
});

test("um documento de uma unidade só passa a ser de todas quando a pessoa diz", async () => {
  await open(shelf([paper({ unidade: "Sul", id_unidade: "u9" })])); // a Sul foi desativada
  await press("Trocar por outra versão");
  const { unidade } = $("library-form").elements;
  assert.deepEqual([unidade.value, unidade.required, unidade.validity.valid], ["", true, false]);
  assert.match(unidade.options[0].textContent, /Sul foi desativada/);
  unidade.value = "todas";
  choose(new window.File(["texto"], "a.txt"));
  await submit("library-form");
  const about = JSON.parse(decodeURIComponent(uploads[0].headers["X-Documento"]));
  assert.deepEqual([about.todas, "unidade" in about], [true, false]);
  await open(shelf([paper()]));
  await press("Adicionar documento");
  assert.deepEqual([$("library-form").elements.unidade.value, $("library-form").elements.unidade.options.length], ["todas", 2]);
});

test("retirar pede confirmação e diz que o texto é apagado", async () => {
  await open(shelf([paper()]));
  routes.set(`POST ${SHELF}/d1/retirada`, { resultado: "feito" });
  agree = false;
  await press("Retirar");
  assert.equal(calls.filter(([route]) => route.startsWith("POST")).length, 0);
  assert.match(asked[0], /texto é apagado/);
  agree = true;
  await press("Retirar");
  assert.deepEqual(calls.findLast(([route]) => route.startsWith("POST")), [`POST ${SHELF}/d1/retirada`, { vista: 2 }]);
  await press("Ver retirados");
  assert.match(calls.at(-1)[0], /retirados=true/);
  assert.equal($("library-withdrawn").getAttribute("aria-pressed") ?? $("library-withdrawn").ariaPressed, "true");
});

test("mudar de empresa cancela o envio e não deixa nada na tela", async () => {
  await open(shelf([paper()]));
  await press("Adicionar documento");
  $("library-form").elements.titulo.value = "Segredo";
  choose(new window.File(["x"], "x.txt"));
  answer = null; // o envio fica no meio
  await submit("library-form");
  let stopped = false;
  const { abort } = uploads[0].on;
  uploads[0].on.abort = () => { stopped = true; abort(); };
  await open(shelf([]));
  assert.equal(stopped, true);
  assert.deepEqual([$("library-form").hidden, $("library-form").elements.titulo.value, $("library-loading").textContent], [true, "", ""]);
  assert.doesNotMatch($("library").textContent, /Troca/);
});

test("uma falha ao abrir é dita, e há como tentar de novo", async () => {
  await open({ httpStatus: 503, detail: "Banco indisponível." });
  assert.deepEqual([$("library-error").textContent, $("library").hidden], ["Banco indisponível.", false]);
  routes.set(`GET ${SHELF}`, shelf([paper()], { tem_mais: true }));
  await press("Atualizar");
  assert.match($("library-list").textContent, /Troca/);
  await press("Mostrar mais", "library-list");
  assert.equal(calls.at(-1)[0], `GET ${SHELF}?retirados=false&pagina=2`);
});
