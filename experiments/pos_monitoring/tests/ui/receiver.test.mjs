// Sessão, canal e notificações do dispositivo, com navegador e API simulados.
import assert from "node:assert/strict";
import { test } from "node:test";

import { createReceiver } from "../../static/device/receiver.js";

const SESSION = { nome: "Caixa 1", pausado: false };
const NOTICE = { id: "n1", titulo: "Título fictício", mensagem: "Mensagem fictícia", vale_por_ms: 60_000 };
const settle = () => new Promise((resolve) => setTimeout(resolve, 2));

function setup({ permission = "granted", routes = {}, show = "onshow", notifications = true, now } = {}) {
  const table = {
    "GET /api/sessao": SESSION, "POST /api/pareamento": SESSION, "PATCH /api/sessao": SESSION,
    "GET /api/relogio": { agora_ms: 5_000 }, "DELETE /api/sessao": 204, "POST /api/recibos": 204,
    "POST /api/avaliacoes": 204, ...routes,
  };
  const calls = [];
  const fetch = async (path, { method, body }) => {
    calls.push({ method, path, body: body && JSON.parse(body) });
    let reply = table[`${method} ${path}`];
    if (typeof reply === "function") reply = reply();
    if (reply instanceof Error) throw reply;
    const status = typeof reply === "number" ? reply : 200;
    return { ok: status < 400, status, json: async () => (status < 400 ? reply : { detail: `erro ${status}` }) };
  };

  const channels = [];
  class EventSource {
    constructor(url) {
      Object.assign(this, { url, readyState: 1, listeners: {} });
      channels.push(this);
    }
    addEventListener(name, action) { this.listeners[name] = action; }
    close() { this.readyState = 2; }
    async emit(name, data = {}) {
      this.listeners[name]({ data: JSON.stringify(data) });
      await settle();
    }
  }

  const shown = [];
  class Notification {
    static permission = permission;
    static requestPermission = async () => (Notification.permission = "granted");
    constructor(title, options) {
      if (show === "throw") throw new TypeError("não suportado");
      Object.assign(this, { title, ...options, closed: false });
      shown.push(this);
      queueMicrotask(() => this[show]?.());
    }
    close() { this.closed = true; }
  }

  const timers = [];
  let focused = 0;
  const receiver = createReceiver({
    fetch, EventSource, Notification: notifications ? Notification : undefined, now: now ?? (() => 1_000), elapsed: () => 0,
    setTimer: (action, delay) => timers.push({ action, delay }), focusPage: () => { focused += 1; },
  });
  const receipts = () => calls.filter(({ path }) => path === "/api/recibos").map(({ body }) => body);
  return { receiver, state: receiver.state, table, calls, channels, shown, timers, receipts, Notification, focused: () => focused };
}

async function connected(options) {
  const page = setup(options);
  await page.receiver.start();
  await page.channels[0].emit("conectado");
  return page;
}

test("sem pareamento, a página pede o código e não abre canal", async () => {
  const { receiver, state, channels } = setup({ routes: { "GET /api/sessao": 401 } });
  await receiver.start();
  assert.deepEqual([state.session, channels.length], ["unpaired", 0]);
});

test("o código aceita espaços e hífen; um código recusado explica o motivo", async () => {
  const { receiver, state, calls, table } = setup({ routes: { "POST /api/pareamento": 403 } });
  await receiver.pair("ABCD-EF GH");
  assert.equal(calls[0].body.codigo, "ABCDEFGH");
  assert.equal(state.error, "erro 403");
  table["POST /api/pareamento"] = new TypeError("rede");
  await receiver.pair("x");
  assert.match(state.error, /Não foi possível/);
  table["POST /api/pareamento"] = SESSION;
  await receiver.pair("x");
  assert.deepEqual([state.session, state.name, state.error, state.channel], ["paired", "Caixa 1", null, "connecting"]);
});

test("um aviso vira notificação e recibo, com a diferença de relógio medida", async () => {
  const { state, channels, shown, receipts } = await connected();
  await channels[0].emit("aviso", NOTICE);
  assert.deepEqual([shown[0].title, shown[0].body, shown[0].tag], [NOTICE.titulo, NOTICE.mensagem, "n1"]);
  assert.equal(state.notices[0].outcome, "exibido");
  assert.deepEqual(receipts(), [
    { id: "n1", resultado: "exibido", recebido_em_ms: 1_000, diferenca_ms: 4_000, exibicao_ms: 0 },
  ]);
});

test("a diferença de relógio usa a resposta mais rápida", async () => {
  // Pares antes/depois: a segunda medição leva 10 ms; as outras, 1000 ms.
  const times = [0, 1_000, 2_000, 2_010, 3_000, 4_000, 5_000, 6_000, 7_000, 8_000, 9_000];
  const { channels, receipts } = await connected({ now: () => times.shift() });
  await channels[0].emit("aviso", NOTICE);
  assert.equal(receipts()[0].diferenca_ms, 5_000 - 2_005);
});

test("o mesmo aviso reenviado depois da reconexão não notifica de novo", async () => {
  const { state, channels, shown, receipts } = await connected();
  await channels[0].emit("aviso", NOTICE);
  await channels[0].emit("error"); // o navegador tenta reconectar sozinho
  await channels[0].emit("conectado");
  await channels[0].emit("aviso", NOTICE);
  assert.deepEqual([shown.length, receipts().length, state.notices.length], [1, 1, 1]);
});

