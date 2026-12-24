// Página real da recuperação (password.html + password.js) em um DOM simulado, sem rede.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

const html = await readFile(new URL("../../app/static/password.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/redefinir-senha" });
const { window } = dom;
const { document } = window;
after(() => window.close());

const calls = [];
let reply = () => ({ status: 200, body: {} });
globalThis.fetch = async (path, { body, signal }) => {
  assert.ok(signal instanceof AbortSignal); // toda chamada tem um prazo
  calls.push({ path, sent: JSON.parse(body), address: window.location.href });
  const { status, body: data, wait } = await reply(path);
  const headers = new Headers(wait ? { "Retry-After": wait } : {});
  return { status, headers, json: async () => { if (data === undefined) throw new Error("sem JSON"); return data; } };
};
Object.assign(globalThis, { window, document });
await import("../../app/static/password.js");

const $ = (id) => document.getElementById(id);
const PANELS = ["status", "request", "asked", "unavailable", "closed", "reset", "done"];
const visible = () => PANELS.filter((id) => !$(id).hidden).join();
const settle = (ms = 20) => new Promise((resolve) => setTimeout(resolve, ms));
const drop = () => { throw new TypeError("rede"); };
const refused = (status, motivo, detail, wait) => () => ({ status, wait, body: { motivo, detail } });
const LONG = "uma frase bem longa";

async function openLink(code, segundo_fator = false) {
  reply = () => ({ status: 200, body: { email: "ana@demo.example", segundo_fator } });
  window.location.hash = code;
  await settle();
}
async function submit(form, fields = {}) {
  for (const [id, value] of Object.entries(fields)) $(id).value = value;
  $(form).dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
}

test("sem o código, a página oferece o pedido", () => {
  assert.equal(visible(), "request");
  assert.equal(calls.length, 0);
});

test.describe("pedir o link", () => {
  beforeEach(() => {
    calls.length = 0;
    $("closed-ask").click();
  });

  test("a resposta não diz se a conta existe", async () => {
    reply = () => ({ status: 202, body: { resultado: "pedido" } });
    await submit("request", { address: "ana@demo.example" });
    assert.deepEqual(calls[0].sent, { email: "ana@demo.example" });
    assert.equal(visible(), "asked");
    assert.match($("asked").textContent, /Se houver uma conta/);
    assert.equal($("ask-again").disabled, true); // o servidor ignora outro pedido no mesmo minuto
  });

  test("um pedido sem resposta não é dado como feito", async () => {
    reply = drop;
    await submit("request", { address: "ana@demo.example" });
    assert.deepEqual([visible(), $("ask").disabled], ["request", false]);
    assert.match($("request-error").textContent, /conexão/);
    reply = refused(422, undefined, undefined);
    await submit("request");
    assert.match($("request-error").textContent, /Confira o e-mail/);
    reply = refused(429, "aguardar", "Espere.", 30);
    await submit("request");
    assert.deepEqual([$("request-error").textContent, $("ask").disabled], ["Espere.", true]);
  });
});

test.describe("com um link", () => {
  beforeEach(async () => {
    calls.length = 0;
    await openLink("codigo-ficticio");
  });

  test("tira o código do endereço antes de usá-lo e troca a senha", async () => {
    assert.equal(visible(), "reset");
    assert.deepEqual(calls[0], {
      path: "/senha/consulta", sent: { codigo: "codigo-ficticio" },
      address: "http://bling-ai.localhost:8000/redefinir-senha",
    });
    assert.deepEqual([$("email").value, $("reset-account").textContent, $("factor").disabled], ["ana@demo.example", "ana@demo.example", true]);
    reply = () => ({ status: 200, body: { resultado: "trocada" } });
    await submit("reset", { password: LONG, repeat: LONG });
    assert.deepEqual(calls[1].sent, { codigo: "codigo-ficticio", nova_senha: LONG });
    assert.deepEqual([visible(), $("password").value], ["done", ""]);
    assert.equal(window.localStorage.length + window.sessionStorage.length + document.cookie.length, 0);
  });

  test("os erros da própria senha não chegam ao servidor", async () => {
    await submit("reset", { password: "curta", repeat: "curta" });
    assert.match($("error").textContent, /15 a 128/);
    await submit("reset", { password: LONG, repeat: "outra" });
    assert.match($("error").textContent, /não são iguais/);
    assert.equal(calls.length, 1);
    reply = refused(422, "senha_fraca", "Esta senha é muito comum.");
    await submit("reset", { password: LONG, repeat: LONG });
    assert.equal(document.activeElement.id, "password");
  });

  test("com o segundo fator, o código vai junto, e um erro limpa só ele", async () => {
    await openLink("outro-codigo", true);
    assert.equal($("factor-row").hidden, false);
    reply = refused(403, "codigo_recusado", "Código incorreto.");
    await submit("reset", { password: LONG, repeat: LONG, factor: " 123456 " });
    assert.equal(calls.at(-1).sent.codigo_autenticador, "123456");
    assert.deepEqual([$("factor").value, $("password").value, visible()], ["", LONG, "reset"]);
  });

  test("o fator ativado depois de abrir a página aparece na recusa", async () => {
    reply = refused(403, "segundo_fator", "Digite também um código.");
    await submit("reset", { password: LONG, repeat: LONG });
    assert.deepEqual([$("factor-row").hidden, document.activeElement.id], [false, "factor"]);
  });

  test("sem resposta, a página não diz que trocou nem que falhou", async () => {
    reply = drop;
    await submit("reset", { password: LONG, repeat: LONG });
    assert.equal(visible(), "reset");
    assert.match($("error").textContent, /Não foi possível saber/);
    assert.equal(calls.length, 2); // não repete sozinha
  });

  test("um link usado leva a outro pedido", async () => {
    reply = refused(410, "link_recusado", "Este link já foi usado.");
    await submit("reset", { password: LONG, repeat: LONG });
    assert.deepEqual([visible(), $("closed-text").textContent], ["closed", "Este link já foi usado."]);
    $("closed-ask").click();
    assert.equal(visible(), "request");
  });

  test("mostrar a senha vale para os dois campos, e sair da página os limpa", () => {
    $("show").checked = true;
    $("show").dispatchEvent(new window.Event("change"));
    assert.deepEqual([$("password").type, $("repeat").type], ["text", "text"]);
    $("password").value = LONG;
    window.dispatchEvent(new window.Event("pagehide"));
    assert.deepEqual([$("password").value, $("password").type], ["", "password"]);
  });
});

test("a consulta que falhou é refeita quando a pessoa pede", async () => {
  reply = drop;
  window.location.hash = "mais-um";
  await settle();
  assert.equal(visible(), "unavailable");
  reply = () => ({ status: 200, body: { email: "ana@demo.example", segundo_fator: false } });
  $("retry").click();
  await settle();
  assert.equal(visible(), "reset");
});
