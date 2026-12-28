// Uma resposta só vale na geração em que foi pedida. Ir a outra empresa e voltar, ou sair e entrar de novo, deixa a
// pessoa e a empresa iguais, e nem por isso o que foi pedido antes pode aparecer. Tudo é solto à mão, sem esperas.
import assert from "node:assert/strict";
import { test } from "node:test";

import { createAuth } from "../../app/static/auth.js";
import { createFiles, createUpload } from "../../app/static/files.js";
import { STALE, createRequest, createStream } from "../../app/static/http.js";
import { createOffers } from "../../app/static/offers.js";
import { createTalks } from "../../app/static/talks.js";

const SECRET = "resposta da geração 1";
const A1 = { token: "sessao-1.a.1", place: "ana a" };
const B2 = { token: "sessao-1.b.2", place: "ana b" };
const A3 = { token: "sessao-1.a.3", place: "ana a" };
const AGAIN = { token: "sessao-2.a.1", place: "ana a" };
const OUT = { token: null, place: null };
// O caminho de cada mudança. O último é onde a aba está quando a resposta antiga chega.
const PATHS = {
  "A → B → A": [B2, A3],
  "A → B → A sem a aba ter visto B": [A3],
  "sair e entrar de novo": [OUT, AGAIN],
  "trocar de empresa": [B2],
  "sair": [OUT],
};

const settle = async () => { for (let n = 0; n < 12; n += 1) await new Promise((resolve) => setImmediate(resolve)); };
const stale = (failure) => failure.reason === STALE && failure.status === 0 && !failure.message.includes(SECRET);
function deferred() {
  let resolve; let reject;
  const promise = new Promise((done, failed) => { [resolve, reject] = [done, failed]; });
  return { promise, resolve, reject };
}
const json = (status, data) => ({ ok: status < 400, status, json: async () => data });

function tab() {
  const told = [];
  const one = { here: A1, told, move: (path) => { for (const next of path) one.here = next; } };
  one.options = { context: () => one.here, onSession: ({ reason, status } = {}) => told.push(reason ?? status) };
  return one;
}

for (const [name, path] of Object.entries(PATHS)) {
  test(`pedido comum, ${name}: a resposta, a recusa e a queda antigas não chegam`, async () => {
    const endings = {
      resposta: (late) => late.resolve(json(200, { texto: SECRET })),
      recusa: (late) => late.resolve(json(403, { detail: SECRET, motivo: "sem_permissao" })),
      "sessão encerrada": (late) => late.resolve(json(401, { detail: SECRET, motivo: "sessao_encerrada" })),
      queda: (late) => late.reject(new TypeError("rede")),
      "tempo esgotado": (late) => late.reject(Object.assign(new Error(), { name: "TimeoutError" })),
    };
    for (const [ending, finish] of Object.entries(endings)) {
      const here = tab();
      const late = deferred();
      const waiting = createRequest({ ...here.options, fetch: () => late.promise })("/x");
      here.move(path);
      finish(late);
      await assert.rejects(waiting, stale, ending);
      assert.deepEqual(here.told, [], `${ending}: uma recusa antiga não fala da sessão de agora`);
    }
  });

  test(`pedido comum, ${name}: vale também para quem mudou enquanto o corpo chegava`, async () => {
    const here = tab();
    const body = deferred();
    const waiting = createRequest({ ...here.options, fetch: async () => ({ ok: true, status: 200, json: () => body.promise }) })("/x");
    await settle();
    here.move(path);
    body.resolve({ texto: SECRET });
    await assert.rejects(waiting, stale);
  });

  test(`transmissão, ${name}: o que ainda ia chegar não aparece`, async () => {
    const event = (text) => new TextEncoder().encode(`event: texto\ndata: {"texto":"${text}"}\n\n`);
    const endings = {
      "outro pedaço": (source) => source.enqueue(event(SECRET)),
      "fim": (source) => source.close(),
      "queda": (source) => source.error(new TypeError("rede")),
    };
    for (const [ending, finish] of Object.entries(endings)) {
      const here = tab();
      let source;
      const body = new ReadableStream({ start(controller) { source = controller; } });
      const seen = [];
      const reading = (async () => {
        for await (const { data } of createStream({ ...here.options, fetch: async () => ({ ok: true, status: 200, body }) })("/x", { body: {} })) seen.push(data.texto);
      })();
      source.enqueue(event("antes"));
      await settle();
      here.move(path);
      finish(source);
      await assert.rejects(reading, stale, ending);
      assert.deepEqual(seen, ["antes"], ending);
    }
  });

  test(`transmissão, ${name}: uma recusa ou uma queda antes do começo também é antiga`, async () => {
    for (const finish of [(late) => late.resolve(json(401, { detail: SECRET })), (late) => late.reject(new TypeError("rede"))]) {
      const here = tab();
      const late = deferred();
      const waiting = createStream({ ...here.options, fetch: () => late.promise })("/x", { body: {} }).next();
      here.move(path);
      finish(late);
      await assert.rejects(waiting, stale);
      assert.deepEqual(here.told, []);
    }
  });

  test(`envio de arquivo, ${name}: nem o andamento, nem o resultado, nem a recusa`, async () => {
    const endings = {
      load: { status: 200, responseText: JSON.stringify({ id: "a1", nome: SECRET }) },
      recusa: { status: 401, responseText: JSON.stringify({ detail: SECRET }) },
      error: {},
    };
    for (const [ending, answer] of Object.entries(endings)) {
      const here = tab();
      const one = sender();
      const progress = [];
      const waiting = createUpload({ ...here.options, open: () => one })({ path: "/x", file: "f", headers: {}, signal: new AbortController().signal, onProgress: (value) => progress.push(value) });
      one.advance(1);
      here.move(path);
      one.advance(2);
      Object.assign(one, answer);
      one.fire(ending === "error" ? "error" : "load");
      await assert.rejects(waiting, stale, ending);
      assert.deepEqual([progress, one.aborted, here.told], [[0.25], true, []], ending);
    }
  });
}