test("sem permissão ou suporte, o aviso fica na página e o recibo diz por quê", async () => {
  for (const [options, outcome] of [
    [{ permission: "denied" }, "negado"], [{ permission: "default" }, "negado"], [{ notifications: false }, "indisponivel"],
    [{ show: "throw" }, "falho"], [{ show: "onerror" }, "falho"],
  ]) {
    const { state, channels, receipts } = await connected(options);
    await channels[0].emit("aviso", NOTICE);
    assert.deepEqual([state.notices[0].outcome, receipts()[0].resultado, receipts()[0].exibicao_ms], [outcome, outcome, null]);
  }
});

test("sem confirmação do sistema, o resultado não é contado como exibido", async () => {
  const { state, channels, timers, receipts } = await connected({ show: "nada" });
  await channels[0].emit("aviso", NOTICE);
  assert.deepEqual([state.notices[0].outcome, receipts().length], ["recebido", 0]);
  timers.find(({ delay }) => delay === 3_000).action();
  await settle();
  assert.deepEqual([state.notices[0].outcome, receipts()[0].resultado], ["solicitado", "solicitado"]);
});

test("a notificação fecha quando vence, e o clique traz a página", async () => {
  const { channels, shown, timers, focused } = await connected();
  await channels[0].emit("aviso", NOTICE);
  timers.find(({ delay }) => delay === 60_000).action();
  assert.equal(shown[0].closed, true);
  shown[0].closed = false;
  shown[0].onclick();
  assert.deepEqual([shown[0].closed, focused()], [true, 1]);
});

test("a permissão só é pedida por ação do vendedor e chega ao painel", async () => {
  const { receiver, state, calls } = await connected({ permission: "default" });
  assert.equal(state.permission, "default");
  await receiver.askPermission();
  assert.equal(state.permission, "granted");
  assert.deepEqual(calls.at(-1).body, { permissao: "granted" });
  const without = setup({ notifications: false });
  await without.receiver.askPermission();
  assert.equal(without.state.permission, "indisponivel");
});

test("queda da conexão mostra a reconexão e depois volta", async () => {
  const { state, channels } = await connected();
  channels[0].readyState = 0;
  await channels[0].emit("error");
  assert.deepEqual([state.channel, state.session], ["connecting", "paired"]);
  await channels[0].emit("conectado");
  assert.equal(state.channel, "on");
});

test("canal recusado consulta a sessão: vencida ou aplicação fora do ar", async () => {
  for (const [reply, session] of [[401, "unpaired"], [new TypeError("rede"), "offline"], [500, "offline"]]) {
    const { state, channels, table } = await connected();
    table["GET /api/sessao"] = reply;
    channels[0].readyState = 2;
    await channels[0].emit("error");
    assert.deepEqual([state.session, state.channel], [session, "off"]);
  }
});

test("ao encerrar, os avisos somem e um evento do canal antigo é ignorado", async () => {
  for (const reason of ["revogado", "expirado", "substituido"]) {
    const { receiver, state, channels, shown } = await connected();
    await channels[0].emit("aviso", NOTICE);
    await channels[0].emit("encerrada", { motivo: reason });
    assert.deepEqual([state.session, state.ended, state.name, state.notices, state.channel], ["unpaired", reason, null, [], "off"]);
    await receiver.pair("outro");
    await channels[0].emit("aviso", { ...NOTICE, id: "da-sessao-anterior" });
    assert.deepEqual([state.notices.length, shown.length], [0, 1]);
  }
});

test("uma confirmação atrasada não leva o aviso anterior à sessão nova", async () => {
  const { receiver, state, channels, timers } = await connected({ show: "nada" });
  await channels[0].emit("aviso", NOTICE);
  await receiver.leave();
  await receiver.pair("outro");
  timers.find(({ delay }) => delay === 3_000).action();
  await settle();
  assert.deepEqual(state.notices, []);
});

test("aberta em outra aba, esta para de receber até ser retomada", async () => {
  const { receiver, state, channels } = await connected();
  await channels[0].emit("substituida");
  assert.deepEqual([state.session, state.ended, state.channel, channels[0].readyState], ["paired", "outra_aba", "off", 2]);
  await receiver.start();
  assert.deepEqual([state.ended, state.channel, channels.length], [null, "connecting", 2]);
});

test("pausar, avaliar e desparear", async () => {
  const { receiver, state, channels, calls } = await connected({ routes: { "PATCH /api/sessao": { nome: "x", pausado: true } } });
  await receiver.setPaused(true);
  assert.equal(state.paused, true);
  await channels[0].emit("aviso", NOTICE);
  await receiver.rate("n1", false);
  assert.equal(state.notices[0].rating, false);
  assert.deepEqual(calls.at(-1).body, { id: "n1", correto: false });
  await receiver.rate("desconhecido", true);
  await receiver.leave();
  assert.deepEqual([state.session, state.ended], ["unpaired", "encerrado"]);
});

test("falhas das ações aparecem; sessão vencida volta ao pareamento", async () => {
  const { receiver, state, table } = await connected();
  for (const [reply, expected] of [[404, /erro 404/], [new TypeError("rede"), /Não foi possível/]]) {
    table["POST /api/avaliacoes"] = reply;
    await receiver.rate("n1", true);
    assert.match(state.error, expected);
  }
  table["DELETE /api/sessao"] = 401;
  await receiver.leave();
  assert.equal(state.session, "unpaired");
});

test("falha ao enviar o recibo ou ler o relógio não impede o aviso", async () => {
  const { state, channels, receipts, table } = await connected({ routes: { "GET /api/relogio": 500 } });
  await channels[0].emit("aviso", NOTICE);
  assert.equal(receipts()[0].diferenca_ms, 0);
  table["POST /api/recibos"] = new TypeError("rede");
  await channels[0].emit("aviso", { ...NOTICE, id: "n2" });
  assert.deepEqual(state.notices.map(({ outcome }) => outcome), ["exibido", "exibido"]);
});
