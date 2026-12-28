// A memória em Configurações: desligada no começo, só o que o servidor confirmou, e nada de uma pessoa para outra.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

import { installRememberView } from "../../app/static/remember-view.js";
import { createRemember } from "../../app/static/remember.js";

const dom = new JSDOM(await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8"));
Object.assign(globalThis, { window: dom.window, document: dom.window.document });
after(() => dom.window.close());
const $ = (id) => document.getElementById(id);
const settle = async () => { for (let n = 0; n < 8; n += 1) await new Promise((resolve) => setImmediate(resolve)); };
const item = (id, texto, more = {}) => ({ id, texto, origem: "configuracoes", conversa: null, criada_em: "2026-12-24T12:00:00Z", alterada_em: null, ...more });
const HOSTILE = "<img src=x onerror=alert(1)>";

let routes; let calls; let memory; let view; let agreed;
beforeEach(() => {
  [routes, calls, agreed] = [new Map(), [], true];
  const request = async (path, { method = "GET", body } = {}) => {
    calls.push([method, path, body]);
    const found = routes.get(`${method} ${path}`);
    const value = typeof found === "function" ? await found() : found;
    if (value instanceof Error) throw value;
    return value;
  };
  memory = createRemember({ request, onChange: (state) => view?.render(state) });
  const live = { get state() { return memory.state; } };
  for (const name of ["turn", "add", "change", "erase", "eraseAll"]) live[name] = (...given) => memory[name](...given);
  view = view ?? installRememberView(live, { confirm: () => agreed });
  view.forget();
  memory.reset();
});
const texts = () => [...$("memory-items").querySelectorAll("li p")].map((one) => one.textContent);
const press = (id) => { $(id).click(); return settle(); };
const write = (text) => { $("memory-text").value = text; $("memory-form").dispatchEvent(new window.Event("submit", { cancelable: true })); return settle(); };

test("começa desligada, e só escreve depois de ligada", async () => {
  routes.set("GET /memoria", { ativa: false, itens: [], maximo: 30 });
  await memory.open();
  assert.deepEqual([$("memory-on").checked, $("memory-form").hidden, $("memory-count").textContent], [false, true, "Nada guardado."]);
  routes.set("POST /memoria/situacao", new Error("Sem conexão."));
  await press("memory-on");
  assert.deepEqual([$("memory-on").checked, $("memory-error").textContent], [false, "Sem conexão."]);
  routes.set("POST /memoria/situacao", { ok: true });
  await press("memory-on");
  assert.deepEqual([$("memory-on").checked, $("memory-form").hidden], [true, false]);
});

test("guardar, corrigir e apagar mostram o que o servidor devolveu", async () => {
  routes.set("GET /memoria", { ativa: true, itens: [item("m1", HOSTILE, { origem: "conversa", alterada_em: "2026-12-24T13:00:00Z" })], maximo: 30 });
  await memory.open("c1");
  assert.deepEqual([texts(), $("memory-items").querySelector("img"), $("memory-source").hidden], [[HOSTILE], null, false]);
  assert.match($("memory-items").textContent, /conversa já apagada.*alterado/);
  routes.set("POST /memoria/itens", new Error("A memória não guarda senhas."));
  await write("minha senha");
  assert.deepEqual([$("memory-text").value, $("memory-error").textContent], ["minha senha", "A memória não guarda senhas."]);
  routes.set("POST /memoria/itens", item("m2", "Prefiro curto", { origem: "conversa", conversa: "c1" }));
  await write("  Prefiro  curto ");
  assert.deepEqual(calls.at(-1)[2], { texto: "Prefiro  curto", conversa: "c1" });
  assert.deepEqual([texts(), $("memory-text").value, $("memory-source").hidden], [[HOSTILE, "Prefiro curto"], "", true]);
  $("memory-items").querySelectorAll("button")[2].click();
  assert.deepEqual([$("memory-text").value, $("memory-save").textContent, $("memory-cancel").hidden], ["Prefiro curto", "Salvar a correção", false]);
  await press("memory-cancel");
  assert.equal($("memory-save").textContent, "Guardar");
  $("memory-items").querySelectorAll("button")[2].click();
  routes.set("POST /memoria/itens/m2", item("m2", "Prefiro detalhes"));
  await write("Prefiro detalhes");
  assert.deepEqual(texts(), [HOSTILE, "Prefiro detalhes"]);
  routes.set("POST /memoria/itens/m1/exclusao", { ok: true });
  $("memory-items").querySelectorAll("button")[1].click();
  await settle();
  assert.deepEqual(texts(), ["Prefiro detalhes"]);
  agreed = false;
  await press("memory-erase");
  assert.equal(calls.at(-1)[1], "/memoria/itens/m1/exclusao");
  agreed = true;
  routes.set("POST /memoria/exclusao", { ok: true });
  await press("memory-erase");
  assert.deepEqual([texts(), $("memory-erase").hidden], [[], true]);
});

test("o que chega depois de trocar de pessoa não aparece", async () => {
  let go;
  routes.set("GET /memoria", () => new Promise((resolve) => { go = () => resolve({ ativa: true, itens: [item("m1", "De Ana")], maximo: 30 }); }));
  const opening = memory.open();
  memory.reset();
  view.forget();
  go();
  await opening;
  assert.deepEqual([texts(), $("memory-on").checked], [[], false]);
});