function sender() {
  const events = {}; const moving = {};
  return {
    aborted: false, headers: {}, open() {}, send() {},
    setRequestHeader(name, value) { this.headers[name] = value; },
    addEventListener: (name, work) => { events[name] = work; },
    upload: { addEventListener: (name, work) => { moving[name] = work; } },
    abort() { this.aborted = true; events.abort?.(); },
    advance: (loaded) => moving.progress({ lengthComputable: true, loaded, total: 4 }),
    fire: (name) => events[name]({}),
  };
}

test("na mesma geração, tudo continua chegando", async () => {
  const here = tab();
  assert.deepEqual(await createRequest({ ...here.options, fetch: async () => json(200, { certo: true }) })("/x"), { certo: true });
  await assert.rejects(createRequest({ ...here.options, fetch: async () => json(401, { detail: "Acabou." }) })("/x"), { status: 401, message: "Acabou." });
  const body = new Response('event: texto\ndata: {"texto":"um"}\n\n').body;
  const seen = [];
  for await (const { data } of createStream({ ...here.options, fetch: async () => ({ ok: true, status: 200, body }) })("/x", { body: {} })) seen.push(data.texto);
  const one = sender();
  const sending = createUpload({ ...here.options, open: () => one })({ path: "/x", file: "f", headers: {}, signal: new AbortController().signal, onProgress() {} });
  Object.assign(one, { status: 200, responseText: '{"id":"a1"}' }).fire("load");
  assert.deepEqual([seen, await sending, one.aborted, here.told], [["um"], { id: "a1" }, false, [401]]);
});

// --- quem usa as respostas ----------------------------------------------------------------------

const view = (company, context, more = {}) => ({
  etapa: "pronta", nome: "Ana", email: "ana@demo.example", contexto: context, pode: [], impedimento: null,
  empresa: { id: company, nome: `Loja ${company}`, perfil: "owner" }, empresas: [], ...more,
});

function account(answers) {
  const calls = [];
  const auth = createAuth({
    request: createRequest({
      context: () => auth.context(),
      fetch: async (path, { method = "GET", headers = {} } = {}) => {
        calls.push([`${method} ${path}`, headers["Teseu-Contexto"] ?? null]);
        return json(200, await answers.shift());
      },
    }),
  });
  return { auth, calls };
}

