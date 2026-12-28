// A caixa de sugestões na página real, os avisos do navegador e o service worker, com tudo simulado.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";
import { runInNewContext } from "node:vm";

import { JSDOM } from "jsdom";

import { BLOCKED, createBrowserNotices } from "../../app/static/browser-notices.js";
import { createOffers } from "../../app/static/offers.js";

const read = (path) => readFile(new URL(`../../app/static/${path}`, import.meta.url), "utf8");
const after_ = (minutes) => new Date(Date.now() + minutes * 60_000).toISOString();
const offer = (id, more = {}) => ({
  id, venda: `90${id}`, levou: { descricao: "Bomba de drenagem", codigo: "BOMBA-1" }, sugerido: { descricao: "Anel de vedação", codigo: null },
  observacao: "Confira a medida.", unidade: "Norte", disponivel: "4.0000", criada_em: after_(0), vence_em: after_(10), vista_em: null, ...more,
});
const inbox = (sugestoes = [], more = {}) => ({
  agora: after_(0), modo: "live", avisos_liberados: true, computador_autorizado: true, pausada: false,
  navegador: { liberados: false, chave: null, ligados: false }, sugestoes, recentes: [], ...more,
});
const A = { id: "a", nome: "Loja A", perfil: "seller" };
const person = (more = {}) => ({
  etapa: "pronta", nome: "Fábio", email: "fabio@demo.example", empresa: A, empresas: [A], pode: ["chat", "estoque", "operacoes", "sugestoes"],
  impedimento: null, unidades: ["Norte"], recorte: { empresa_toda: false, unidades: [] }, ...more,
});

const dom = new JSDOM(await read("index.html"), { url: "http://bling-ai.localhost:8000/#sugestoes", pretendToBeVisual: true });
const { window } = dom;
const { document } = window;
after(() => window.close());
window.HTMLDialogElement.prototype.showModal ??= function showModal() { this.open = true; };
window.HTMLDialogElement.prototype.close ??= function close() { this.open = false; };
let hidden = false;
Object.defineProperty(document, "visibilityState", { get: () => (hidden ? "hidden" : "visible") });
const messages = new window.EventTarget();
Object.defineProperty(window.navigator, "serviceWorker", { value: messages });
const routes = new Map();
const calls = [];
window.fetch = async (path, { method = "GET", body } = {}) => {
  const route = `${method} ${path.split("?")[0]}`;
  calls.push({ route, body: body && JSON.parse(body) });
  const reply = await routes.get(route);
  if (reply === undefined) throw new TypeError(`sem resposta: ${route}`);
  const { httpStatus = 200, ...data } = reply;
  return { ok: httpStatus < 400, status: httpStatus, json: async () => data };
};
Object.assign(globalThis, { window, document });
const every = globalThis.setInterval;
globalThis.setInterval = (...options) => every(...options).unref();
routes.set("GET /sessao", person());
routes.set("GET /sugestoes", inbox());
routes.set("POST /sugestoes/vistas", { resultado: "feito" });
await import("../../app/static/app.js");

const $ = (id) => document.getElementById(id);
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));
const asked = (route) => calls.filter((call) => call.route === route);
const cards = () => [...document.querySelectorAll("#offers-inbox-list li")].map((node) => node.textContent);
let turn = 0;
async function become(next, view = inbox()) {
  routes.set("GET /sugestoes", view);
  turn += 1;
  routes.set("GET /sessao", { ...next, email: `${turn}@demo.example` }); // outra pessoa: a caixa recomeça
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
}
async function click(node) {
  node.click();
  await settle();
}
await settle();
const openedAt = { area: $("offers-inbox").closest("[hidden]"), hash: window.location.hash };

beforeEach(() => {
  calls.length = 0;
});

test("quem abre por um aviso do navegador chega às sugestões", async () => {
  assert.deepEqual(openedAt, { area: null, hash: "" });
  await click($("area-operations"));
  assert.notEqual($("offers-inbox").closest("[hidden]"), null);
  messages.dispatchEvent(Object.assign(new window.Event("message"), { data: { abrir: "sugestoes" } }));
  assert.equal($("offers-inbox").closest("[hidden]"), null);
});

