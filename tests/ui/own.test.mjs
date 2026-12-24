// As sessões abertas e a troca do e-mail, na página real aberta pelo link que chega ao endereço novo.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, test } from "node:test";

import { JSDOM } from "jsdom";

const CODE = "codigo-ficticio-do-link";
const A = { id: "a", nome: "Loja A", perfil: "seller" };
const ANA = { etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa: A, empresas: [A], pode: ["chat"], impedimento: "Ainda não." };
const session = (id, more = {}) => ({ id, esta: false, completa: true, empresa: "Loja A", aberta_em: "2026-12-24T10:00:00Z", usada_em: "2026-12-24T11:00:00Z", ...more });
const refused = (httpStatus, motivo, detail = motivo, espera = undefined) => ({ httpStatus, motivo, detail, espera });

const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: `http://bling-ai.localhost:8000/novo-email#${CODE}`, pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() {
  this.open = false;
  this.dispatchEvent(new window.Event("close"));
};
const routes = new Map([["GET /sessao", refused(401, "sem_sessao")]]);
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  const route = `${method} ${path}`;
  calls.push({ route, body: body && JSON.parse(body), address: window.location.href });
  const reply = await routes.get(route);
  if (reply === undefined) throw new TypeError(`sem resposta: ${route}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => (Array.isArray(reply) ? reply : data) };
};
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
await import("../../app/static/app.js");
const $ = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const sent = (route) => calls.filter((call) => call.route === route).map(({ body }) => body);
async function click(id) {
  $(id).click();
  await settle();
}
async function submit(id) {
  $(id).dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
}
async function recheck() {
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
await settle();

test("o link espera a pessoa entrar, e o código não fica no endereço nem na página", async () => {
  assert.equal(calls[0].address, "http://bling-ai.localhost:8000/");
  assert.match($("notice").textContent, /Entre na sua conta, com o e-mail atual/);
  assert.equal($("sign-in").hidden, false);
  routes.set("POST /sessao", { etapa: "pronta" });
  routes.set("GET /sessao", ANA);
  $("email").value = "ana@demo.example";
  $("password").value = "uma frase de teste";
  await submit("sign-in");
  assert.deepEqual([$("use-email").hidden, $("use-email-current").textContent], [false, "ana@demo.example"]);
  assert.ok(!document.documentElement.outerHTML.includes(CODE));
  assert.equal(sent("POST /sessao/novo-email/confirmacao").length, 0);
});

test("sem resposta o link continua, e um clique troca o e-mail", async () => {
  await click("use-email-send");
  assert.deepEqual([$("use-email").hidden, /Não foi possível saber/.test($("use-email-error").textContent)], [false, true]);
  routes.set("POST /sessao/novo-email/confirmacao", { etapa: "pronta" });
  routes.set("GET /sessao", { ...ANA, email: "nova@demo.example" });
  await click("use-email-send");
  assert.deepEqual(sent("POST /sessao/novo-email/confirmacao"), [{ codigo: CODE }, { codigo: CODE }]);
  assert.equal($("use-email").hidden, true);
  assert.match($("notice").textContent, /E-mail trocado/);
  assert.equal($("account-email").textContent, "nova@demo.example");
});

test("pedir a troca, com a senha confirmada, e desistir", async () => {
  let answer;
  routes.set("GET /sessao/novo-email", new Promise((resolve) => { answer = resolve; }));
  await click("open-security");
  await click("security-email");
  assert.deepEqual([$("own-email-send").disabled, $("own-email-send").textContent], [true, "Carregando…"]);
  answer({ email: null, valido_ate: null });
  await settle();
  assert.equal($("own-email-send").disabled, false);
  assert.deepEqual([$("own-email").hidden, $("own-email-pending").hidden], [false, true]);
  $("own-email-new").value = "outra@demo.example";
  routes.set("POST /sessao/novo-email", refused(403, "confirmar_senha", "Confirme sua senha."));
  await submit("own-email");
  assert.equal($("confirm").open, true);
  routes.set("POST /sessao/confirmacao", { etapa: "pronta" });
  routes.set("POST /sessao/novo-email", { httpStatus: 202, resultado: "pedido" });
  $("confirm-password").value = "uma frase de teste";
  await submit("confirm-form");
  assert.deepEqual(sent("POST /sessao/novo-email"), [{ email: "outra@demo.example" }, { email: "outra@demo.example" }]);
  assert.deepEqual([$("own-email-pending").hidden, $("own-email-address").textContent], [false, "outra@demo.example"]);
  routes.set("POST /sessao/novo-email", refused(422, "senha_recusada", "Este já é o e-mail da sua conta."));
  await submit("own-email");
  assert.equal($("own-email-error").textContent, "Este já é o e-mail da sua conta.");
  routes.set("POST /sessao/novo-email/cancelamento", { resultado: "cancelado" });
  await click("own-email-cancel");
  assert.equal($("own-email-pending").hidden, true);
  assert.match($("notice").textContent, /continua o mesmo/);
  // Outro aparelho confirmou antes: a página não diz que o e-mail continua o mesmo.
  routes.set("POST /sessao/novo-email", { httpStatus: 202, resultado: "pedido" });
  await submit("own-email");
  routes.set("POST /sessao/novo-email/cancelamento", { resultado: "nada_a_cancelar" });
  await click("own-email-cancel");
  assert.match($("notice").textContent, /Não havia mais troca/);
  await click("own-email-back");
  assert.equal($("security").hidden, false);
});

test("ver e encerrar as próprias sessões", async () => {
  routes.set("GET /sessao/abertas", [session("1", { esta: true }), session("2", { empresa: null, completa: false }), session("3")]);
  await click("security-sessions");
  const lines = [...$("own-sessions-list").children];
  assert.match(lines[0].textContent, /^Este navegador/);
  assert.match(lines[1].textContent, /^Entrada incompleta/);
  assert.equal(lines[0].querySelector("button"), null);
  routes.set("POST /sessao/abertas/3/encerramento", { encerrada: false });
  routes.set("GET /sessao/abertas", [session("1", { esta: true })]);
  lines[2].querySelector("button").click();
  await settle();
  assert.equal($("own-sessions-list").children.length, 1);
  assert.equal($("notice").textContent, "Essa sessão já tinha terminado.");
  assert.match($("own-sessions-text").textContent, /Só este navegador/);
  routes.set("GET /sessao/abertas", refused(503, null, "O banco não respondeu."));
  await click("own-sessions-back");
  await click("security-sessions");
  assert.match($("own-sessions-error").textContent, /O banco não respondeu/);
});

test("sair apaga o que estava na tela", async () => {
  routes.set("GET /sessao", refused(401, "sessao_encerrada"));
  await recheck();
  assert.deepEqual([$("sign-in").hidden, $("own-sessions").hidden, $("own-email-address").textContent], [false, true, ""]);
});
