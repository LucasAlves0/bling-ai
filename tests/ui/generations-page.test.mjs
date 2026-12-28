// A página real (index.html + app.js) quando a pessoa vai a outra empresa e volta, ou sai e entra de novo, com algo a
// caminho. A API é simulada, sem rede, e cada resposta é solta à mão.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

const OLD = "Peça da geração 1";
const dom = new JSDOM(await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8"), { url: "http://bling-ai.localhost:8000/" });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() { this.open = false; };

let here; // o que o servidor sabe da sessão
const waiting = []; // os pedidos presos, por ordem de chegada
let held = () => false;
const calls = [];
const company = (id) => ({ id, nome: `Loja ${id.toUpperCase()}`, perfil: "owner" });
const answers = {
  "/sessao": () => here,
  "/auth/bling/status": () => ({ status: "succeeded", error: null }),
  "/pedidos/vendas/situacoes": () => ({ id_modulo: 20, situacoes: [{ id: 9, nome: "Atendido" }] }),
  "/pedidos/vendas/periodos": () => ({ periodos: [] }),
  "/produtos/situacao": () => ({ pode_consultar: true, unidades: [], depositos: [], geral: true, motivo: null }),
  "/conversas": () => ({ fixadas: [], recentes: [], proximo: null }),
  "/assistente/modelos": () => ({ ligado: true, modelos: [], anexos: true }),
};
const reply = (status, data) => ({ ok: status < 400, status, json: async () => data });
window.fetch = async (path, { method = "GET", headers = {} } = {}) => {
  const [route] = path.split("?");
  calls.push([`${method} ${route}`, headers["Teseu-Contexto"]]);
  if (held(route)) return new Promise((resolve, reject) => { waiting.push({ route, resolve: (status, data) => resolve(reply(status, data)), reject }); });
  return reply(200, answers[route]?.() ?? {});
};
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();

const $ = (id) => document.getElementById(id);
const settle = async () => { for (let n = 0; n < 20; n += 1) await new Promise((resolve) => setImmediate(resolve)); };
const session = (id, contexto) => ({
  etapa: "pronta", nome: "Ana", email: "ana@demo.example", contexto, impedimento: null, unidades: [],
  pode: ["bling", "pedidos", "faturamento", "chat", "estoque", "conversas"], empresa: company(id), empresas: [company("a"), company("b")],
});
// O que o navegador faz quando a aba volta a ser vista: a página pergunta de novo onde está.
async function arrive(next) {
  here = next;
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
Object.defineProperty(document, "visibilityState", { get: () => "visible" });
here = session("a", "a1");
await import("../../app/static/app.js");
await settle();

beforeEach(async () => {
  held = () => false;
  waiting.length = 0;
  await arrive(session("b", `volta-${calls.length}`));
  await arrive(session("a", "a1"));
  calls.length = 0;
});

const PATHS = { "A → B → A": [["b", "b2"], ["a", "a3"]], "A → B → A sem a aba ter visto B": [["a", "a3"]] };
for (const [name, path] of Object.entries(PATHS)) {
  test(`${name}: a pergunta feita antes não aparece na conversa rápida, nem com sucesso, nem com erro`, async () => {
    for (const [status, data] of [[200, { resposta: OLD, consulta: null, total: null }], [502, { detail: OLD }]]) {
      held = (route) => route === "/chat";
      $("question").value = "Pedidos de 01/12/2026";
      $("question").form.dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
      await settle();
      const one = waiting.pop();
      assert.equal(one?.route, "/chat", "a pergunta foi enviada");
      for (const step of path) await arrive(session(...step));
      one.resolve(status, data);
      await settle();
      assert.doesNotMatch(document.body.textContent, new RegExp(OLD));
      held = () => false;
      await arrive(session("b", "b9"));
      await arrive(session("a", "a1"));
    }
  });
}

test("sair e entrar de novo com o arquivo esperando a conversa: nada é enviado, e nenhum erro sobra", async () => {
  held = (route) => route === "/conversas";
  Object.defineProperty($("talk-files"), "files", { value: [new window.File(["x"], "foto.png", { type: "image/png" })], configurable: true });
  $("talk-files").dispatchEvent(new window.Event("change"));
  await settle();
  const one = waiting.find(({ route }) => route === "/conversas");
  assert.ok(one, "a conversa foi pedida");
  held = () => false;
  await arrive({ ...session("b", "outra"), etapa: "empresa", empresa: null });
  await arrive(session("a", "sessao-2"));
  one.resolve(200, { id: "c1" });
  await settle();
  assert.deepEqual([$("talk-drafts").textContent, calls.filter(([call]) => call.includes("/anexos"))], ["", []]);
  assert.doesNotMatch(document.body.textContent, /Não foi possível começar a conversa/);
});

test("uma sessão nova na mesma empresa diz de novo em qual computador está", async () => {
  const asked = () => calls.filter(([call]) => call === "POST /sessao/computador").map(([, context]) => context);
  await arrive(session("a", "a1"));
  assert.deepEqual(asked(), [], "na mesma geração, uma vez basta");
  await arrive(session("a", "sessao-2"));
  assert.deepEqual(asked(), ["sessao-2"]);
});