test("no meio de outra área, a página avisa sem dizer qual peça, e só conta como vista ao abrir", async () => {
  await click($("area-operations"));
  await become(person(), inbox([offer("1")]));
  assert.equal($("offers-alert").hidden, false);
  assert.equal($("offers-alert-text").textContent, "Venda 901 tem uma sugestão.");
  assert.equal($("offers-alert-text").getAttribute("role"), "status");
  assert.equal($("area-offers").getAttribute("aria-label"), "Sugestões, 1 nova");
  assert.equal($("area-offers-count").textContent, "1");
  assert.equal(asked("POST /sugestoes/vistas").length, 0);
  await click($("offers-alert-open"));
  assert.deepEqual(asked("POST /sugestoes/vistas").map(({ body }) => body), [{ ids: ["1"] }]);
  assert.deepEqual([$("offers-alert").hidden, $("area-offers-count").hidden], [true, true]);
  assert.equal(cards().length, 1);
  assert.match(cards()[0], /Venda 901Está levando Bomba de drenagem \(código BOMBA-1\)\.Ofereça também Anel de vedação\.Confira a medida\..*Norte · havia 4 em estoque.*Vale por 10 minutos/);
});

test("com a aba escondida nada é perguntado nem marcado como visto", async () => {
  await become(person(), inbox());
  await click($("area-offers"));
  routes.set("GET /sugestoes", inbox([offer("1")]));
  calls.length = 0;
  hidden = true;
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
  assert.deepEqual(calls, []);
  hidden = false;
  document.dispatchEvent(new window.Event("visibilitychange"));
  await settle();
  assert.equal(asked("POST /sugestoes/vistas").length, 1);
});

test("o que falta para receber é dito, e o que a pessoa não alcança não aparece", async () => {
  await click($("area-offers"));
  for (const [more, text] of [
    [{}, /Nenhuma sugestão agora/],
    [{ modo: "off" }, /desligadas nesta empresa/],
    [{ modo: "shadow" }, /em teste, sem avisar ninguém/],
    [{ avisos_liberados: false }, /desligadas neste servidor/],
    [{ computador_autorizado: false }, /computador não está autorizado/],
    [{ pausada: true }, /Você pausou/],
  ]) {
    await become(person(), inbox([], more));
    assert.match($("offers-inbox-list").textContent, text);
  }
  assert.deepEqual([$("offers-rules").hidden, $("offer-checks").hidden], [true, true]);
  await become(person({ pode: ["chat"] }));
  assert.deepEqual([$("area-offers").hidden, asked("GET /sugestoes").length], [true, 6]);
});

test("pausar e retomar valem na hora, e uma falha é dita", async () => {
  await click($("area-offers"));
  await become(person(), inbox([offer("1")]));
  routes.set("POST /sugestoes/pausa", { resultado: "feito" });
  routes.set("GET /sugestoes", inbox([], { pausada: true }));
  await click($("offers-pause"));
  assert.deepEqual(asked("POST /sugestoes/pausa")[0].body, { pausada: true });
  assert.deepEqual([cards(), $("offers-pause").textContent], [[], "Retomar sugestões"]);
  routes.set("POST /sugestoes/pausa", { httpStatus: 503, detail: "O sistema está indisponível." });
  await click($("offers-pause"));
  assert.match($("offers-inbox-error").textContent, /indisponível/);
  assert.equal($("offers-pause").disabled, false);
});

test("a resposta é da pessoa, e o que já saiu da tela ainda pode ser respondido", async () => {
  await click($("area-offers"));
  await become(person(), inbox([offer("1")]));
  const buttons = (id) => [...$(id).querySelectorAll("button")];
  assert.deepEqual(buttons("offers-inbox-list").map(({ textContent }) => textContent), ["Já ofereci", "Dispensar", "Incompatível"]);
  assert.equal(buttons("offers-inbox-list")[0].getAttribute("aria-label"), "Já ofereci: Anel de vedação, venda 901");
  assert.equal($("offers-recent").hidden, true);
  routes.set("POST /sugestoes/1/resposta", { resultado: "feito" });
  routes.set("GET /sugestoes", inbox([], { recentes: [{ ...offer("1"), oferecida: true }] }));
  await click(buttons("offers-inbox-list")[0]);
  assert.deepEqual(asked("POST /sugestoes/1/resposta").map(({ body }) => body), [{ resposta: "ja_ofereci" }]);
  assert.match($("offers-recent-list").textContent, /Venda 901: Anel de vedação para quem levou Bomba.*Você disse que ofereceu/);
  assert.deepEqual(buttons("offers-recent-list").map(({ textContent }) => textContent), ["Não quis", "Incompatível"]);
  routes.set("POST /sugestoes/1/resposta", { httpStatus: 409, detail: "Você já respondeu a esta sugestão." });
  await click(buttons("offers-recent-list")[0]);
  assert.match($("offers-inbox-error").textContent, /já respondeu/);
  assert.equal($("offer-results").hidden, true); // o vendedor não vê os números da equipe
});

