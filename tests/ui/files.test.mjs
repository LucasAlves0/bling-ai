// Os arquivos da conversa: escolher, arrastar, colar, acompanhar a análise e trocar de conversa no meio.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

import { createFiles, createUpload } from "../../app/static/files.js";
import { attached, installFilesView } from "../../app/static/files-view.js";

const HOSTILE = "<img src=x onerror=alert(1)>.png";
const dom = new JSDOM(await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8"));
Object.assign(globalThis, { window: dom.window, document: dom.window.document });
document.getElementById("talks").hidden = false;
after(() => dom.window.close());
const $ = (id) => document.getElementById(id);
const settle = async (times = 12) => { for (let n = 0; n < times; n += 1) await new Promise((resolve) => setImmediate(resolve)); };
const gate = () => { let go; const wait = new Promise((resolve) => { go = resolve; }); return { wait, go }; };
const file = (name = "foto.png", type = "image/png", size = 2048) => ({ name, type, size });
const kept = (id, more = {}) => ({ id, nome: `${id}.png`, tipo: "png", tamanho: 2048, estado: "pronto", motivo: null, paginas: null, pergunta: null, enviado_em: "2026-12-25T12:00:00Z", ...more });

let files; let view; let talks; let server; let calls; let sent; let hold; let agreed; let ticks;

beforeEach(() => {
  [server, calls, sent, hold, agreed, ticks] = [[], [], [], null, true, []];
  talks = { state: { models: { anexos: true }, talk: null, writing: null }, ensure: async () => { talks.state.talk ??= { id: "c1" }; return talks.state.talk.id; } };
  let next = 0;
  files = createFiles({
    request: async (path, { method = "GET" } = {}) => {
      calls.push(`${method} ${path}`);
      if (method === "POST") server = server.filter((one) => !path.includes(one.id));
      return { anexos: server };
    },
    upload: async ({ path, file: chosen, headers, signal, onProgress }) => {
      sent.push([path, chosen.name, headers]);
      onProgress(0.5);
      if (hold) await Promise.race([hold.wait, new Promise((_, stop) => { signal.addEventListener("abort", () => stop(new Error("cancelado"))); })]);
      if (chosen.name.includes("grande")) throw new Error("Você chegou ao limite.");
      const one = kept(`a${sent.length}`, { nome: chosen.name, estado: "em_analise" });
      server = [...server, one];
      return one;
    },
    newId: () => `chave-${++next}`,
    wait: () => new Promise((resolve) => { ticks.push(resolve); }),
    onChange: (state) => view?.render(state),
  });
  view ??= installFilesView(new Proxy({}, { get: (_, name) => files[name] }), new Proxy({}, { get: (_, name) => talks[name] }), { confirm: () => agreed });
  view.render(files.state);
});

const pick = async (...chosen) => {
  Object.defineProperty($("talk-files"), "files", { value: chosen, configurable: true });
  Object.defineProperty($("talk-files"), "value", { value: "", writable: true, configurable: true });
  $("talk-files").dispatchEvent(new window.Event("change"));
  await settle();
};
const drafts = () => $("talk-drafts").textContent;

test("um arquivo é enviado sozinho no corpo, acompanhado e liberado depois da análise", async () => {
  await pick(file("Máquina 1.png"));
  assert.deepEqual(sent, [["/conversas/c1/anexos", "Máquina 1.png", { "X-Anexo-Chave": "chave-1", "X-Anexo-Nome": "M%C3%A1quina%201.png" }]]);
  assert.match(drafts(), /Máquina 1\.png.*em análise/);
  assert.equal(files.blocked(), true);
  assert.deepEqual(files.ready(), []);
  server = [{ ...server[0], estado: "pronto" }];
  ticks.shift()();
  await settle();
  assert.match(drafts(), /pronto/);
  assert.match($("talk-files-status").textContent, /Máquina 1\.png: pronto/);
  assert.deepEqual([files.blocked(), files.ready()], [false, ["a1"]]);
  assert.equal(ticks.length, 0); // nada em análise: ninguém fica perguntando
});

test("o que não serve é dito antes de enviar, e o resto segue", async () => {
  await pick(file("a.gif", "image/gif"), file("vazio.png", "image/png", 0), file("enorme.pdf", "application/pdf", 11 * 1024 * 1024), file("boa.png"));
  assert.deepEqual(sent.map(([, name]) => name), ["boa.png"]);
  assert.match($("talk-files-error").textContent, /a\.gif: só.*vazio\.png: o arquivo.*enorme\.pdf: o arquivo/);
  await pick(...Array.from({ length: 6 }, (_, n) => file(`${n}.png`)));
  assert.equal(sent.length, 5);
  assert.match($("talk-files-error").textContent, /até 5 arquivos/);
  await pick(file("mais.png"));
  assert.equal(sent.length, 5);
});

test("uma recusa do servidor é mostrada, e nada fica pendurado", async () => {
  await pick(file("grande.png"));
  assert.match($("talk-files-error").textContent, /grande\.png: Você chegou ao limite/);
  assert.deepEqual([files.blocked(), $("talk-drafts").hidden], [false, true]);
});

test("cancelar um envio, tirar um arquivo e recusar a pergunta", async () => {
  hold = gate();
  await pick(file());
  assert.match(drafts(), /enviando 50%/);
  $("talk-drafts").querySelector("button").click();
  await settle();
  assert.deepEqual([files.state.sending, files.state.error], [[], null]);
  hold = null;
  await pick(file());
  agreed = false;
  $("talk-drafts").querySelector("button").click();
  assert.ok(!calls.some((one) => one.includes("exclusao")));
  agreed = true;
  assert.match($("talk-drafts").querySelector("button").getAttribute("aria-label"), /Tirar foto\.png/);
  $("talk-drafts").querySelector("button").click();
  await settle();
  assert.ok(calls.includes("POST /anexos/a2/exclusao"));
  assert.equal($("talk-drafts").hidden, true);
});

test("um arquivo recusado diz o motivo e segura a pergunta até ser tirado", async () => {
  server = [kept("a9", { estado: "recusado", motivo: "Este PDF tem senha." })];
  await files.follow("c1");
  assert.match(drafts(), /Este PDF tem senha/);
  assert.equal(files.blocked(), true);
  await files.remove("a9");
  assert.equal(files.blocked(), false);
});

test("trocar de conversa no meio não mistura os arquivos", async () => {
  hold = gate();
  await pick(file());
  server = [kept("b1", { pergunta: "p1" })];
  await files.follow("c2");
  hold.go();
  await settle();
  assert.deepEqual([files.state.talk, files.state.kept.map((one) => one.id), files.state.sending], ["c2", ["b1"], []]);
  await files.follow(null);
  assert.deepEqual(files.state.kept, []);
});

test("arrastar e colar valem o mesmo, e um texto colado segue o caminho dele", async () => {
  const event = (type, data) => Object.assign(new window.Event(type, { bubbles: true, cancelable: true }), data);
  const over = event("dragover", { dataTransfer: { types: ["Files"], files: [] } });
  $("talk").dispatchEvent(over);
  assert.deepEqual([over.defaultPrevented, $("talk").classList.contains("dropping")], [true, true]);
  $("talk").dispatchEvent(event("drop", { dataTransfer: { types: ["Files"], files: [file("solta.png")] } }));
  $("talk-question").dispatchEvent(event("paste", { clipboardData: { files: [file("colada.png")] } }));
  const words = event("paste", { clipboardData: { files: [] } });
  $("talk-question").dispatchEvent(words);
  await settle();
  assert.deepEqual(sent.map(([, name]) => name), ["solta.png", "colada.png"]);
  assert.deepEqual([words.defaultPrevented, $("talk").classList.contains("dropping")], [false, false]);
});

test("sem análise instalada, em uma conversa temporária ou no meio de uma resposta, nada é enviado", async () => {
  for (const state of [{ models: { anexos: false }, talk: null }, { models: null, talk: null }, { models: { anexos: true }, talk: { id: null, temporary: true } }, { models: { anexos: true }, talk: { id: "c1" }, writing: {} }]) {
    talks.state = state;
    view.render(files.state);
    assert.ok($("talk-attach").hidden || $("talk-attach").disabled);
    await pick(file());
  }
  assert.deepEqual(sent, []);
});

test("um nome hostil é só texto, e o PDF é baixado", () => {
  const image = attached(kept("a1", { nome: HOSTILE }));
  assert.equal(image.querySelectorAll("img").length, 1);
  assert.equal(image.querySelector("img").getAttribute("src"), "/anexos/a1/conteudo");
  assert.ok(image.textContent.includes(HOSTILE));
  const document_ = attached(kept("a2", { nome: "manual.pdf", tipo: "pdf", paginas: 3 }));
  assert.equal(document_.querySelector("a").getAttribute("download"), "manual.pdf");
  assert.match(document_.textContent, /3 páginas/);
});

test("o envio conta o progresso, cancela e traduz cada resposta", async () => {
  const told = [];
  class Fake extends EventTarget {
    upload = new EventTarget();
    headers = {};
    open(...given) { this.opened = given; }
    setRequestHeader(name, value) { this.headers[name] = value; }
    abort() { this.dispatchEvent(new Event("abort")); }
    send(body) { this.body = body; }
    end(status, text) { Object.assign(this, { status, responseText: text }); this.dispatchEvent(new Event("load")); }
  }
  const start = (signal = new AbortController().signal) => {
    const one = new Fake();
    const progress = [];
    const done = createUpload({ open: () => one, onSession: () => told.push("sessão") })({ path: "/x", file: "corpo", headers: { A: "1" }, signal, onProgress: (value) => progress.push(value) });
    return { one, done, progress };
  };
  let { one, done, progress } = start();
  one.upload.dispatchEvent(Object.assign(new Event("progress"), { lengthComputable: true, loaded: 1, total: 4 }));
  one.end(200, '{"id":"a1"}');
  assert.deepEqual([await done, progress, one.headers, one.body], [{ id: "a1" }, [0.25], { "Content-Type": "application/octet-stream", A: "1" }, "corpo"]);
  for (const [status, text, said] of [[409, '{"detail":"Já tem 5."}', /Já tem 5/], [502, "<html>", /não pôde ser enviado/], [200, "", /não pôde ser enviado/], [401, '{"detail":"Entre de novo."}', /Entre de novo/]]) {
    ({ one, done } = start());
    one.end(status, text);
    await assert.rejects(done, said);
  }
  assert.deepEqual(told, ["sessão"]);
  ({ one, done } = start());
  one.dispatchEvent(new Event("error"));
  await assert.rejects(done, /interrompido/);
  const controller = new AbortController();
  ({ done } = start(controller.signal));
  controller.abort();
  await assert.rejects(done, /cancelado/);
});
