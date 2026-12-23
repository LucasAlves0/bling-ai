// Sessão, canal de avisos e notificações do Chrome, sem acesso à página. O app.js desenha `state`.

const SHOW_TIMEOUT_MS = 3000;
const CLOCK_SAMPLES = 5;
const HISTORY_SIZE = 20;
const CLOSED = 2; // EventSource.CLOSED

export function createReceiver({
  fetch,
  EventSource,
  Notification, // undefined quando o navegador não oferece notificações
  onChange = () => {},
  now = () => Date.now(),
  elapsed = () => performance.now(),
  setTimer = setTimeout,
  focusPage = () => {},
}) {
  const state = {
    session: "checking", // checking | unpaired | paired | offline
    ended: null, // expirado | revogado | substituido | encerrado | outra_aba
    name: null,
    paused: false,
    channel: "off", // off | connecting | on
    permission: Notification?.permission ?? "indisponivel",
    notices: [], // {id, message, outcome, rating}
    error: null,
  };
  let source = null;
  let clock = Promise.resolve(0);
  const seen = new Set();

  function update(changes) {
    Object.assign(state, changes);
    onChange(state);
  }

  async function request(method, path, body) {
    const options = { method, cache: "no-store" };
    if (body !== undefined) {
      options.headers = { "Content-Type": "application/json" };
      options.body = JSON.stringify(body);
    }
    const response = await fetch(path, options);
    const data = response.status === 204 ? null : await response.json().catch(() => null);
    if (response.ok) return data;
    throw Object.assign(new Error(data?.detail ?? "A aplicação respondeu com um erro."), { status: response.status });
  }

  // Encerra o canal e esquece os avisos: outra pessoa pode parear este computador em seguida.
  function unpair(reason) {
    source?.close();
    source = null;
    seen.clear();
    update({ session: "unpaired", ended: reason, name: null, paused: false, channel: "off", notices: [], error: null });
  }

  function paired({ nome, pausado }) {
    update({ session: "paired", ended: null, name: nome, paused: pausado, error: null });
    void reportPermission();
    openChannel();
  }

  async function start() {
    try {
      paired(await request("GET", "/api/sessao"));
    } catch (error) {
      if (error.status === 401) unpair(state.ended);
      else update({ session: "offline", channel: "off" });
    }
  }

  async function pair(code) {
    try {
      paired(await request("POST", "/api/pareamento", { codigo: code.replace(/[\s-]/g, "") }));
    } catch (error) {
      update({ error: error.status ? error.message : "Não foi possível falar com a aplicação." });
    }
  }

  // Diferença entre o relógio do servidor e o deste computador, pela resposta mais rápida.
  // O erro é de no máximo metade da ida e volta.
  async function measureClock() {
    let best = null;
    for (let sample = 0; sample < CLOCK_SAMPLES; sample += 1) {
      const before = now();
      const { agora_ms: server } = await request("GET", "/api/relogio");
      const after = now();
      if (!best || after - before < best.trip) best = { trip: after - before, offset: server - (before + after) / 2 };
    }
    return best.offset;
  }

  function openChannel() {
    source?.close();
    const channel = new EventSource("/api/avisos");
    source = channel;
    const listen = (name, action) => channel.addEventListener(name, (event) => {
      if (channel === source) action(event);
    });
    update({ channel: "connecting" });
    listen("conectado", () => {
      clock = measureClock().catch(() => 0);
      update({ channel: "on" });
    });
    listen("aviso", (event) => void receive(JSON.parse(event.data)));
    listen("encerrada", (event) => unpair(JSON.parse(event.data).motivo));
    listen("substituida", () => {
      channel.close();
      update({ channel: "off", ended: "outra_aba" });
    });
    listen("error", () => {
      update({ channel: channel.readyState === CLOSED ? "off" : "connecting" });
      // Fechado: o servidor recusou. A sessão diz se expirou ou se a aplicação saiu do ar.
      if (channel.readyState === CLOSED) void start();
    });
  }

  async function receive({ id, titulo, mensagem, vale_por_ms: validFor }) {
    const receivedAt = now();
    const started = elapsed();
    if (seen.has(id)) return; // reenviado depois de uma reconexão
    seen.add(id);
    const entry = { id, message: mensagem, outcome: "recebido", rating: null };
    update({ notices: [entry, ...state.notices].slice(0, HISTORY_SIZE) });
    const outcome = await show(id, titulo, mensagem, validFor);
    const shownAfter = outcome === "exibido" ? elapsed() - started : null;
    entry.outcome = outcome;
    onChange(state);
    try {
      await request("POST", "/api/recibos", {
        id, resultado: outcome, recebido_em_ms: receivedAt, diferenca_ms: await clock, exibicao_ms: shownAfter,
      });
    } catch {
      // Sem o recibo, só a medição se perde; o aviso já foi tratado.
    }
  }

  function show(id, title, body, validFor) {
    if (!Notification) return Promise.resolve("indisponivel");
    if (Notification.permission !== "granted") return Promise.resolve("negado");
    return new Promise((resolve) => {
      let notification;
      try {
        // O mesmo `tag` faz o sistema substituir, e não empilhar, um aviso repetido.
        notification = new Notification(title, { body, tag: id });
      } catch {
        resolve("falho");
        return;
      }
      notification.onshow = () => resolve("exibido");
      notification.onerror = () => resolve("falho");
      notification.onclick = () => {
        focusPage();
        notification.close();
      };
      setTimer(() => resolve("solicitado"), SHOW_TIMEOUT_MS); // sem confirmação do sistema
      setTimer(() => notification.close(), validFor);
    });
  }

  async function reportPermission() {
    try {
      await request("PATCH", "/api/sessao", { permissao: state.permission });
    } catch {
      // Informação só para o painel.
    }
  }

  // Precisa partir de um clique: o Chrome ignora pedidos automáticos de permissão.
  async function askPermission() {
    if (!Notification) return;
    update({ permission: await Notification.requestPermission() });
    if (state.session === "paired") await reportPermission();
  }

  async function act(action) {
    try {
      await action();
      update({ error: null });
    } catch (error) {
      if (error.status === 401) unpair("encerrado");
      else update({ error: error.status ? error.message : "Não foi possível falar com a aplicação." });
    }
  }

  const setPaused = (paused) => act(async () => {
    const { pausado } = await request("PATCH", "/api/sessao", { pausado: paused });
    update({ paused: pausado });
  });

  const leave = () => act(async () => {
    await request("DELETE", "/api/sessao");
    unpair("encerrado");
  });

  const rate = (id, correct) => act(async () => {
    await request("POST", "/api/avaliacoes", { id, correto: correct });
    const entry = state.notices.find((notice) => notice.id === id);
    if (entry) entry.rating = correct;
  });

  return { state, start, pair, askPermission, setPaused, leave, rate, useThisTab: openChannel };
}
