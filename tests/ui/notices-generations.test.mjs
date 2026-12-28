// Os avisos do navegador quando a sessão muda com algo pela metade. A página é a real; o servidor e o navegador são de
// mentira, mas lembram: o servidor recusa o que é de outra geração, e a inscrição é uma só para todas as abas.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

import { createBrowserNotices } from "../../app/static/browser-notices.js";
import { createRequest, STALE } from "../../app/static/http.js";
import { createOffers } from "../../app/static/offers.js";
import { createOwn } from "../../app/static/own.js";

const dom = new JSDOM(await readFile(new URL("../../app/static/index.html", import.meta.url), "utf8"), { url: "http://bling-ai.localhost:8000/", pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() { this.open = false; };
Object.defineProperty(document, "visibilityState", { get: () => "visible" });

const settle = async () => { for (let n = 0; n < 30; n += 1) await new Promise((resolve) => setImmediate(resolve)); };
function deferred() {
  let resolve; let reject;
  const promise = new Promise((done, failed) => { [resolve, reject] = [done, failed]; });
  return { promise, resolve, reject };
}

// --- o navegador, dividido por todas as abas ---

let holds; // o que está preso: { nome: promessa }
let log;
let subscription;
let made = 0;
const pass = async (name) => { const held = holds[name]; delete holds[name]; return held?.promise; };
const registration = {
  pushManager: {
    getSubscription: async () => subscription,
    async subscribe() {
      made += 1;
      const mine = { endpoint: `inscricao-${made}`, getKey: () => new Uint8Array([1]).buffer, unsubscribe: async () => { log.push(`cancelou ${mine.endpoint}`); if (subscription === mine) subscription = null; } };
      subscription = mine;
      return mine;
    },
  },
};
let lines = {}; // uma fila por nome, como no navegador
const locks = { request: (name, work) => { const done = (lines[name] ?? Promise.resolve()).then(work); lines[name] = done.catch(() => {}); return done; } };
const Notification = { permission: "granted", requestPermission: async () => (await pass("permissao")) ?? "granted" };
const serviceWorker = Object.assign(new window.EventTarget(), {
  register: async () => registration,
  getRegistration: async () => { await pass("registro"); return registration; },
});
Object.defineProperty(window, "isSecureContext", { value: true });
Object.assign(window, { PushManager: {}, Notification });
Object.defineProperty(window.navigator, "serviceWorker", { value: serviceWorker });
Object.defineProperty(window.navigator, "locks", { value: locks, configurable: true });

// --- o servidor ---

let entering; // a sessão que o próximo login abre
let here; // a sessão de agora, que é a do cookie: vale para todas as abas
let registered; // a inscrição que ele usaria para avisar esta pessoa
let offered;
let calls;
const company = (id) => ({ id, nome: `Loja ${id.toUpperCase()}`, perfil: "seller" });
const session = (id, contexto) => ({
  etapa: "pronta", nome: "Fábio", email: "fabio@demo.example", contexto, impedimento: null, unidades: ["Norte"],
  pode: ["sugestoes"], empresa: company(id), empresas: [company("a"), company("b")], recorte: { empresa_toda: false, unidades: [] },
});
const OUT = { httpStatus: 401, detail: "Entre de novo.", motivo: "sem_sessao" };
const inbox = () => ({
  agora: new Date().toISOString(), modo: "live", avisos_liberados: true, computador_autorizado: true, pausada: false,
  navegador: { liberados: true, chave: "AQ", ligados: registered !== null }, sugestoes: offered, recentes: [],
});
const answers = {
  "GET /sessao": () => here,
  "POST /sessao": () => { here = entering; return { etapa: "pronta" }; },
  "GET /sugestoes": inbox,
  "POST /sessao/computador": () => ({ situacao: "autorizado" }),
  "POST /sugestoes/navegador": ({ endereco }) => { registered = endereco; return { resultado: "feito" }; },
  "POST /sugestoes/navegador/desligamento": () => { registered = null; return { resultado: "feito" }; },
};
window.fetch = async (path, { method = "GET", headers = {}, body } = {}) => {
  const route = `${method} ${path.split("?")[0]}`;
  const context = headers["Teseu-Contexto"];
  calls.push({ route, context });
  const refused = !route.endsWith(" /sessao") && context !== here.contexto;
  const { httpStatus = 200, ...data } = refused
    ? { httpStatus: 409, detail: "A empresa ou a sessão mudou em outra aba.", motivo: STALE }
    : (answers[route]?.(body && JSON.parse(body)) ?? {});
  const changed = await pass(route); // o servidor já decidiu, e a resposta demora no caminho
  if (changed instanceof Error) throw changed;
  const reply = changed ?? { status: httpStatus, data };
  return { ok: reply.status < 400, status: reply.status, json: async () => reply.data };
};
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();

const $ = (id) => document.getElementById(id);
const button = () => $("offers-notices-change");
const posts = (route = "POST /sugestoes/navegador") => calls.filter((one) => one.route === route).map(({ context }) => context);
// A aba volta a ser vista, e pergunta ao servidor onde está. Fora da sessão ela não pergunta: a pessoa entra pelo formulário.
async function arrive(...path) {
  for (const next of path) {
    if ($("sign-in").hidden) {
      here = next;
      document.dispatchEvent(new window.Event("visibilitychange"));
    } else {
      entering = next;
      [$("email").value, $("password").value] = ["fabio@demo.example", "uma senha de demonstração"];
      $("sign-in").dispatchEvent(new window.Event("submit", { cancelable: true, bubbles: true }));
    }
    await settle();
  }
}
function clean() {
  [holds, log, subscription, registered, offered, calls, lines] = [{}, [], null, null, [], [], {}];
}
clean();
here = session("a", "a1");
await import("../../app/static/app.js");
await settle();

const PATHS = {
  "A → B → A sem a aba ter visto B": [session("a", "a3")],
  "A → B → A": [session("b", "b2"), session("a", "a3")],
  "sair e entrar de novo": [OUT, session("a", "a3")],
};

beforeEach(async () => {
  holds = {};
  await arrive(session("b", "fora"));
  clean();
  await arrive(session("a", "a1"));
  $("area-offers").click();
  await settle();
  [calls, log] = [[], []];
});

async function press() {
  assert.equal(button().disabled, false, "o botão está livre");
  button().click();
  await settle();
}

// Outra aba do mesmo navegador: divide o cookie, a inscrição e a trava, e não conta nada a esta.
function anotherTab() {
  const offers = createOffers({
    request: createRequest({ fetch: window.fetch, context: () => ({ token: here.contexto, place: "outra aba" }) }),
    notices: createBrowserNotices(window),
    timers: { set() {}, clear() {} },
  });
  offers.follow({ present: true, tab: true, area: false });
  return offers;
}

test("na mesma geração, ligar e desligar chega ao servidor e ao navegador, uma vez cada", async () => {
  await press();
  assert.deepEqual([posts(), registered, subscription.endpoint], [["a1"], subscription.endpoint, registered]);
  assert.equal(button().textContent, "Desligar avisos");
  await press();
  assert.deepEqual([posts("POST /sugestoes/navegador/desligamento"), registered, subscription], [["a1"], null, null]);
  assert.equal(button().textContent, "Ligar avisos");
});

test("na mesma geração, a permissão que demora continua valendo", async () => {
  const asked = deferred();
  holds.permissao = asked;
  await press();
  assert.deepEqual(posts(), []);
  asked.resolve("granted");
  await settle();
  assert.deepEqual([posts(), registered], [["a1"], subscription.endpoint]);
});

for (const [name, path] of Object.entries(PATHS)) {
  test(`${name}: a permissão pedida antes não liga nada depois, dada ou negada`, async () => {
    for (const decision of ["granted", "denied"]) {
      const asked = deferred();
      holds.permissao = asked;
      await press();
      await arrive(...path);
      assert.equal(button().disabled, false, "a geração nova não espera o pedido da antiga");
      const before = calls.length;
      asked.resolve(decision);
      await settle();
      assert.deepEqual(calls.slice(before), [], `${decision}: nenhum pedido sai na geração nova`);
      assert.deepEqual([subscription, registered, log], [null, null, []], decision);
      await arrive(session("b", "fora"), session("a", "a1"));
    }
  });

  test(`${name}: uma permissão antiga não derruba os avisos ligados na geração nova`, async () => {
    const asked = deferred();
    holds.permissao = asked;
    await press();
    await arrive(...path);
    await press();
    const mine = subscription.endpoint;
    assert.equal(registered, mine);
    asked.resolve("granted");
    await settle();
    assert.deepEqual([subscription?.endpoint, registered, posts(), log], [mine, mine, ["a3"], []]);
    assert.equal(button().textContent, "Desligar avisos");
  });

  test(`${name}: se a sessão muda enquanto o navegador se inscreve, nada é entregue nem sobra`, async () => {
    const slow = deferred();
    holds.registro = slow; // já permitido e conferido
    await press();
    await arrive(...path);
    slow.resolve();
    await settle();
    assert.deepEqual([posts(), registered, subscription], [[], null, null]);
  });

  test(`${name}: desligar antes não derruba o que foi ligado depois`, async () => {
    await press();
    const slow = deferred();
    holds.registro = slow; // o servidor já desligou, e o navegador demora
    await press();
    await arrive(...path);
    await press(); // liga de novo, na geração nova
    slow.resolve();
    await settle();
    assert.ok(subscription, "a inscrição nova continua no navegador");
    assert.equal(registered, subscription.endpoint);
    assert.equal(posts().at(-1), "a3");
  });

  test(`${name}: desligar que esperava a vez de outra aba não desliga a geração nova`, async () => {
    await press();
    const other = anotherTab();
    await settle();
    const slow = deferred();
    holds.registro = slow; // a outra aba está ligando, e o navegador demora
    const first = other.allowNotices();
    await settle();
    await press();
    await arrive(...path);
    calls = [];
    slow.resolve();
    await first;
    await settle();
    assert.deepEqual(posts("POST /sugestoes/navegador/desligamento"), []);
  });

  test(`${name}: respostas e erros antigos não mexem na tela nova`, async () => {
    const endings = [new TypeError("rede"), { status: 500, data: { detail: "defeito antigo" } }, { status: 200, data: { resultado: "feito" } }];
    for (const route of ["POST /sugestoes/navegador", "GET /sugestoes"]) {
      for (const ending of endings) {
        const late = deferred();
        holds[route] = late;
        if (route.startsWith("POST")) await press();
        else await arrive(session("b", "fora"), session("a", "a1")); // a caixa é pedida ao chegar
        await arrive(...path);
        const [seen, before] = [$("offers-inbox").textContent, calls.length];
        late.resolve(ending);
        await settle();
        assert.equal($("offers-inbox").textContent, seen, route);
        assert.equal(calls.length, before, `${route}: nada novo é pedido`);
        holds = {};
        [subscription, registered] = [null, null];
        await arrive(session("b", "fora"), session("a", "a1"));
      }
    }
  });
}

test("sem a aba saber da troca, o servidor recusa antes de a inscrição de outra aba ser tocada", async () => {
  const asked = deferred();
  holds.permissao = asked;
  await press();
  here = session("a", "a3"); // aconteceu em outra aba, e ninguém contou a esta
  const other = anotherTab();
  await settle();
  await other.allowNotices();
  const mine = subscription.endpoint;
  assert.equal(registered, mine);
  asked.resolve("granted");
  await settle();
  assert.deepEqual([subscription?.endpoint, registered, log], [mine, mine, []]);
});

test("sem a aba saber da troca, desligar é recusado e não tira a inscrição da geração nova", async () => {
  await press();
  here = session("a", "a3");
  const mine = subscription.endpoint;
  await press();
  assert.deepEqual([subscription?.endpoint, registered, log], [mine, mine, []]);
});

test("sem trava entre as abas, a caixa continua e não há como ligar", async () => {
  offered = [];
  Object.defineProperty(window.navigator, "locks", { value: undefined, configurable: true });
  try {
    await arrive(session("b", "b9"), session("a", "a9"));
    assert.equal(button().hidden, true);
    assert.match($("offers-notices-text").textContent, /Atualize o Chrome/);
    assert.match($("offers-inbox").textContent, /Nenhuma sugestão agora/);
    const other = anotherTab();
    await settle();
    calls = [];
    await other.allowNotices(); // um clique que já estava a caminho
    await settle();
    assert.deepEqual([posts(), subscription, log], [[], null, []]);
  } finally {
    Object.defineProperty(window.navigator, "locks", { value: locks, configurable: true });
  }
});

test("desligar e ligar ao mesmo tempo em duas abas: o que foi pedido por último vale, inteiro", async () => {
  await press();
  const other = anotherTab();
  await settle();
  const slow = deferred();
  holds.registro = slow;
  await press(); // desliga aqui, e o navegador demora
  const again = other.allowNotices();
  await settle();
  slow.resolve();
  await again;
  await settle();
  assert.ok(subscription);
  assert.equal(registered, subscription.endpoint);
});

test("ligar ao mesmo tempo em duas abas: o servidor fica com a inscrição que existe, e não com a cancelada", async () => {
  const slow = deferred();
  holds["POST /sugestoes/navegador"] = slow;
  await press(); // o servidor guardou a daqui, e a resposta demora
  const other = anotherTab();
  await settle();
  const second = other.allowNotices();
  await settle();
  slow.resolve();
  await second;
  await settle();
  assert.equal(registered, subscription.endpoint);
});

test("uma falha antiga ao marcar como vista não desfaz a marca da geração nova", async () => {
  const late = [];
  const view = { ...inbox(), sugestoes: [{ id: "1", vista_em: null, vence_em: new Date(Date.now() + 600_000).toISOString() }] };
  const offers = createOffers({
    request: (path) => {
      if (path === "/sugestoes") return Promise.resolve(view);
      late.push(deferred());
      return late.at(-1).promise;
    },
    notices: { state: async () => "off" },
    timers: { set() {}, clear() {} },
  });
  const watching = { present: true, tab: true, area: true };
  offers.follow(watching);
  await settle();
  offers.reset();
  offers.follow(watching);
  await settle();
  assert.equal(late.length, 2, "cada geração marca a sua");
  late[0].reject(new Error("rede"));
  await settle();
  assert.deepEqual(offers.fresh(), []);
  await offers.refresh();
  await settle();
  assert.equal(late.length, 2, "nada é marcado de novo por causa da antiga");
});

test("um pedido antigo sobre o computador não apresenta a sessão nova", async () => {
  const sent = [];
  let reason = STALE;
  const own = createOwn({
    request: async (path) => {
      sent.push(path);
      if (path.endsWith("/pedido")) throw Object.assign(new Error("mudou"), { reason, temporary: true });
      return { situacao: "nenhum" };
    },
    state: { step: "ready" }, update() {}, change: (_, work) => work(), look: async () => {}, explain: ({ message }) => message, askProof: () => false,
  });
  await own.askComputer("Caixa 1");
  assert.deepEqual(sent, ["/sessao/computador/pedido"]);
  reason = null; // uma queda na mesma geração: só o servidor sabe como ficou
  await own.askComputer("Caixa 1");
  assert.deepEqual(sent.slice(1), ["/sessao/computador/pedido", "/sessao/computador"]);
});