test("trocar de pessoa limpa a tela antes da resposta, e a resposta atrasada não aparece", async () => {
  await click($("area-offers"));
  await become(person(), inbox([offer("1")]));
  let answer;
  const late = new Promise((resolve) => { answer = resolve; });
  await become(person(), late);
  assert.deepEqual(cards(), []);
  await become(person({ pode: ["chat"] }));
  answer(inbox([offer("2")]));
  await settle();
  assert.deepEqual([cards(), $("offers-alert").hidden], [[], true]);
});

test("sem liberar no servidor, os avisos do navegador explicam e não oferecem o botão", async () => {
  await click($("area-offers"));
  await become(person(), inbox());
  assert.match($("offers-notices-text").textContent, /não estão liberados neste servidor/);
  assert.equal($("offers-notices-change").hidden, true);
});

// --- o estado, sem a página -----------------------------------------------------------

function store(view, notices = {}) {
  const waits = [];
  const posts = [];
  let reply = view;
  let time = Date.parse(view.agora ?? 0);
  const offers = createOffers({
    request: async (path, { method } = {}) => {
      if (method) posts.push(path);
      if (reply instanceof Error) throw reply;
      return reply;
    },
    notices: { state: async () => "off", subscribe: async () => null, unsubscribe: async () => {}, ...notices },
    clock: () => time,
    chance: () => 0,
    timers: { set: (_, delay) => waits.push(delay), clear() {} },
  });
  return { offers, waits, posts, answer: (next) => { reply = next; }, pass: (ms) => { time += ms; } };
}
const here = { present: true, tab: true, area: false };

test("pergunta com calma: menos quando desligada ou sem resposta, e nunca escondida", async () => {
  const { offers, waits, answer } = store(inbox());
  offers.follow(here);
  await settle();
  answer(new Error("fora"));
  await offers.refresh();
  await offers.refresh();
  assert.equal(offers.state.lost, true);
  answer(inbox([], { modo: "off" }));
  await offers.refresh();
  assert.deepEqual(waits, [10000, 20000, 40000, 60000]);
  offers.follow({ ...here, tab: false });
  await offers.refresh();
  assert.equal(waits.length, 4);
});

test("vencida, a sugestão sai da tela mesmo sem outra resposta", async () => {
  const { offers, pass } = store(inbox([offer("1")]));
  offers.follow(here);
  await settle();
  assert.equal(offers.fresh().length, 1);
  pass(11 * 60_000);
  assert.deepEqual([offers.valid(), offers.fresh()], [[], []]);
});

test("ligar os avisos só chega ao servidor se a pessoa permitir, e desligar começa pelo servidor", async () => {
  const order = [];
  const view = inbox([], { navegador: { liberados: true, chave: "QQ", ligados: false } });
  const refused = store(view);
  refused.offers.follow(here);
  await settle();
  await refused.offers.allowNotices();
  assert.deepEqual(refused.posts, []);
  const allowed = store(view, { subscribe: async (confirm, send) => { await send({ endereco: await confirm() }); }, unsubscribe: async (confirm) => { await confirm(); order.push(...allowed.posts, "navegador"); } });
  allowed.offers.follow(here);
  await settle();
  await allowed.offers.allowNotices();
  await allowed.offers.stopNotices();
  assert.deepEqual(order, ["/sugestoes/navegador", "/sugestoes/navegador/desligamento", "navegador"]);
});

// --- o navegador ----------------------------------------------------------------------

