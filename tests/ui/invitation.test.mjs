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
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/convite" });
const { window } = dom;
const { document } = window;
after(() => window.close());

const calls = [];
let reply = () => ({ status: 200, body: OFFER });
globalThis.fetch = async (path, { method, body, signal }) => {
  assert.ok(signal instanceof AbortSignal); // toda chamada tem um prazo
  const sent = JSON.parse(body);
  // O código já precisa ter saído do endereço quando a primeira chamada acontece.
  calls.push({ method, path, sent, address: window.location.href });
  const { status, body: data, wait } = await reply(path, sent);
  const headers = new Headers(wait ? { "Retry-After": wait } : {});
  return { status, headers, json: async () => { if (data === undefined) throw new Error("sem JSON"); return data; } };
};
Object.assign(globalThis, { window, document });
await import("../../app/static/invitation.js");

const $ = (id) => document.getElementById(id);
const visible = () => ["status", "unavailable", "closed", "invitation", "done"].filter((id) => !$(id).hidden);
const settle = (ms = 20) => new Promise((resolve) => setTimeout(resolve, ms));
// A contagem é de um segundo, mas uma máquina ocupada atrasa o relógio: espera pelo botão, com um prazo.
const enabled = async (button) => { for (let n = 0; button.disabled && n < 100; n++) await settle(50); };
const drop = () => { throw new TypeError("rede"); };
const stored = () => window.localStorage.length + window.sessionStorage.length + document.cookie.length;

