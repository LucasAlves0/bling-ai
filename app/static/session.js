// Estado e chamadas à API, sem acesso à página. O app.js desenha o que está em `state`.

const POLL_INTERVAL_MS = 1500;
const OFFLINE = "Não foi possível falar com a aplicação. Confira se o servidor está em execução.";
const RECONNECT = "O acesso ao Bling não está ativo. Conecte de novo e repita a ação.";

class RequestFailed extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

export function createSession({
  fetch,
  onChange = () => {},
  wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
}) {
  const state = {
    // checking | idle | running | connected | failed | reconnect | offline
    connection: { status: "checking", message: null },
    // idle | loading | ready | unavailable
    catalog: { status: "idle", names: new Map() },
    results: { loading: null, answer: null, page: null, total: null, error: null },
    detail: { open: false, loading: false, order: null, error: null },
  };
  let polling = false;
  let detailRequest = 0;

  function update(key, changes) {
    state[key] = { ...state[key], ...changes };
    onChange(state);
  }

  async function request(path, options = {}) {
    let response;
    try {
      response = await fetch(path, { cache: "no-store", ...options });
    } catch {
      throw new RequestFailed(0, OFFLINE);
    }
    let body = null;
    try {
      body = await response.json();
    } catch {
      // Sem JSON, vale a mensagem genérica abaixo.
    }
    if (response.ok && body !== null) return body;
    const detail = typeof body?.detail === "string" ? body.detail : null;
    throw new RequestFailed(response.status, detail ?? `A aplicação respondeu com um erro (HTTP ${response.status}).`);
  }

  // Um 409 numa consulta significa falta de autorização ou conexão ainda em andamento.
  async function explain(error) {
    if (error.status !== 409) return error.message;
    let status = null;
    try {
      ({ status } = await request("/auth/bling/status"));
    } catch {
      // Sem o status, orienta a reconectar.
    }
    if (status === "running") {
      update("connection", { status: "running", message: null });
      void poll();
      return "A conexão com o Bling está em andamento. Conclua a autorização e repita a ação.";
    }
    update("connection", { status: "reconnect", message: null });
    return RECONNECT;
  }

  async function poll() {
    if (polling) return;
    polling = true;
    try {
      for (;;) {
        const { status, error } = await request("/auth/bling/status");
        if (status !== "running") {
          const connected = status === "succeeded";
          update("connection", { status: connected ? "connected" : status, message: error?.message ?? null });
          if (connected) void loadCatalog();
          return;
        }
        update("connection", { status: "running", message: null });
        await wait(POLL_INTERVAL_MS);
      }
    } catch (error) {
      update("connection", { status: "offline", message: error.message });
    } finally {
      polling = false;
    }
  }

  async function connect() {
    if (state.connection.status === "running") return;
    update("connection", { status: "running", message: null });
    // Outra conta pode ser autorizada; os nomes precisam ser lidos de novo.
    update("catalog", { status: "idle", names: new Map() });
    try {
      await request("/auth/bling/connect", { method: "POST" });
    } catch (error) {
      if (error.status !== 409) {
        update("connection", { status: error.status ? "failed" : "offline", message: error.message });
        return;
      }
      // 409 aqui: já havia uma conexão em andamento; basta acompanhá-la.
    }
    await poll();
  }

  async function loadCatalog() {
    if (state.catalog.status === "loading" || state.catalog.status === "ready") return;
    update("catalog", { status: "loading" });
    try {
      const { situacoes } = await request("/pedidos/vendas/situacoes");
      update("catalog", { status: "ready", names: new Map(situacoes.map(({ id, nome }) => [id, nome])) });
    } catch (error) {
      update("catalog", { status: "unavailable" });
      if (error.status === 409) await explain(error);
    }
  }

  // Executa uma consulta por vez. `keep` mantém o resultado atual na tela até a resposta chegar.
  async function run(loading, keep, action) {
    if (state.results.loading) return;
    const cleared = keep ? {} : { answer: null, page: null, total: null };
    update("results", { ...cleared, loading, error: null });
    try {
      const changes = await action();
      update("results", { ...changes, loading: null });
      if (changes.page) void loadCatalog();
      if (changes.total?.precisa_reconectar) update("connection", { status: "reconnect", message: null });
    } catch (error) {
      update("results", { loading: null, error: await explain(error) });
    }
  }

  async function ask(question) {
    const mensagem = question.trim();
    if (!mensagem) return;
    await run("question", false, async () => {
      const body = await request("/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mensagem }),
      });
      return { answer: body.resposta, page: body.consulta, total: body.total };
    });
  }

  // Período e limite vêm da consulta exibida, então a pergunta não passa de novo pelo modelo.
  async function goToPage(number) {
    const { page } = state.results;
    if (!page || !number) return;
    await run("page", true, async () => {
      const query = new URLSearchParams({
        data_inicial: page.data_inicial,
        data_final: page.data_final,
        pagina: number,
        limite: page.limite,
      });
      return { page: await request(`/pedidos/vendas?${query}`), answer: null };
    });
  }

  const nextPage = () => goToPage(state.results.page?.proxima_pagina);
  const previousPage = () => goToPage((state.results.page?.pagina ?? 1) - 1);

  async function calculateTotal() {
    const period = state.results.page ?? state.results.total;
    if (!period) return;
    await run("total", true, async () => {
      const query = new URLSearchParams({ data_inicial: period.data_inicial, data_final: period.data_final });
      return { total: await request(`/pedidos/vendas/total?${query}`), answer: null };
    });
  }

  async function openDetail(id) {
    const current = ++detailRequest;
    update("detail", { open: true, loading: true, order: null, error: null });
    try {
      const order = await request(`/pedidos/vendas/${id}`);
      if (current === detailRequest) update("detail", { loading: false, order });
    } catch (error) {
      const message = await explain(error);
      if (current === detailRequest) update("detail", { loading: false, error: message });
    }
  }

  function closeDetail() {
    detailRequest += 1;
    update("detail", { open: false, loading: false, order: null, error: null });
  }

  return { state, start: poll, connect, ask, nextPage, previousPage, calculateTotal, openDetail, closeDetail };
}

export function statusLabel(catalog, situacao) {
  const id = situacao?.id;
  if (id === undefined || id === null) return "Não informada";
  if (catalog.names.has(id)) return catalog.names.get(id);
  if (catalog.status === "loading") return "Carregando nome…";
  return `Nome indisponível (ID ${id})`;
}

export function formatDate(value) {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value ?? "");
  // O Bling envia 0000-00-00 quando a data não foi preenchida.
  if (!match || match[1] === "0000") return "Não informada";
  return `${match[3]}/${match[2]}/${match[1]}`;
}

export function formatMoney(value) {
  const number = value === null || value === undefined || value === "" ? NaN : Number(value);
  if (!Number.isFinite(number)) return "Não informado";
  return number.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
}

export function formatPeriod({ data_inicial: start, data_final: end }) {
  return start === end ? formatDate(start) : `${formatDate(start)} a ${formatDate(end)}`;
}