function browser({ permission = "default", answer = "granted" } = {}) {
  const log = [];
  let subscription = null;
  const registration = {
    pushManager: {
      getSubscription: async () => subscription,
      async subscribe({ userVisibleOnly, applicationServerKey }) {
        log.push(["subscribe", userVisibleOnly, [...applicationServerKey]]);
        subscription = { endpoint: "https://fcm.googleapis.com/x", getKey: (name) => new Uint8Array(name === "auth" ? [251, 255] : [1]).buffer, unsubscribe: async () => { log.push("unsubscribe"); subscription = null; } };
        return subscription;
      },
    },
  };
  const page = {
    isSecureContext: true,
    PushManager: {},
    Notification: { permission, requestPermission: async () => { page.Notification.permission = answer; return answer; } },
    navigator: {
      locks: { request: (_, work) => work() },
      serviceWorker: { register: async (path) => log.push(path), getRegistration: async () => registration },
    },
  };
  return { page, log };
}
const ready = inbox([], { navegador: { liberados: true, chave: "AQ-_", ligados: false } });

test("cada impedimento do navegador tem o seu motivo, do que não depende da pessoa ao que depende", async () => {
  const cases = [
    ["server", {}, inbox()],
    ["insecure", { isSecureContext: false }, ready],
    ["unsupported", { PushManager: undefined }, ready],
    ["unsupported", { navigator: {} }, ready],
    ["computer", {}, { ...ready, computador_autorizado: false }],
    ["denied", { Notification: { permission: "denied" } }, ready],
    ["off", {}, ready],
    ["off", {}, { ...ready, navegador: { ...ready.navegador, ligados: true } }], // o servidor lembra, o navegador não
  ];
  for (const [expected, changes, view] of cases) {
    assert.equal(await createBrowserNotices({ ...browser().page, ...changes }).state(view), expected);
  }
});

test("a inscrição só nasce do consentimento, troca a anterior e vai no formato do servidor", async () => {
  const no = browser({ answer: "denied" });
  const key = async () => "AQ-_";
  const sent = [];
  const send = async (target) => { sent.push(target); };
  await createBrowserNotices(no.page).subscribe(key, send);
  assert.deepEqual(sent, []);
  assert.deepEqual(no.log, []);
  const yes = browser();
  const notices = createBrowserNotices(yes.page);
  await notices.subscribe(key, send);
  assert.deepEqual(sent.pop(), { endereco: "https://fcm.googleapis.com/x", chave: "AQ", segredo: "-_8" });
  await notices.subscribe(key, send);
  const made = ["subscribe", true, [1, 15, 191]];
  assert.deepEqual(yes.log, ["/static/push-worker.js", made, "/static/push-worker.js", "unsubscribe", made]);
  assert.equal(await notices.state({ ...ready, navegador: { ...ready.navegador, ligados: true } }), "on");
  const kept = yes.log.length;
  await notices.subscribe(async () => null, send);
  await assert.rejects(notices.unsubscribe(async () => { throw new Error("servidor"); }), /servidor/);
  assert.equal(yes.log.length, kept); // sem a resposta do servidor, a inscrição fica
  await notices.unsubscribe(async () => {});
  assert.equal(yes.log.at(-1), "unsubscribe");
});

test("sem trava entre as abas nada é ligado, e o que já estava ligado ainda pode ser desligado", async () => {
  const { page, log } = browser();
  const allowed = { ...ready, navegador: { ...ready.navegador, ligados: true } };
  await createBrowserNotices(page).subscribe(async () => "AQ", async () => {}); // de quando havia trava
  const { locks: _, ...navigator } = page.navigator;
  const asked = [];
  const old = { ...page, navigator, Notification: { ...page.Notification, requestPermission: async () => { asked.push("permissão"); return "granted"; } } };
  const notices = createBrowserNotices(old);
  const before = log.length;
  await notices.subscribe(async () => { asked.push("chave"); return "AQ"; }, async () => { asked.push("envio"); });
  assert.deepEqual([asked, log.length], [[], before]);
  assert.equal(await notices.state(allowed), "on");
  await notices.unsubscribe(async () => false); // de outra sessão: o servidor não desligou
  assert.equal(await notices.state(allowed), "on");
  await notices.unsubscribe(async () => {});
  assert.deepEqual([log.at(-1), await notices.state(allowed), await notices.state(ready)], ["unsubscribe", "alone", "alone"]);
  assert.match(BLOCKED.alone, /sugestões aparecem nesta página/);
});

