// Estado e chamadas à API, sem acesso à página. O app.js desenha o que está em `state`.

const POLL_INTERVAL_MS = 1500;
const RECONNECT = "O acesso ao Bling não está ativo. Conecte de novo e repita a ação.";

const NO_CATALOG = { status: "idle", names: new Map() };
// `again` repete a consulta que falhou, se tentar de novo puder dar certo. Só com um clique.
const NO_RESULTS = { loading: null, answer: null, page: null, total: null, comparison: null, error: null, again: null };
const NO_DETAIL = { open: false, loading: false, id: null, order: null, error: null, temporary: false };

export function createSales({
  request,
  onChange = () => {},
  wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
}) {
  const state = {
    // checking | idle | running | connected | failed | reconnect | offline
    // `link`: onde a pessoa autoriza, só para a sessão que começou a conexão
    connection: { status: "checking", message: null, link: null },
    // idle | loading | ready | unavailable
    catalog: NO_CATALOG,
    asked: null, // a última pergunta enviada. Não há histórico: a próxima toma o lugar dela
    results: NO_RESULTS, // do chat
    listing: NO_RESULTS, // da consulta direta
    detail: NO_DETAIL,
    named: false, // a empresa definiu o que são hoje, esta semana e este mês
    canTotal: true, // o faturamento é uma permissão à parte dos pedidos
    // O que o servidor deixa consultar. Sem unidades para escolher, só existe a empresa toda.
    scope: { whole: true, units: [], unit: null },
  };
  // Número da conexão atual. Toda resposta confere se ainda pertence a ela antes de mudar o estado.
  let connection = 0;
  // Quem acompanha a conexão agora. Trocar ou apagar este objeto dispensa quem acompanhava.
  let polling = null;
  let detailRequest = 0;

  function update(key, changes) {
    state[key] = { ...state[key], ...changes };
    onChange(state);
  }

  const setConnection = (status, message = null, link = null) => update("connection", { status, message, link });

  // Outra conta pode ser autorizada: nada da conexão anterior continua na tela nem volta para ela.
  function discardConnectionData() {
    connection += 1;
    detailRequest += 1;
    state.named = false;
    update("catalog", NO_CATALOG);
    state.asked = null;
    update("results", NO_RESULTS);
    update("listing", NO_RESULTS);
    update("detail", NO_DETAIL);
  }

  // Recomeçar o chat não mexe na consulta direta. Com uma resposta a caminho, espera por ela.
  function clearChat() {
    if (state.results.loading) return;
    state.asked = null;
    update("results", NO_RESULTS);
  }

  function allow(can, recorte) {
    state.canTotal = can.includes("faturamento");
    const units = recorte?.unidades ?? [];
    const whole = recorte?.empresa_toda ?? true;
    // Quem não alcança a empresa toda começa em uma unidade: para essa pessoa, não existe "todas".
    state.scope = { whole, units, unit: whole ? null : (units[0]?.id ?? null) };
  }

  // Nada do recorte anterior continua na tela, nem chega depois: vale para o chat, a lista, o total e o detalhe.
  function chooseUnit(id) {
    const { units, whole, unit } = state.scope;
    const next = units.find((item) => item.id === id)?.id ?? null;
    if (next === unit || (next === null && !whole)) return;
    state.scope = { ...state.scope, unit: next };
    discardConnectionData();
    if (state.connection.status === "connected") void loadCatalog();
  }

  const scoped = (values) => (state.scope.unit ? { ...values, unidade: state.scope.unit } : values);
  // Uma situação por parâmetro repetido, como a API lê uma lista.
  const search = ({ situacoes = [], ...values }) =>
    new URLSearchParams([...Object.entries(scoped(values)), ...situacoes.map((id) => ["situacoes", id])]);

  // Outra pessoa, outra empresa ou ninguém: nada do que estava na tela pode continuar, nem chegar depois.
  function reset() {
    polling = null;
    discardConnectionData();
    setConnection("checking");
  }

  // Mensagem de uma falha, ou null se ela já não interessa. Um 409 numa consulta significa falta
  // de autorização ou conexão ainda em andamento.
  async function explain(error, origin, place = "results") {
    if (origin !== connection) return null;
    if (error.status !== 409) return error.message;
    let status = null;
    try {
      ({ status } = await request("/auth/bling/status"));
    } catch {
      // Sem o status, orienta a reconectar.
    }
    if (origin !== connection) return null;
    if (status === "running") {
      // A conexão foi iniciada fora desta página. O aviso vale até ela terminar.
      discardConnectionData();
      setConnection("running");
      update(place, { error: "A conexão com o Bling está em andamento. Conclua a autorização e repita a ação." });
      void poll();
      return null;
    }
    setConnection("reconnect");
    return RECONNECT;
  }

  async function poll() {
    if (polling) return;
    const mine = {};
    polling = mine;
    try {
      while (polling === mine) {
        const { status, error, authorization_url: link } = await request("/auth/bling/status");
        if (polling !== mine) return;
        if (status !== "running") {
          const connected = status === "succeeded";
          if (connected && state.connection.status === "running") discardConnectionData();
          setConnection(connected ? "connected" : status, error?.message);
          if (connected) void loadCatalog();
          return;
        }
        if (state.connection.status !== "running" || state.connection.link !== (link ?? null)) setConnection("running", null, link);
        await wait(POLL_INTERVAL_MS);
      }
    } catch (error) {
      if (polling === mine) setConnection("offline", error.message);
    } finally {
      if (polling === mine) polling = null;
    }
  }

  async function connect() {
    if (state.connection.status === "running") return;
    discardConnectionData();
    const origin = connection;
    setConnection("running");
    try {
      await request("/auth/bling/connect", { method: "POST" });
    } catch (error) {
      if (origin !== connection) return;
      if (error.status !== 409) {
        setConnection(error.status ? "failed" : "offline", error.message);
        return;
      }
      // 409 aqui: já havia uma conexão em andamento; basta acompanhá-la.
    }
    if (origin === connection) await poll();
  }

  // Desistir vale para a empresa. A situação que resulta vem do servidor: a conexão pode ter terminado antes.
  async function cancelConnection() {
    if (state.connection.status !== "running") return;
    const origin = connection;
    try {
      await request("/auth/bling/cancel", { method: "POST" });
    } catch (error) {
      if (origin !== connection) return;
      if (error.status !== 409) {
        setConnection("running", error.message, state.connection.link);
        return;
      }
    }
    if (origin !== connection) return;
    polling = null;
    await poll();
  }

  async function loadCatalog() {
    if (state.catalog.status === "loading" || state.catalog.status === "ready") return;
    const origin = connection;
    void loadPeriods(origin);
    update("catalog", { status: "loading" });
    try {
      const { situacoes } = await request("/pedidos/vendas/situacoes");
      if (origin !== connection) return;
      update("catalog", { status: "ready", names: new Map(situacoes.map(({ id, nome }) => [id, nome])) });
    } catch (error) {
      if (origin !== connection) return;
      update("catalog", { status: "unavailable" });
      if (error.status === 409) await explain(error, origin);
    }
  }

  async function loadPeriods(origin) {
    const found = await request("/pedidos/vendas/periodos").catch(() => null); // sem eles, ficam as datas
    if (origin !== connection || !found) return;
    state.named = found.periodos.length > 0;
    onChange(state);
  }

  // As datas são pedidas a cada clique: uma página aberta desde ontem erraria o que é hoje.
  async function namedPeriod(name) {
    const origin = connection;
    try {
      const { periodos } = await request("/pedidos/vendas/periodos");
      return origin === connection ? (periodos.find(({ nome }) => nome === name) ?? null) : null;
    } catch (error) {
      if (origin === connection) update("listing", { error: error.message, again: null });
      return null;
    }
  }

  // Executa uma consulta por vez, no chat (`results`) ou na consulta direta (`listing`).
  // `keep` mantém o resultado atual na tela até a resposta chegar.
  async function run(place, loading, keep, action) {
    if (state.results.loading || state.listing.loading) return;
    const origin = connection;
    const cleared = keep ? {} : { answer: null, page: null, total: null, comparison: null };
    update(place, { ...cleared, loading, error: null, again: null });
    try {
      const changes = await action();
      if (origin !== connection) return;
      update(place, { ...changes, loading: null });
      if (changes.page) void loadCatalog();
      const { total, comparison } = changes;
      if ([total, comparison?.atual, comparison?.base].some((sum) => sum?.precisa_reconectar)) setConnection("reconnect");
    } catch (error) {
      const message = await explain(error, origin, place);
      const again = error.temporary || error.status === 429 ? () => run(place, loading, keep, action) : null;
      if (origin === connection) update(place, { loading: null, error: message, again });
    }
  }

  async function ask(question) {
    const mensagem = question.trim();
    if (!mensagem || state.results.loading || state.listing.loading) return;
    state.asked = mensagem;
    await run("results", "question", false, async () => {
      const answer = await request("/chat", { method: "POST", body: scoped({ mensagem }) });
      return { answer: answer.resposta, page: answer.consulta, total: answer.total };
    });
  }

  // Período e limite vêm da consulta exibida, então a pergunta não passa de novo pelo modelo.
  async function goToPage(place, number) {
    const { page } = state[place];
    if (!page || !number) return;
    await run(place, "page", true, async () => {
      const query = search({
        data_inicial: page.data_inicial,
        data_final: page.data_final,
        pagina: number,
        limite: page.limite,
        situacoes: page.situacoes, // os da página na tela: a regra que os definiu pode ter mudado
      });
      return { page: await request(`/pedidos/vendas?${query}`), answer: null };
    });
  }

  const nextPage = (place = "results") => goToPage(place, state[place].page?.proxima_pagina);
  const previousPage = (place = "results") => goToPage(place, (state[place].page?.pagina ?? 1) - 1);

  // A consulta direta: um período escolhido no formulário, com ou sem situação, sem passar pelo modelo.
  const listOrders = (period) => run("listing", "orders", false, async () => {
    const query = search(period);
    return { page: await request(`/pedidos/vendas?${query}`) };
  });

  async function calculateTotal(place = "results", chosen = null) {
    const period = chosen ?? state[place].page ?? state[place].total;
    if (!period) return;
    // Os pedidos na tela só continuam se forem do mesmo período do total.
    const { page } = state[place];
    const same = !chosen || (page?.data_inicial === chosen.data_inicial && page?.data_final === chosen.data_final);
    await run(place, "total", same, async () => {
      const query = new URLSearchParams(scoped({ data_inicial: period.data_inicial, data_final: period.data_final }));
      return { total: await request(`/pedidos/vendas/total?${query}`), answer: null };
    });
  }

  const comparePeriods = (period, base) => run("listing", "comparison", false, async () => {
    const query = search({ ...period, base_inicial: base.data_inicial, base_final: base.data_final });
    return { comparison: await request(`/pedidos/vendas/comparacao?${query}`) };
  });

  async function openDetail(id) {
    const origin = connection;
    const current = ++detailRequest;
    update("detail", { ...NO_DETAIL, open: true, loading: true, id });
    try {
      const order = await request(`/pedidos/vendas/${id}${state.scope.unit ? `?${new URLSearchParams(scoped({}))}` : ""}`);
      if (current === detailRequest) update("detail", { loading: false, order });
    } catch (error) {
      const message = await explain(error, origin);
      if (current === detailRequest) update("detail", { loading: false, error: message, temporary: Boolean(error.temporary) });
    }
  }

  function closeDetail() {
    detailRequest += 1;
    update("detail", NO_DETAIL);
  }

  return { state, start: poll, allow, chooseUnit, reset, connect, cancelConnection, ask, clearChat, listOrders, nextPage, previousPage, calculateTotal, comparePeriods, namedPeriod, openDetail, closeDetail };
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

export function formatInstant(value) {
  const instant = new Date(value ?? NaN);
  return Number.isNaN(instant.getTime()) ? "Não informado" : instant.toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" });
}

export function formatMoney(value) {
  const number = value === null || value === undefined || value === "" ? NaN : Number(value);
  if (!Number.isFinite(number)) return "Não informado";
  return number.toLocaleString("pt-BR", { style: "currency", currency: "BRL" });
}

export function formatPeriod({ data_inicial: start, data_final: end }) {
  return start === end ? formatDate(start) : `${formatDate(start)} a ${formatDate(end)}`;
}
