// As duas páginas reais em um DOM simulado, sem rede.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { registerHooks } from "node:module";
import { test } from "node:test";

import { JSDOM } from "jsdom";

const STATIC = new URL("../../static/", import.meta.url);
const HOSTILE = "<img src=x onerror=alert(1)>";
const settle = () => new Promise((resolve) => setTimeout(resolve, 5));

// No servidor, /shared/ é uma rota; aqui, a pasta correspondente.
registerHooks({
  resolve: (specifier, context, next) =>
    next(specifier.startsWith("/shared/") ? new URL(`.${specifier}`, STATIC).href : specifier, context),
});

async function open(page, routes, extras = {}) {
  const html = await readFile(new URL(`${page}/index.html`, STATIC), "utf8");
  const { window } = new JSDOM(html, { url: "http://127.0.0.1/" });
  const calls = [];
  window.fetch = async (path, { method, body }) => {
    calls.push({ method, path, body: body && JSON.parse(body) });
    let reply = routes[`${method} ${path}`];
    if (reply === undefined) throw new Error(`rota inesperada: ${method} ${path}`);
    if (reply instanceof Error) throw reply;
    const status = typeof reply === "number" ? reply : 200;
    if (status >= 400) reply = { detail: `erro ${status}` };
    return { ok: status < 400, status, json: async () => reply };
  };
  const timers = [];
  Object.assign(window, extras);
  Object.assign(globalThis, { window, document: window.document, Node: window.Node, fetch: window.fetch });
  const realTimeout = globalThis.setTimeout;
  globalThis.setTimeout = (action, delay, ...rest) =>
    delay === 1000 ? timers.push(action) : realTimeout(action, delay, ...rest); // o painel se atualiza a cada 1 s
  await import(`../../static/${page}/app.js`);
  await settle();
  const $ = (id) => window.document.getElementById(id);
  const submit = async (id) => {
    $(id).dispatchEvent(new window.Event("submit", { cancelable: true }));
    await settle();
  };
  const click = async (node) => {
    node.click();
    await settle();
  };
  const button = (label) => [...window.document.querySelectorAll("button")].find((node) => node.textContent === label);
  return { window, calls, $, submit, click, button, routes, refresh: async () => { timers.shift()(); await settle(); } };
}

test("página do vendedor: do pareamento à avaliação", async () => {
  let channel;
  class EventSource {
    constructor() {
      this.listeners = {};
      this.readyState = 1;
      channel = this;
    }
    addEventListener(name, action) { this.listeners[name] = action; }
    close() { this.readyState = 2; }
    async emit(name, data = {}) {
      this.listeners[name]({ data: JSON.stringify(data) });
      await settle();
    }
  }
  const session = { nome: HOSTILE, pausado: false };
  const { $, submit, click, button, calls, routes } = await open("device", {
    "GET /api/sessao": 401, "POST /api/pareamento": session, "PATCH /api/sessao": { ...session, pausado: true },
    "GET /api/relogio": { agora_ms: 1 }, "POST /api/recibos": 204, "POST /api/avaliacoes": 204, "DELETE /api/sessao": 204,
  }, { EventSource });

  assert.deepEqual([$("pairing").hidden, $("session").hidden, $("status").textContent], [false, true, "Não pareado"]);
  $("code").value = "ABCD-EFGH";
  await submit("pairing");
  assert.deepEqual([$("pairing").hidden, $("session").hidden, $("code").value], [true, false, ""]);
  assert.equal($("name").textContent, HOSTILE);
  assert.equal($("name").querySelector("img"), null); // texto, não HTML
  assert.match($("permission").textContent, /não oferece notificações/);

  await channel.emit("conectado");
  assert.equal($("status").textContent, "Recebendo avisos");
  await channel.emit("aviso", { id: "n1", titulo: "t", mensagem: HOSTILE, vale_por_ms: 1 });
  assert.equal($("notices").querySelector("img"), null);
  assert.match($("notices").textContent, /não exibido: sem suporte/);
  await click(button("Não era a minha venda"));
  assert.deepEqual(calls.at(-1).body, { id: "n1", correto: false });
  assert.match($("notices").textContent, /não era a sua venda/);

  await click($("pause"));
  assert.equal($("pause").textContent, "Voltar a receber avisos");
  await channel.emit("substituida");
  assert.deepEqual([$("take-over").hidden, $("status").textContent], [false, "Avisos abertos em outra aba"]);
  routes["GET /api/sessao"] = session;
  await click($("take-over"));
  assert.equal($("status").textContent, "Reconectando…");
  await click($("leave"));
  assert.deepEqual([$("ended").textContent, $("notices").children.length], ["O pareamento foi encerrado.", 0]);
  routes["GET /api/sessao"] = new TypeError("rede");
  await click($("retry"));
  assert.deepEqual([$("retry").hidden, $("status").textContent], [false, "Aplicação fora do ar"]);
});