test("a inscrição que o servidor recusou é desfeita; sem resposta, ela fica, porque ele pode tê-la guardado", async () => {
  const endings = [[async () => false, "unsubscribe"], [async () => { throw Object.assign(new Error(), { status: 409 }); }, "unsubscribe"], [async () => { throw Object.assign(new Error(), { status: 0 }); }, "subscribe"]];
  for (const [send, last] of endings) {
    const { page, log } = browser();
    await createBrowserNotices(page).subscribe(async () => "AQ", send).catch(() => {});
    assert.equal([log.at(-1)].flat()[0], last);
  }
});

// --- o service worker -----------------------------------------------------------------

const ID = "0190a000-0000-7000-8000-000000000001";
async function worker({ answer = { mostrar: true }, status = 200, pages = [] } = {}) {
  const listeners = {};
  const shown = [];
  const asks = [];
  const opened = [];
  const self = {
    addEventListener: (name, work) => { listeners[name] = work; },
    registration: {
      showNotification: async (title, options) => { shown.push({ title, ...options, closed: false }); },
      getNotifications: async ({ tag }) => shown.filter((one) => one.tag === tag).map((one) => ({ close: () => { one.closed = true; } })),
    },
    clients: { matchAll: async () => pages, openWindow: async (url) => opened.push(url) },
  };
  const fetch = async (url, options) => {
    asks.push([url, options.method]);
    if (answer instanceof Error) throw answer;
    return { ok: status < 400, json: async () => answer };
  };
  runInNewContext(await read("push-worker.js"), { self, fetch, URL, AbortSignal });
  const fire = async (name, event) => {
    let work;
    listeners[name]({ ...event, waitUntil: (promise) => { work = promise; } });
    await work;
  };
  return { fire, shown, asks, opened, listeners };
}
const push = (content) => ({ data: { json: () => JSON.parse(content) } });

test("o aviso só aparece se o Teseu confirmar, e não diz nada da venda", async () => {
  const { fire, shown, asks, listeners } = await worker();
  await fire("push", push(JSON.stringify({ aviso: ID, texto: "não deve aparecer" })));
  assert.deepEqual(asks, [[`/sugestoes/navegador/${ID}/recebimento`, "POST"]]);
  assert.deepEqual([shown.length, shown[0].tag, shown[0].closed], [1, "teseu-sugestao", false]);
  assert.equal(shown[0].body, "Há uma sugestão para uma venda em andamento.");
  assert.deepEqual(Object.keys(listeners).sort(), ["notificationclick", "push"]); // nenhum pedido da página passa por ele
});

test("recusado, sem sessão, sem rede ou estragado: a notificação neutra some na hora", async () => {
  const cases = [[{ answer: { mostrar: false } }], [{ status: 401 }], [{ answer: new Error("sem rede") }], [{}, "{"], [{}, '{"aviso":"../sessao/saida"}']];
  for (const [options, content = JSON.stringify({ aviso: ID })] of cases) {
    const { fire, shown, asks } = await worker(options);
    await fire("push", push(content));
    assert.deepEqual(shown.map(({ tag, silent, closed }) => ({ tag, silent, closed })), [{ tag: "teseu-vazio", silent: true, closed: true }]);
    assert.ok(asks.length <= 1 && !asks.some(([url]) => url.includes("saida")));
  }
});

test("o clique volta para a página aberta, ou abre uma", async () => {
  const log = [];
  const notification = { close: () => log.push("close") };
  const page = { url: "http://bling-ai.localhost:8000/", postMessage: (data) => log.push(data.abrir), focus: async () => log.push("focus") };
  const open = await worker({ pages: [{ url: "http://bling-ai.localhost:8000/docs" }, page] });
  await open.fire("notificationclick", { notification });
  assert.deepEqual([log, open.opened], [["close", "sugestoes", "focus"], []]);
  const none = await worker();
  await none.fire("notificationclick", { notification });
  assert.deepEqual(none.opened, ["/#sugestoes"]);
});
