// Configurações na página real: nome, tema, Enviar com Enter, falhas e troca de pessoa no mesmo navegador.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, test } from "node:test";

import { JSDOM } from "jsdom";

const A = { id: "a", nome: "Loja A", perfil: "owner" };
const view = (more = {}) => ({
  etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa: A, empresas: [A], pode: ["chat", "pedidos"], impedimento: null,
  preferencias: { tema: "light", enter_envia: true }, ...more,
});
const refused = (httpStatus, motivo, detail = motivo) => ({ httpStatus, motivo, detail });

const html = await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/", pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() {
  this.open = false;
  this.dispatchEvent(new window.Event("close"));
};
const routes = new Map([["GET /sessao", refused(401, "sem_sessao")], ["GET /pedidos/vendas/situacoes", { situacoes: [] }]]);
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
window.localStorage.setItem("teseu-tema", "dark"); // a escolha de quem usa este navegador sem entrar
await import("../../app/static/theme.js");
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const sent = (route) => calls.filter((call) => call.route === route).map(({ body }) => body);
const theme = () => document.documentElement.dataset.theme;
const card = (value) => $("theme-cards").querySelector(`[value="${value}"]`);
const NAME = "POST /sessao/nome";
const PREFERENCES = "POST /sessao/preferencias";
async function click(target) {
  (typeof target === "string" ? $(target) : target).click();
  await settle();
}
async function submit(id) {
  $(id).dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
}
async function enter(who) {
  routes.set("POST /sessao", { etapa: "pronta" });
  routes.set("GET /sessao", who);
  $("email").value = who.email;
  $("password").value = "uma frase de teste";
  await submit("sign-in");
}
async function leave() {
  routes.set("POST /sessao/saida", { resultado: "encerrada" });
  await click("leave");
}
async function recheck() {
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
await settle();

test("o tema da conta vale ao entrar, e o do navegador fica guardado à parte", async () => {
  assert.deepEqual([theme(), $("theme").hidden], ["dark", false]);
  await enter(view());
  assert.deepEqual([theme(), $("theme").hidden], ["light", true]);
  assert.equal(window.localStorage.getItem("teseu-tema"), "dark");
});

test("a janela abre na categoria pedida, leva o foco ao título e volta à página", async () => {
  await click("open-profile");
  assert.deepEqual([$("settings").open, $("profile").hidden, document.activeElement.id], [true, false, "profile-title"]);
  assert.deepEqual([$("profile-email").textContent, $("profile-company").textContent, $("profile-role").textContent], ["ana@demo.example", "Loja A", "Proprietário"]);
  await click("settings-general");
  assert.deepEqual([$("general").hidden, $("profile").hidden, $("settings-general").getAttribute("aria-current")], [false, true, "page"]);
  // Quem percorre o seletor com as setas continua nele.
  $("settings-area").focus();
  $("settings-area").value = "security";
  $("settings-area").dispatchEvent(new window.Event("change"));
  assert.deepEqual([$("security").hidden, document.activeElement.id], [false, "settings-area"]);
  await click("settings-close");
  assert.deepEqual([$("settings").open, $("chat").hidden], [false, false]);
  await click("open-settings");
  $("settings").close(); // como a tecla Escape
  await recheck();
  assert.equal($("settings").open, false);
});

test("o nome salvo muda o perfil, a saudação e o menu juntos", async () => {
  await click("open-profile");
  routes.set(NAME, refused(422, null, "O nome precisa ter de 2 a 120 caracteres."));
  $("profile-name").value = "A";
  await submit("profile");
  assert.deepEqual([$("profile-name").value, $("profile-name").getAttribute("aria-invalid"), document.activeElement.id], ["A", "true", "profile-name"]);
  assert.match($("profile-error").textContent, /de 2 a 120/);
  assert.deepEqual([$("chat-title").textContent, $("profile-status").textContent], ["Olá, Ana!", ""]);
  $("profile-name").value = " Bia Souza ";
  routes.set(NAME, { nome: "Bia Souza" });
  routes.set("GET /sessao", view({ nome: "Bia Souza" }));
  await submit("profile");
  assert.deepEqual(sent(NAME).at(-1), { nome: "Bia Souza", nome_atual: "Ana" });
  assert.deepEqual(
    [$("profile-current").textContent, $("chat-title").textContent, $("account-name").textContent, $("account-initials").textContent, $("profile-name").value],
    ["Bia Souza", "Olá, Bia!", "Bia Souza", "BS", "Bia Souza"]);
  assert.deepEqual([$("profile-status").textContent, $("profile-name").hasAttribute("aria-invalid")], ["Nome salvo.", false]);
});

test("um nome mudado em outro acesso aparece antes de a pessoa decidir de novo", async () => {
  $("profile-name").value = "Bia Lima";
  routes.set("GET /sessao", view({ nome: "Bia Alves" }));
  await recheck(); // a conferência automática não apaga o que está escrito
  assert.deepEqual([$("profile-name").value, $("profile-current").textContent], ["Bia Lima", "Bia Alves"]);
  routes.set(NAME, refused(409, null, "Seu nome foi alterado em outro acesso."));
  await submit("profile");
  assert.equal(sent(NAME).at(-1).nome_atual, "Bia Souza");
  assert.deepEqual([$("profile-name").value, $("profile-error").textContent], ["Bia Lima", "Seu nome foi alterado em outro acesso."]);
  routes.set(NAME, { nome: "Bia Lima" });
  await submit("profile");
  assert.equal(sent(NAME).at(-1).nome_atual, "Bia Alves");
  assert.equal($("chat-title").textContent, "Olá, Bia!");
});

test("sem resposta, só o servidor diz se o nome foi salvo, e nada é enviado de novo", async () => {
  const before = sent(NAME).length;
  $("profile-name").value = "Bia Reis";
  routes.delete(NAME);
  routes.set("GET /sessao", view({ nome: "Bia Lima" }));
  await submit("profile");
  assert.deepEqual([$("profile-status").textContent, $("profile-name").value, $("profile-current").textContent], ["", "Bia Reis", "Bia Lima"]);
  assert.match($("profile-error").textContent, /Não foi possível saber/);
  routes.set("GET /sessao", view({ nome: "Bia Reis" }));
  await submit("profile");
  assert.deepEqual([$("profile-status").textContent, $("profile-error").textContent], ["Nome salvo.", ""]);
  assert.equal(sent(NAME).length, before + 2);
  await click("settings-close");
});

test("o tema muda na hora, e volta se o servidor recusar", async () => {
  await click("open-settings");
  let answer;
  routes.set(PREFERENCES, new Promise((resolve) => { answer = resolve; }));
  await click(card("dark"));
  assert.deepEqual([theme(), $("general-status").textContent], ["dark", "Salvando…"]);
  answer({ tema: "dark", enter_envia: true });
  await settle();
  assert.deepEqual([theme(), $("general-status").textContent], ["dark", "Preferências salvas."]);
  assert.deepEqual(sent(PREFERENCES), [{ tema: "dark" }]);
  for (const failure of [refused(503, null, "O banco não respondeu."), undefined]) {
    routes.set(PREFERENCES, failure);
    routes.set("GET /sessao", view({ preferencias: { tema: "dark", enter_envia: true } }));
    await click(card("light"));
    assert.deepEqual([theme(), card("dark").checked, $("general-status").textContent], ["dark", true, ""]);
    assert.match($("general-error").textContent, /voltou à última que foi salva/);
  }
});

test("duas escolhas seguidas chegam as duas ao servidor", async () => {
  const before = sent(PREFERENCES).length;
  let answer;
  routes.set(PREFERENCES, new Promise((resolve) => { answer = resolve; }));
  card("auto").click();
  $("enter-sends").click();
  await settle();
  assert.deepEqual([$("enter-sends").checked, card("auto").checked], [false, true]);
  routes.set(PREFERENCES, { tema: "auto", enter_envia: false });
  answer({ tema: "auto", enter_envia: true });
  await settle();
  assert.deepEqual(sent(PREFERENCES).slice(before), [{ tema: "auto" }, { tema: "auto", enter_envia: false }]);
  assert.deepEqual([theme(), $("enter-sends").checked], ["auto", false]);
  assert.match($("enter-help").textContent, /O Enter pula uma linha/);
  await click("settings-close");
});

test("com a preferência desligada, o Enter pula uma linha e o botão ainda envia", async () => {
  const press = () => {
    const event = new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
    $("question").dispatchEvent(event);
    return event.defaultPrevented;
  };
  assert.equal(press(), false);
  routes.set("GET /sessao", view({ preferencias: { tema: "auto", enter_envia: true } }));
  await recheck();
  assert.equal(press(), true);
});

test("outra pessoa no mesmo navegador não recebe nada da anterior", async () => {
  await click("open-profile");
  $("profile-name").value = "um rascunho";
  await leave();
  assert.deepEqual([$("settings").open, theme(), window.localStorage.length], [false, "dark", 1]);
  await enter(view({ nome: "Davi", email: "davi@demo.example", preferencias: { tema: "light", enter_envia: true } }));
  assert.deepEqual([theme(), $("enter-sends").checked, $("profile-name").value, $("profile-current").textContent], ["light", true, "Davi", "Davi"]);
});

test("o navegador só guarda palavras de tema", () => {
  for (let index = 0; index < window.localStorage.length; index++) {
    const key = window.localStorage.key(index);
    assert.ok(["teseu-tema", "teseu-tema-conta"].includes(key), key);
    assert.ok(["light", "dark", "auto"].includes(window.localStorage.getItem(key)));
  }
});

test("sessão encerrada durante a gravação fecha a janela, sem dizer que salvou", async () => {
  await click("open-settings");
  routes.set(PREFERENCES, refused(401, "sessao_encerrada"));
  routes.set("GET /sessao", refused(401, "sessao_encerrada"));
  await click(card("dark"));
  assert.deepEqual([$("settings").open, $("sign-in").hidden, $("general-status").textContent, $("sign-in-error").textContent], [false, false, "", ""]);
  assert.match($("notice").textContent, /Sua sessão foi encerrada/);
});