const STAGE = { descricao: "Etapa fictícia", amostras: 2, media: 1.5, mediana: 1.5, p95: null, p99: null, maximo: 2 };
const EVENT = {
  numero: 1, pedido: "ped-aaaaaa", acao: "updated", recebido_em: "2026-12-22T12:00:00Z", marca: HOSTILE,
  resultado: "processado", motivo: "sem_dispositivo", vendedor_no_evento: null, vendedor_no_detalhe: "vend-a", loja: null,
  itens_no_detalhe: 2, mudancas: [{ tipo: "quantidade", produto: "0001", de: "1", para: "2" }, { tipo: "novo_tipo", produto: null, de: null, para: null }],
  tempos_ms: { obter_detalhe: 12.3 },
};
const STATE = {
  modo: "simulated", autorizado: true, empresa_conhecida: true, situacoes_ativas: "Em aberto", avisos_ligados: true, regra: true,
  termina_em_minutos: 10, vendedores: [{ apelido: "vend-a", rotulo: "Vendedor A" }], lojas: [{ apelido: "loja-a", rotulo: null }],
  dispositivos: [{ id: "d1", nome: HOSTILE, vendedor: "vend-a", loja: null, conectado: true, pausado: false, permissao: "granted" }],
  consumo: { eventos_por_pedido: 1, requisicoes_por_pedido: 1, eventos_na_fila: 0 },
  metricas: {
    contadores: { aceitos: 3 }, suprimidos: { sem_vendedor: 1 }, rejeitados: {}, tempos_ms: { validar: STAGE },
    processo: { memoria_mb: 50, tokens_de_ia: 0 },
  },
  eventos: [EVENT],
};

test("painel: estado, pareamento, cenário e falhas", async () => {
  const { $, submit, click, button, calls, routes, refresh, window } = await open("panel", {
    "GET /api/estado": STATE, "GET /api/simulador": [{ nome: "x", titulo: "Cenário", esperado: "Um aviso" }],
    "POST /api/simulador/x": { status: "iniciado" }, "POST /api/pareamentos": { codigo: "ABCDEFGH" },
    "POST /api/avisos": {}, "POST /api/limpeza": 204, "DELETE /api/dispositivos/d1": 204, "POST /api/marcas": { marcado_em: "2026-12-22T12:00:00Z" },
  });

  assert.deepEqual([$("status").textContent, $("simulator").hidden, $("marks").hidden], ["Modo simulado · receptor pronto", false, true]);
  assert.equal($("expected").textContent, "Esperado: Um aviso.");
  assert.equal(window.document.querySelector("img"), null);
  assert.match($("events").textContent, /processado \(sem dispositivo\).*quantidade 0001: 1 → 2; novo_tipo.*ausente/);
  assert.match($("times").textContent, /Etapa fictícia21,51,5——2/);
  assert.match($("counters").textContent, /suprimido: sem vendedor1/);

  $("label").value = " Caixa 1 ";
  await submit("pairing");
  assert.deepEqual(calls.find(({ path }) => path === "/api/pareamentos").body, { vendedor: "vend-a", loja: null, nome: "Caixa 1" });
  assert.equal($("code").textContent, "Código para Caixa 1: ABCD-EFGH");
  for (const [node, path] of [
    [$("play"), "/api/simulador/x"], [$("notices"), "/api/avisos"], [$("clear"), "/api/limpeza"], [button("Revogar"), "/api/dispositivos/d1"],
  ]) {
    await click(node);
    assert.ok(calls.some((call) => call.path === path), path);
  }
  $("action").value = "Incluir";
  await submit("marking");
  assert.match($("marked").textContent, /^Marcado às/);

  routes["POST /api/simulador/x"] = 409;
  await click($("play"));
  assert.equal($("message").textContent, "erro 409");
  routes["GET /api/estado"] = new TypeError("rede");
  await refresh();
  assert.equal($("status").textContent, "Experimento fora do ar");

  // Modo real, antes da autorização, sem nada observado.
  routes["POST /api/bling/autorizacao"] = { url: "https://www.bling.com.br/x" };
  routes["GET /api/estado"] = { ...STATE, modo: "real", autorizado: false, regra: false, vendedores: [], dispositivos: [], eventos: [] };
  let opened;
  window.open = (url) => { opened = url; };
  await refresh();
  assert.deepEqual([$("authorize").hidden, $("status").textContent], [false, "Modo real · falta autorizar"]);
  assert.match($("facts").textContent, /sem regra: só observa/);
  assert.match($("devices").textContent, /Nenhum dispositivo pareado/);
  await click($("authorize"));
  assert.equal(opened, "https://www.bling.com.br/x");
});
