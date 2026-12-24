// O segundo fator na página real: entrar com o código, cadastrar, guardar os códigos e trocar de aparelho.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

const KEY = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
const CODES = ["AAAA-BBBB-CCCC-DDDD-EEEE-FFFF", "GGGG-HHHH-IIII-JJJJ-KKKK-LLLL"];
const A = { id: "a", nome: "Loja A", perfil: "owner" };
const ON = { ativo: true, obrigatorio: true, codigos_restantes: 10, codigos_guardados: true };
const ANA = { etapa: "pronta", nome: "Ana", email: "ana@demo.example", empresa: A, empresas: [A], pode: ["bling", "pedidos", "faturamento", "chat"], impedimento: null, fator: ON };
const at = (etapa, fator = ON) => ({ ...ANA, etapa, empresa: null, empresas: [], fator });
const refused = (httpStatus, motivo, detail = motivo, espera = undefined) => ({ httpStatus, motivo, detail, espera });
const NOBODY = refused(401, "sem_sessao");
const NEW_KEY = { chave: KEY, qr: { lado: 33, tracado: "M4 4h7v1h-7z" } };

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

const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  const route = `${method} ${path.split("?")[0]}`;
  calls.push({ route, body: body && JSON.parse(body) });
  let reply = routes.get(route);
  if (typeof reply === "function") reply = reply();
  reply = await reply;
  if (reply === undefined || reply === "offline") throw new TypeError(`sem resposta: ${route}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
};
routes.set("GET /sessao", NOBODY);
routes.set("GET /auth/bling/status", { status: "succeeded", error: null });
routes.set("GET /pedidos/vendas/situacoes", { situacoes: [] });
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const PANELS = ["sign-in", "second-factor", "enrollment", "recovery-codes", "company", "security", "new-password", "chat", "sales", "unavailable"];
// Com a janela de configurações aberta, a página atrás dela não conta.
const visible = () => PANELS.filter((id) => !$(id).hidden && $("settings").open === Boolean($(id).closest("#settings"))).join();
const settle = (ms = 5) => new Promise((resolve) => setTimeout(resolve, ms));
const sent = (route) => calls.filter((call) => call.route === route).map(({ body }) => body);
async function click(id) {
  $(id).click();
  await settle();
}
async function submit(id) {
  $(id).dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
  await settle();
}
async function enter(view) {
  routes.set("POST /sessao", { etapa: view.etapa });
  routes.set("GET /sessao", view);
  $("email").value = "ana@demo.example";
  $("password").value = "uma frase de teste";
  await submit("sign-in");
}
async function type(id, form, value) {
  $(id).value = value;
  await submit(form);
}
function assertNoSecrets() {
  const page = document.documentElement.outerHTML;
  for (const secret of ["ABCD EFGH", KEY, "M4 4h7", ...CODES]) assert.ok(!page.includes(secret), secret);
}

test.describe("segundo fator", () => {
  beforeEach(async () => {
    routes.set("GET /sessao", NOBODY);
    window.dispatchEvent(new window.Event("focus"));
    document.dispatchEvent(new window.Event("visibilitychange"));
    await settle();
    calls.length = 0;
  });

  test("entrar com o código do aplicativo", async () => {
    await enter(at("segundo_fator"));
    assert.deepEqual([visible(), document.activeElement.id], ["second-factor", "factor-code"]);
    assert.equal($("sales").hidden, true);
    routes.set("POST /sessao/fator", refused(403, "codigo_recusado", "Código incorreto."));
    await type("factor-code", "second-factor", "000000");
    assert.deepEqual([$("factor-error").textContent, $("factor-code").value], ["Código incorreto.", ""]);
    routes.set("POST /sessao/fator", { etapa: "pronta" });
    routes.set("GET /sessao", ANA);
    await type("factor-code", "second-factor", "123456");
    assert.equal(visible(), "chat");
    assert.deepEqual(sent("POST /sessao/fator"), [{ codigo: "000000" }, { codigo: "123456" }]);
  });

  test("a espera segura o botão, e o campo vazio não gasta uma tentativa", async () => {
    await enter(at("segundo_fator"));
    await submit("second-factor");
    assert.equal(sent("POST /sessao/fator").length, 0);
    routes.set("POST /sessao/fator", refused(429, "aguardar", "Aguarde.", 15));
    await type("factor-code", "second-factor", "000000");
    assert.equal($("factor-send").disabled, true);
    await type("factor-code", "second-factor", "111111");
    assert.equal(sent("POST /sessao/fator").length, 1);
  });

  test("sem resposta, a página pergunta ao servidor se o código foi aceito", async () => {
    await enter(at("segundo_fator"));
    routes.set("POST /sessao/fator", "offline");
    routes.set("GET /sessao", ANA);
    await type("factor-code", "second-factor", "123456");
    assert.equal(visible(), "chat");
  });

  test("a sessão que termina durante o código volta à entrada", async () => {
    await enter(at("segundo_fator"));
    routes.set("POST /sessao/fator", refused(401, "sessao_encerrada"));
    routes.set("GET /sessao", refused(401, "sessao_encerrada"));
    await type("factor-code", "second-factor", "123456");
    assert.equal(visible(), "sign-in");
  });

  test("o código de emergência usa o mesmo formulário, com outro teclado", async () => {
    await enter(at("segundo_fator"));
    await click("factor-other");
    assert.deepEqual([$("factor-label").textContent, $("factor-code").inputMode, $("factor-code").autocomplete],
      ["Código de emergência", "text", "off"]);
    routes.set("POST /sessao/fator", { etapa: "pronta" });
    routes.set("GET /sessao", { ...ANA, fator: { ...ON, codigos_restantes: 1 } });
    await type("factor-code", "second-factor", CODES[0]);
    assert.match($("protection").textContent, /Resta 1 código/);
    // Na próxima entrada, o campo volta a pedir o aplicativo.
    routes.set("GET /sessao", at("segundo_fator"));
    document.dispatchEvent(new window.Event("visibilitychange"));
    await settle();
    assert.equal($("factor-label").textContent, "Código do aplicativo autenticador");
    await click("factor-other");
    await click("factor-other");
    assert.equal($("factor-code").autocomplete, "one-time-code");
  });

  test("cadastro obrigatório: chave, código, códigos de emergência e só então as vendas", async () => {
    await enter(at("cadastro_fator", { ...ON, ativo: false }));
    assert.deepEqual([visible(), $("enrollment-key").hidden, $("enrollment-cancel").hidden], ["enrollment", true, true]);
    assert.match($("enrollment-why").textContent, /Falta proteger/);
    routes.set("POST /sessao/fator/cadastro", NEW_KEY);
    await click("enrollment-start");
    assert.equal($("enrollment-qr").getAttribute("viewBox"), "0 0 33 33");
    assert.equal($("enrollment-qr-path").getAttribute("d"), NEW_KEY.qr.tracado);
    assert.match($("enrollment-secret").textContent, /^ABCD EFGH IJKL/);
    assert.equal(document.activeElement.id, "enrollment-code");

    routes.set("POST /sessao/fator/ativacao", refused(403, "codigo_recusado", "Confira a hora automática."));
    await type("enrollment-code", "enrollment-form", "000000");
    assert.deepEqual([$("enrollment-error").textContent, $("enrollment-key").hidden], ["Confira a hora automática.", false]);

    routes.set("POST /sessao/fator/ativacao", { etapa: "pronta", codigos: CODES });
    routes.set("GET /sessao", { ...ANA, fator: { ...ON, codigos_guardados: false } });
    await type("enrollment-code", "enrollment-form", "123456");
    assert.equal(visible(), "recovery-codes");
    assert.deepEqual([...$("codes-list").children].map((item) => item.textContent), CODES);
    assert.equal($("enrollment-secret").textContent, "");

    await submit("codes-form"); // sem marcar que guardou
    assert.equal(sent("POST /sessao/fator/codigos/guardados").length, 0);
    routes.set("POST /sessao/fator/codigos/guardados", "offline");
    $("codes-saved").checked = true;
    await submit("codes-form");
    assert.deepEqual([visible(), $("codes-list").children.length], ["recovery-codes", 2]);
    assert.notEqual($("codes-error").textContent, "");
    routes.set("POST /sessao/fator/codigos/guardados", {});
    routes.set("GET /sessao", ANA);
    await submit("codes-form");
    assert.equal(visible(), "chat");
    assertNoSecrets();
  });

  test("uma chave que venceu pede outra; uma queda também", async () => {
    await enter(at("cadastro_fator", { ...ON, ativo: false }));
    routes.set("POST /sessao/fator/cadastro", NEW_KEY);
    for (const reply of [refused(409, "nao_se_aplica", "Gere outra."), "offline"]) {
      await click("enrollment-start");
      routes.set("POST /sessao/fator/ativacao", reply);
      await type("enrollment-code", "enrollment-form", "123456");
      assert.deepEqual([visible(), $("enrollment-key").hidden], ["enrollment", true]);
      assert.notEqual($("enrollment-error").textContent, "");
      assertNoSecrets();
    }
  });

  test("perder a sessão tira a chave e os códigos da tela", async () => {
    await enter(at("cadastro_fator", { ...ON, ativo: false }));
    routes.set("POST /sessao/fator/cadastro", NEW_KEY);
    await click("enrollment-start");
    routes.set("GET /sessao", refused(401, "sessao_encerrada"));
    routes.set("POST /sessao/fator/ativacao", refused(401, "sessao_encerrada"));
    await type("enrollment-code", "enrollment-form", "123456");
    assert.equal(visible(), "sign-in");
    assertNoSecrets();

    await enter(ANA);
    routes.set("POST /sessao/fator/codigos", { codigos: CODES });
    await click("open-settings");
    await click("settings-security");
    await click("security-codes");
    assert.equal(visible(), "recovery-codes");
    routes.set("GET /sessao", refused(401, "sessao_encerrada"));
    document.dispatchEvent(new window.Event("visibilitychange"));
    await settle();
    assert.equal(visible(), "sign-in");
    assertNoSecrets();
  });

  test("segurança da conta: cada pessoa vê o que pode fazer", async () => {
    await enter({ ...ANA, fator: { ativo: false, obrigatorio: false, codigos_restantes: 0, codigos_guardados: false } });
    assert.equal($("protection").textContent, "");
    await click("open-settings");
    await click("settings-security");
    assert.deepEqual([visible(), $("security-start").textContent], ["security", "Ativar"]);
    assert.deepEqual([$("security-codes").hidden, $("security-remove").hidden, $("security-required").hidden], [true, true, true]);
    routes.set("POST /sessao/fator/cadastro", NEW_KEY);
    await click("security-start");
    assert.deepEqual([visible(), $("enrollment-cancel").hidden], ["enrollment", false]);
    await click("enrollment-cancel");
    assert.equal(visible(), "security");
    assertNoSecrets();
    await click("settings-close");
    assert.equal(visible(), "chat");

    routes.set("GET /sessao", ANA);
    document.dispatchEvent(new window.Event("visibilitychange"));
    await settle();
    await click("open-settings");
    await click("settings-security");
    assert.deepEqual([$("security-start").textContent, $("security-remove").hidden, $("security-required").hidden],
      ["Trocar de aparelho", true, false]);
    await click("settings-close");
  });

  test("uma troca sensível pede a senha e o código, e continua sozinha depois", async () => {
    await enter(ANA);
    await click("open-settings");
    await click("settings-security");
    routes.set("POST /sessao/fator/codigos", refused(403, "confirmar_senha", "Confirme que é você."));
    await click("security-codes");
    assert.deepEqual([$("confirm").open, $("confirm-code-row").hidden], [true, false]);
    routes.set("POST /sessao/confirmacao", { etapa: "pronta" });
    routes.set("POST /sessao/fator/codigos", { codigos: CODES });
    $("confirm-password").value = "uma frase de teste";
    $("confirm-code").value = " 123456 ";
    await submit("confirm-form");
    assert.deepEqual(sent("POST /sessao/confirmacao"), [{ senha: "uma frase de teste", empresa: "a", codigo: "123456" }]);
    assert.deepEqual([$("confirm").open, visible(), $("codes-list").children.length], [false, "recovery-codes", 2]);
    assert.deepEqual([$("confirm-password").value, $("confirm-code").value], ["", ""]);
    routes.set("POST /sessao/fator/codigos/guardados", {});
    $("codes-saved").checked = true;
    await submit("codes-form");
  });

  test("senha certa com código errado leva ao código, sem repetir o pedido", async () => {
    await enter(ANA);
    await click("open-settings");
    await click("settings-security");
    routes.set("POST /sessao/fator/cadastro", refused(403, "confirmar_senha", "Confirme que é você."));
    await click("security-start");
    routes.set("POST /sessao/confirmacao", { etapa: "segundo_fator" });
    routes.set("GET /sessao", at("segundo_fator"));
    $("confirm-password").value = "uma frase de teste";
    $("confirm-code").value = "000000";
    await submit("confirm-form");
    assert.deepEqual([visible(), $("confirm").open], ["second-factor", false]);
    assert.equal(sent("POST /sessao/fator/cadastro").length, 1);
  });

  test("desativar, quando o perfil permite", async () => {
    const optional = { ...ON, obrigatorio: false };
    await enter({ ...ANA, fator: optional });
    await click("open-settings");
    await click("settings-security");
    assert.equal($("security-remove").hidden, false);
    routes.set("POST /sessao/fator/remocao", refused(409, "nao_se_aplica", "Seu perfil mudou."));
    await click("security-remove");
    assert.equal($("security-error").textContent, "Seu perfil mudou.");
    routes.set("POST /sessao/fator/remocao", { etapa: "pronta" });
    routes.set("GET /sessao", { ...ANA, fator: { ...optional, ativo: false, codigos_restantes: 0 } });
    await click("security-remove");
    assert.match($("security-state").textContent, /não está ativa/);
    assert.match($("settings-notice").textContent, /desativada/);
  });

  test("copiar os códigos, e o aviso quando o navegador não deixa", async () => {
    await enter(ANA);
    await click("open-settings");
    await click("settings-security");
    routes.set("POST /sessao/fator/codigos", { codigos: CODES });
    await click("security-codes");
    let copied = null;
    Object.defineProperty(window.navigator, "clipboard", { configurable: true, value: { writeText: async (text) => { copied = text; } } });
    await click("codes-copy");
    assert.equal(copied, CODES.join("\n"));
    assert.match($("codes-copied").textContent, /Copiados/);
    Object.defineProperty(window.navigator, "clipboard", { configurable: true, value: undefined });
    await click("codes-copy");
    assert.match($("codes-copied").textContent, /Anote/);
    routes.set("POST /sessao/fator/codigos/guardados", {});
    $("codes-saved").checked = true;
    await submit("codes-form");
  });

  test("os lembretes sobre os códigos de emergência", async () => {
    for (const [change, text] of [
      [{ codigos_guardados: false }, /não disse que guardou/], [{ codigos_restantes: 0 }, /acabaram/],
      [{ codigos_restantes: 2 }, /Restam 2/], [{}, /^$/],
    ]) {
      await enter({ ...ANA, fator: { ...ON, ...change } });
      assert.match($("protection").textContent, text);
      routes.set("GET /sessao", NOBODY);
      document.dispatchEvent(new window.Event("visibilitychange"));
      await settle();
    }
  });

  test("perder o celular só é oferecido com o código de emergência", async () => {
    await enter(at("segundo_fator"));
    assert.equal($("factor-lost-row").hidden, true);
    await click("factor-other");
    assert.deepEqual([$("factor-lost-row").hidden, $("factor-lost").checked], [false, false]);
    $("factor-lost").checked = true;
    routes.set("POST /sessao/fator", { etapa: "cadastro_fator" });
    routes.set("GET /sessao", at("cadastro_fator"));
    await type("factor-code", "second-factor", CODES[0]);
    assert.deepEqual(sent("POST /sessao/fator"), [{ codigo: CODES[0], perdi_o_aparelho: true }]);
    assert.equal(visible(), "enrollment");
  });

  test.describe("trocar a senha", () => {
    const OLD = "a senha antiga dela", NEW = "uma frase nova e longa";
    const fill = async (values) => {
      for (const [id, value] of Object.entries(values)) $(id).value = value;
      await submit("new-password");
    };
    beforeEach(async () => {
      await enter(ANA);
      await click("open-settings");
    await click("settings-security");
      await click("security-password");
      assert.equal(visible(), "new-password");
    });

    test("pede tudo de novo e continua dentro", async () => {
      routes.set("POST /sessao/senha", { etapa: "pronta", trocada: true });
      await fill({ "old-password": OLD, "next-password": NEW, "next-repeat": NEW, "next-code": "123456" });
      assert.deepEqual(sent("POST /sessao/senha"), [{ senha: OLD, nova_senha: NEW, codigo: "123456" }]);
      assert.equal(visible(), "chat");
      assert.match($("notice").textContent, /Senha trocada/);
      assert.equal($("next-password").value, "");
    });

    test("os erros dizem o que falta, e as senhas saem dos campos", async () => {
      await fill({ "old-password": OLD, "next-password": "curta", "next-repeat": "curta", "next-code": "123456" });
      assert.match($("new-password-error").textContent, /15 a 128/);
      assert.equal(sent("POST /sessao/senha").length, 0);
      routes.set("POST /sessao/senha", refused(403, "senha_recusada", "Senha incorreta."));
      await fill({ "next-password": NEW, "next-repeat": NEW });
      assert.deepEqual([$("new-password-error").textContent, $("old-password").value], ["Senha incorreta.", ""]);
      await click("new-password-cancel");
      assert.equal(visible(), "security");
    });

    test("com o código errado, a página diz que a senha é a mesma", async () => {
      routes.set("POST /sessao/senha", { etapa: "segundo_fator", trocada: false });
      routes.set("GET /sessao", at("segundo_fator"));
      await fill({ "old-password": OLD, "next-password": NEW, "next-repeat": NEW, "next-code": "000000" });
      assert.equal(visible(), "second-factor");
      assert.match($("notice").textContent, /não foi trocada/);
    });

    test("a conferência automática não tira a pessoa do formulário", async () => {
      $("next-password").value = NEW;
      document.dispatchEvent(new window.Event("visibilitychange"));
      await settle();
      assert.deepEqual([visible(), $("next-password").value], ["new-password", NEW]);
    });

    test("sem resposta, pergunta ao servidor em que etapa está", async () => {
      routes.set("POST /sessao/senha", "offline");
      calls.length = 0;
      await fill({ "old-password": OLD, "next-password": NEW, "next-repeat": NEW, "next-code": "123456" });
      assert.equal(sent("GET /sessao").length, 1);
      assert.match($("new-password-error").textContent, /Não foi possível saber/);
    });
  });
});