test("escolher outra empresa e voltar funciona, e cada pedido leva a geração em que foi feito", async () => {
  const { auth, calls } = account([view("a", "a1"), {}, view("b", "b2"), {}, view("a", "a3")]);
  await auth.check();
  await auth.chooseCompany("b");
  assert.equal(auth.state.company.id, "b");
  await auth.chooseCompany("a");
  assert.deepEqual([auth.state.company.id, auth.state.error, auth.context().token], ["a", null, "a3"]);
  assert.deepEqual(calls, [
    ["GET /sessao", null], ["POST /sessao/empresa", "a1"], ["GET /sessao", "a1"], ["POST /sessao/empresa", "b2"], ["GET /sessao", "b2"],
  ]);
});

test("confirmar a senha abre outra sessão na mesma empresa, e o que a pessoa pediu é repetido nela", async () => {
  const { auth } = account([view("a", "a1"), {}, view("a", "nova"), { feito: true }]);
  await auth.check();
  const done = [];
  auth.askProof({ reason: "confirmar_senha", message: "Digite a senha." }, async () => { done.push(auth.context().token); });
  await auth.confirmPassword("uma senha fictícia longa");
  assert.deepEqual([done, auth.state.confirming, auth.state.error], [["nova"], null, null]);
});

test("o arquivo enviado antes de a sessão mudar é conferido de novo com o servidor, e não aceito da resposta antiga", async () => {
  let known = [];
  const files = createFiles({
    request: async () => ({ anexos: known }),
    upload: async () => { throw Object.assign(new Error("mudou"), { reason: STALE }); },
    newId: () => "k1", wait: () => new Promise(() => {}),
  });
  await files.follow("c1");
  known = [{ id: "a1", nome: "foto.png", estado: "pronto", pergunta: null }];
  await files.add([{ name: "foto.png", type: "image/png", size: 10 }], async () => "c1");
  await settle();
  assert.deepEqual([files.state.kept.map(({ id }) => id), files.state.sending, files.state.error], [["a1"], [], "foto.png: mudou"]);
});

test("a conversa que não pôde começar antes da troca não deixa um erro na empresa nova", async () => {
  const started = deferred();
  const files = createFiles({ request: async () => ({ anexos: [] }), upload: async () => assert.fail("nada é enviado") });
  await files.follow("c1");
  await files.follow(null);
  const adding = files.add([{ name: "foto.png", type: "image/png", size: 10 }], () => started.promise);
  files.reset(); // o que a página faz quando a pessoa ou a empresa muda
  started.resolve(null);
  await adding;
  assert.equal(files.state.error, null);
});

test("parar uma resposta antiga não mexe na que está sendo escrita agora", async () => {
  const stopping = deferred();
  const hold = deferred();
  const talks = createTalks({
    request: async (path) => (path.endsWith("/parada") ? stopping.promise : { id: "c1", recentes: [], fixadas: [], modelos: [] }),
    async *stream(_, { body }) {
      yield { kind: "inicio", data: { pergunta: body.chave, resposta: `r-${body.chave}` } };
      await hold.promise;
    },
    newId: () => "k",
  });
  void talks.ask("Primeira");
  await settle();
  void talks.stop();
  talks.reset();
  void talks.ask("Segunda");
  await settle();
  stopping.reject(new Error("não deu para parar a primeira"));
  await settle();
  assert.deepEqual([talks.state.writing.turn.pergunta, talks.state.note], ["Segunda", null]);
  talks.reset();
  hold.resolve();
});

test("permitir os avisos em uma empresa não os liga na outra, se a pessoa trocar com o pedido do navegador aberto", async () => {
  const asked = deferred();
  const sent = [];
  const offers = createOffers({
    request: async (path, { method = "GET" } = {}) => {
      if (method === "POST") sent.push(path);
      return { agora: "2026-12-28T12:00:00Z", sugestoes: [], modo: "off", navegador: { chave: "k" } };
    },
    notices: { state: async () => "off", subscribe: () => asked.promise },
    timers: { set() {}, clear() {} },
  });
  offers.follow({ present: true, tab: true, area: true });
  await settle();
  const allowing = offers.allowNotices();
  offers.reset();
  offers.follow({ present: true, tab: true, area: true });
  asked.resolve({ endereco: "https://push.example/x" });
  await allowing;
  assert.deepEqual(sent, []);
});
