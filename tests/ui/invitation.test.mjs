// Página real do convite (invitation.html + invitation.js) em um DOM simulado, sem rede.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

const HOSTILE = "<img src=x onerror=alert(1)>";
const OFFER = {
  empresa: HOSTILE, perfil: "manager", unidades: ["Centro", "Norte"], email: "iara@demo.example",
  valido_ate: "2026-12-26T15:30:00Z",
};

const html = await readFile(new URL("../../app/static/invitation.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://127.0.0.1:8000/convite" });
const { window } = dom;
const { document } = window;
after(() => window.close());

const calls = [];
let reply = () => ({ status: 200, body: OFFER });
globalThis.fetch = async (path, { method, body }) => {
  const sent = JSON.parse(body);
  // O código já precisa ter saído do endereço quando a primeira chamada acontece.
  calls.push({ method, path, sent, address: window.location.href });
  const { status, body: data } = await reply(path, sent);
  return { status, json: async () => { if (data === undefined) throw new Error("sem JSON"); return data; } };
};
Object.assign(globalThis, { window, document });
await import("../../app/static/invitation.js");

const $ = (id) => document.getElementById(id);
const visible = () => ["status", "closed", "invitation", "done"].filter((id) => !$(id).hidden);
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

async function openLink(code) {
  window.location.hash = code;
  await settle();
}
function choose(kind) {
  const option = document.querySelector(`[value="${kind}"]`);
  option.checked = true;
  option.dispatchEvent(new window.Event("change"));
}
async function submit(fields) {
  for (const [id, value] of Object.entries(fields)) $(id).value = value;
  $("invitation").dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
}

test("sem o código, a página explica e não chama a API", () => {
  assert.deepEqual(visible(), ["closed"]);
  assert.match($("closed-text").textContent, /link completo/);
  assert.equal(calls.length, 0);
});

test.describe("com um link", () => {
  beforeEach(async () => {
    calls.length = 0;
    reply = () => ({ status: 200, body: OFFER });
    await openLink("codigo-ficticio");
  });

  test("mostra o convite e tira o código do endereço antes de usá-lo", () => {
    assert.deepEqual(visible(), ["invitation"]);
    assert.deepEqual(calls, [{
      method: "POST", path: "/convites/consulta", sent: { codigo: "codigo-ficticio" },
      address: "http://127.0.0.1:8000/convite",
    }]);
    assert.equal($("company").textContent, HOSTILE); // como texto, e não como HTML
    assert.equal(document.querySelector("img"), null);
    assert.equal($("role").textContent, "Gerente");
    assert.equal($("units").textContent, "Centro, Norte");
    assert.match($("expires").textContent, /2026/);
    assert.equal($("email").value, OFFER.email);
    assert.equal(window.localStorage.length + window.sessionStorage.length, 0);
    assert.equal(document.cookie, "");
  });

  test("primeiro acesso: repete a senha, envia e limpa os campos", async () => {
    await submit({ name: "Iara", password: "uma frase longa", repeat: "outra frase" });
    assert.match($("error").textContent, /não são iguais/);
    assert.equal(calls.length, 1);

    let finish;
    reply = () => new Promise((resolve) => { finish = () => resolve({ status: 200, body: { resultado: "aceito" } }); });
    await submit({ repeat: "uma frase longa" });
    assert.equal($("accept").disabled, true); // um segundo clique não envia de novo
    assert.equal($("accept").textContent, "Confirmando…");
    finish();
    await settle();
    assert.deepEqual(calls[1].sent, {
      tipo: "primeiro_acesso", codigo: "codigo-ficticio", senha: "uma frase longa", nome: "Iara",
    });
    assert.deepEqual(visible(), ["done"]);
    assert.equal(document.activeElement, $("done-title"));
    assert.equal($("password").value + $("repeat").value + $("name").value, "");
    assert.equal($("accept").disabled, false);
  });

  test("conta existente: pede só a senha atual", async () => {
    choose("conta_existente");
    assert.equal($("name-row").hidden && $("repeat-row").hidden, true);
    assert.equal($("name").disabled && $("repeat").disabled, true);
    assert.equal($("password").autocomplete, "current-password");
    reply = () => ({ status: 403, body: { detail: "Não foi possível confirmar." } });
    await submit({ password: "minha senha atual" });
    assert.deepEqual(calls[1].sent, { tipo: "conta_existente", codigo: "codigo-ficticio", senha: "minha senha atual" });
    assert.equal($("error").textContent, "Não foi possível confirmar.");
    assert.deepEqual(visible(), ["invitation"]); // dá para tentar de novo
    choose("primeiro_acesso");
    assert.equal($("password").value + $("error").textContent, "");
    assert.equal($("name").disabled, false);
  });

  test("um convite que deixou de valer fecha o formulário", async () => {
    reply = () => ({ status: 410, body: { detail: "Este convite foi cancelado." } });
    await submit({ name: "Iara", password: "uma frase longa", repeat: "uma frase longa" });
    assert.deepEqual(visible(), ["closed"]);
    assert.equal($("closed-text").textContent, "Este convite foi cancelado.");
    assert.equal($("password").value, "");
  });

  test("falhas de rede e respostas inesperadas são explicadas", async () => {
    const fields = { name: "Iara", password: "uma frase longa", repeat: "uma frase longa" };
    reply = () => { throw new TypeError("rede"); };
    await submit(fields);
    assert.match($("error").textContent, /falar com a aplicação/);
    for (const answer of [{ status: 422, body: { detail: [{ msg: "x" }] } }, { status: 500 }]) {
      reply = () => answer;
      await submit(fields);
      assert.match($("error").textContent, /Confira os campos/);
    }
  });

  test("mostrar a senha vale só até abrir outro link", async () => {
    $("show").checked = true;
    $("show").dispatchEvent(new window.Event("change"));
    assert.equal($("password").type, "text");
    reply = () => ({ status: 200, body: { ...OFFER, empresa: "Outra", perfil: "novo", unidades: [] } });
    await openLink("outro-codigo");
    assert.equal($("password").type, "password");
    assert.equal($("company").textContent, "Outra");
    assert.equal($("role").textContent, "novo");
    assert.equal($("units-row").hidden, true);
  });

  test("a resposta de um link anterior é ignorada", async () => {
    let late;
    reply = (_, { codigo }) => (codigo === "lento"
      ? new Promise((resolve) => { late = () => resolve({ status: 410, body: { detail: "atrasada" } }); })
      : { status: 200, body: OFFER });
    await openLink("lento");
    assert.deepEqual(visible(), ["status"]);
    await openLink("rapido");
    late();
    await settle();
    assert.deepEqual(visible(), ["invitation"]);
  });
});