async function openLink(code) {
  window.location.hash = code;
  await settle();
}
function choose(kind) {
  const option = document.querySelector(`[value="${kind}"]`);
  option.checked = true;
  option.dispatchEvent(new window.Event("change"));
}
const FIRST = { name: "Iara", password: "uma frase longa", repeat: "uma frase longa" };
async function submit(fields = {}) {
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
      address: "http://bling-ai.localhost:8000/convite",
    }]);
    assert.equal($("company").textContent, HOSTILE); // como texto, e não como HTML
    assert.equal(document.querySelector("img"), null);
    assert.equal($("role").textContent, "Gerente");
    assert.equal($("units").textContent, "Centro, Norte");
    assert.match($("expires").textContent, /2026/);
    assert.equal($("email").value, OFFER.email);
    // O campo serve só ao gerenciador de senhas. O texto quebra a linha, e um campo cortaria um e-mail longo.
    assert.deepEqual([$("invited").textContent, $("email").tabIndex], [OFFER.email, -1]);
    assert.equal(document.activeElement, $("invitation-title"));
    assert.equal(stored(), 0);
  });

  test("primeiro acesso: repete a senha, envia e limpa os campos", async () => {
    await submit({ ...FIRST, repeat: "outra frase" });
    assert.match($("error").textContent, /não são iguais/);
    assert.equal(document.activeElement, $("repeat"));
    assert.equal($("repeat").getAttribute("aria-invalid"), "true");
    assert.equal(calls.length, 1);

    let finish;
    reply = () => new Promise((resolve) => { finish = () => resolve({ status: 200, body: { resultado: "aceito" } }); });
    await submit({ repeat: "uma frase longa" });
    assert.equal($("accept").disabled, true); // um segundo clique não envia de novo
    assert.equal($("accept").textContent, "Confirmando…");
    await submit(); // nem a tecla Enter
    assert.equal(calls.length, 2);
    assert.equal($("repeat").hasAttribute("aria-invalid"), false);
    finish();
    await settle();
    assert.deepEqual(calls[1].sent, {
      tipo: "primeiro_acesso", codigo: "codigo-ficticio", senha: "uma frase longa", nome: "Iara",
    });
    assert.deepEqual(visible(), ["done"]);
    assert.equal(document.querySelector('#done a').getAttribute('href'), '/'); // daqui, entra com a própria senha
    assert.equal(document.activeElement, $("done-title"));
    assert.equal($("password").value + $("repeat").value + $("name").value, "");
    assert.equal($("accept").disabled, false);
  });

  test("conta existente: pede só a senha atual", async () => {
    choose("conta_existente");
    assert.equal($("name-row").hidden && $("repeat-row").hidden, true);
    assert.equal($("name").disabled && $("repeat").disabled, true);
    assert.equal($("password").autocomplete, "current-password");
    assert.equal($("password").hasAttribute("aria-describedby"), false); // a orientação é de quem cria
    reply = () => ({ status: 403, body: { detail: "Não foi possível confirmar." } });
    await submit({ password: "minha senha atual" });
    assert.deepEqual(calls[1].sent, { tipo: "conta_existente", codigo: "codigo-ficticio", senha: "minha senha atual" });
    assert.equal($("error").textContent, "Não foi possível confirmar.");
    assert.deepEqual(visible(), ["invitation"]); // dá para tentar de novo
    assert.equal(document.activeElement, $("error"));
    $("name").value = "Iara";
    choose("primeiro_acesso");
    assert.equal($("password").value + $("repeat").value + $("error").textContent, "");
    assert.equal($("name").value, "Iara"); // só as senhas são apagadas na troca
    assert.equal($("name").disabled, false);
    assert.equal($("password").getAttribute("aria-describedby"), "password-help");
  });

  test("conta com segundo fator: o campo do código só aparece quando o servidor pede", async () => {
    choose("conta_existente");
    assert.equal($("factor-row").hidden, true);
    reply = () => ({ status: 403, body: { detail: "Digite o código.", motivo: "segundo_fator" } });
    await submit({ password: "a senha atual" });
    assert.deepEqual([visible(), $("factor-row").hidden, $("error").textContent], [["invitation"], false, "Digite o código."]);
    assert.equal(document.activeElement.id, "factor");
    reply = () => ({ status: 200, body: { empresa: "Loja" } });
    await submit({ password: "a senha atual", factor: " 123456 " });
    assert.equal(calls.at(-1).sent.codigo_autenticador, "123456");
    assert.deepEqual([visible(), $("factor").value], [["done"], ""]);
  });

  test("um convite que deixou de valer fecha o formulário", async () => {
    reply = () => ({ status: 410, body: { detail: "Este convite foi cancelado." } });
    await submit(FIRST);
    assert.deepEqual(visible(), ["closed"]);
    assert.equal(document.activeElement, $("closed-title"));
    assert.equal($("closed-text").textContent, "Este convite foi cancelado.");
    assert.equal($("password").value, "");
  });

  test("o tamanho da senha é conferido como no servidor, sem gastar uma chamada", async () => {
    // "é" digitado como letra e acento separados vale um; um emoji também, embora ocupe dois no JavaScript.
    for (const [password, size] of [["quatorze letra", 14], ["e\u0301".repeat(14), 14], ["🔑".repeat(129), 129]]) {
      await submit({ ...FIRST, password, repeat: password });
      assert.match($("error").textContent, new RegExp(`15 a 128 caracteres.*tem ${size}\\.`));
      assert.equal(document.activeElement, $("password"));
    }
    assert.equal(calls.length, 1);
    await submit({ ...FIRST, password: "🔑".repeat(128), repeat: "🔑".repeat(128) });
    assert.equal(calls.length, 2);
  });

  test("um aceite sem resposta não é repetido sozinho nem dado como recusado", async () => {
    const lost = [drop, () => ({ status: 503, body: { detail: "x" } }), () => ({ status: 500 }), () => ({ status: 200 })];
    for (const [number, answer] of lost.entries()) {
      reply = answer;
      await submit(FIRST);
      assert.match($("error").textContent, /Não foi possível saber se o cadastro foi concluído/);
      assert.equal(calls.length, number + 2); // uma chamada por confirmação da pessoa
      assert.deepEqual(visible(), ["invitation"]);
      assert.equal($("accept").disabled, false);
    }
    reply = () => ({ status: 410, body: { detail: "Este convite já foi utilizado." } });
    await submit(); // tinha dado certo: a pessoa repete e é avisada
    assert.equal($("closed-text").textContent, "Este convite já foi utilizado.");
  });

  test("um campo recusado pelo servidor é explicado", async () => {
    reply = () => ({ status: 422, body: { detail: [{ msg: "x" }] } });
    await submit(FIRST);
    assert.match($("error").textContent, /Confira os campos/);
  });

  test("a espera pedida pelo servidor segura o botão de aceitar", async () => {
    for (const status of [429, 503]) {
      reply = () => ({ status, wait: "1", body: { detail: "Espere um pouco." } });
      await submit(FIRST);
      assert.equal($("error").textContent, "Espere um pouco."); // recusado antes de começar
      assert.equal($("accept").disabled, true);
      assert.equal($("accept").textContent, "Aceitar convite em 1 s");
      await enabled($("accept"));
      assert.equal($("accept").disabled, false);
      assert.equal($("accept").textContent, "Aceitar convite");
    }
    assert.equal(calls.length, 3);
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

  test("a consulta que falhou é refeita quando a conexão volta", async () => {
    const lost = () => { throw new window.DOMException("prazo", "TimeoutError"); };
    const failures = [drop, lost, () => ({ status: 503, body: { detail: "Banco de dados indisponível." } }), () => ({ status: 200 })];
    for (const failure of failures) {
      calls.length = 0;
      reply = failure;
      await openLink("codigo-guardado");
      assert.deepEqual(visible(), ["unavailable"]);
      assert.equal(document.activeElement, $("unavailable-title"));
      assert.match($("unavailable").textContent, /abra de novo o link original/);
      assert.equal(window.location.href, "http://bling-ai.localhost:8000/convite"); // o código não volta ao endereço
      assert.equal(stored(), 0);
      $("retry").click(); // ainda sem conexão
      await settle();
      assert.deepEqual(visible(), ["unavailable"]);
      assert.equal($("retry").disabled, false);
      reply = () => ({ status: 200, body: OFFER });
      $("retry").click();
      await settle();
      assert.deepEqual(visible(), ["invitation"]);
      assert.equal(document.activeElement, $("invitation-title"));
      assert.deepEqual(calls.map(({ sent }) => sent), Array(3).fill({ codigo: "codigo-guardado" }));
    }
    await submit(FIRST); // e o aceite usa o código que ficou na memória
    assert.equal(calls[3].sent.codigo, "codigo-guardado");
  });

  test("cliques repetidos fazem uma consulta só", async () => {
    reply = drop;
    await openLink("codigo-ficticio");
    calls.length = 0;
    let finish;
    reply = () => new Promise((resolve) => { finish = () => resolve({ status: 200, body: OFFER }); });
    for (let click = 0; click < 3; click++) $("retry").click();
    await settle();
    assert.equal(calls.length, 1);
    assert.equal($("retry").textContent, "Tentando…");
    finish();
    await settle();
    assert.deepEqual(visible(), ["invitation"]);
  });

  test("a espera pedida na consulta é respeitada, sem nova tentativa automática", async () => {
    reply = () => ({ status: 429, wait: "1", body: { detail: "Muitos pedidos. Espere." } });
    await openLink("codigo-ficticio");
    assert.equal($("unavailable-text").textContent, "Muitos pedidos. Espere.");
    assert.equal($("retry").textContent, "Tentar novamente em 1 s");
    calls.length = 0;
    $("retry").click();
    await enabled($("retry"));
    assert.equal(calls.length, 0);
    assert.equal($("retry").disabled, false);
    // Um prazo que não é um número de segundos não trava o botão.
    reply = () => ({ status: 503, wait: "Wed, 23 Dec 2026 10:00:00 GMT" });
    $("retry").click();
    await settle();
    assert.match($("unavailable-text").textContent, /problema temporário/);
    assert.equal($("retry").disabled, false);
  });

  test("um encerramento definitivo descarta o código", async () => {
    reply = drop;
    await openLink("codigo-ficticio");
    reply = () => ({ status: 410, body: { detail: "Este convite venceu." } });
    $("retry").click();
    await settle();
    assert.deepEqual(visible(), ["closed"]);
    assert.equal($("closed-text").textContent, "Este convite venceu.");
    calls.length = 0;
    $("retry").click(); // escondido, e sem código para enviar
    await settle();
    assert.equal(calls.filter(({ sent }) => sent.codigo).length, 0);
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
