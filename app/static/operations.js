// Estado da Central de Operações, sem acesso à página.

const EMPTY = {
  open: false, // a área foi aberta por esta pessoa
  view: null, // a última resposta do servidor
  shift: 0, // quanto o relógio do servidor está à frente do deste computador, em milissegundos
  loading: false,
  error: null,
  asked: {}, // o que foi respondido a cada pedido de nova consulta, pela venda
  lost: null, // desde quando o Teseu não responde às atualizações, no relógio deste computador
};
const EVERY = 5000;
const LONGEST = 60000;

export const STOPPED = "parada";
export const NO_SELLER = "sem"; // o filtro de vendas sem uma pessoa identificada
const RUNNING = new Set(["aberta", "desconhecida"]);

// Parada é só o tempo sem mudança. A etapa continua a mesma: nada aqui diz que a venda terminou.
export function idleMinutes(sale, now) {
  return Math.max(0, Math.floor((now - Date.parse(sale.movimento_em)) / 60000));
}
export const isStopped = (sale, now, limit) => RUNNING.has(sale.etapa) && idleMinutes(sale, now) >= limit;

const plain = (text) => String(text ?? "").normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();
function mentions(sale, wanted) {
  const said = [sale.numero, sale.vendedor.nome, sale.unidade?.nome, sale.situacao, ...sale.itens.flatMap((item) => [item.codigo, item.descricao])];
  return said.some((text) => plain(text).includes(wanted));
}

// As contagens respeitam a unidade, o vendedor e o texto. A etapa escolhida só decide o que a lista mostra.
export function select(view, { unidade = "", vendedor = "", etapa = "", texto = "" }, now) {
  const limit = view.inativa_apos_minutos;
  const wanted = plain(texto.trim());
  const within = view.vendas.filter((sale) =>
    (!unidade || (unidade === NO_SELLER ? !sale.unidade : sale.unidade?.id === unidade))
    && (!vendedor || (vendedor === NO_SELLER ? !sale.vendedor.id : sale.vendedor.id === vendedor))
    && (!wanted || mentions(sale, wanted)));
  const counts = { todas: within.length, [STOPPED]: 0 };
  for (const sale of within) {
    counts[sale.etapa] = (counts[sale.etapa] ?? 0) + 1;
    if (isStopped(sale, now, limit)) counts[STOPPED] += 1;
  }
  const shown = within.filter((sale) => !etapa || (etapa === STOPPED ? isStopped(sale, now, limit) : sale.etapa === etapa));
  return { counts, shown };
}

// A resposta traz só o que mudou. `null`: falta uma venda que esta tela não conhece, e só a lista inteira a traz.
export function merge(view, answer) {
  if (answer.completa || !view) return answer.completa ? answer : null;
  const known = new Map(view.vendas.map((sale) => [sale.id, sale]));
  for (const sale of answer.vendas) known.set(sale.id, sale);
  if (answer.visiveis?.some((id) => !known.has(id))) return null;
  const kept = answer.visiveis ? answer.visiveis.map((id) => known.get(id)) : [...known.values()];
  const vendas = kept.sort((one, other) => Date.parse(other.movimento_em) - Date.parse(one.movimento_em) || (one.id < other.id ? 1 : -1));
  return { ...answer, vendas };
}

export function createOperations({
  request,
  clock = () => Date.now(),
  timers = { set: (work, delay) => setTimeout(work, delay), clear: (timer) => clearTimeout(timer) },
  chance = Math.random,
  onChange = () => {},
}) {
  const state = { ...EMPTY };
  // Cada limpeza muda o número: uma resposta de antes dela não chega à tela de outra pessoa.
  let visit = 0;
  let watching = false; // a área está aberta e a aba, à vista
  let timer = null;
  let failures = 0;
  let asking = null; // a visita que espera uma resposta: sair e voltar à aba não faz duas perguntas

  function update(changes) {
    Object.assign(state, changes);
    onChange(state);
  }

  async function run(work) {
    if (state.loading) return false;
    const mine = visit;
    update({ loading: true, error: null });
    try {
      const changes = await work();
      if (mine !== visit) return false;
      update({ ...changes, loading: false });
      return true;
    } catch (error) {
      if (mine === visit) update({ loading: false, error: error.message });
      return false;
    }
  }

  const received = (view) => ({ view, shift: Date.parse(view.agora) - clock(), lost: null });

  async function read() {
    const view = await request("/operacoes");
    failures = 0;
    return received(view);
  }

  // Uma por vez, e cada aba com a sua. A espera cresce enquanto o Teseu não responde, e varia para as abas não voltarem juntas.
  function plan() {
    timers.clear(timer);
    timer = null;
    if (!watching) return;
    const wait = Math.min(EVERY * 2 ** failures, LONGEST);
    timer = timers.set(ask, wait * (1 + chance() / 5));
  }

  async function ask() {
    if (!watching || asking === visit) return;
    const mine = visit;
    const before = state.view;
    asking = mine;
    try {
      let answer = await request(`/operacoes/atualizacoes${before ? `?${new URLSearchParams({ desde: before.cursor })}` : ""}`);
      let view = merge(before, answer);
      if (!view) {
        answer = await request("/operacoes/atualizacoes");
        view = answer;
      }
      if (mine !== visit) return;
      failures = 0;
      // Uma lista pedida por outro caminho chegou antes: ela é mais nova que esta resposta.
      update(state.view === before ? { ...received(view), error: null } : { lost: null });
    } catch {
      if (mine !== visit) return;
      failures += 1;
      update({ lost: state.lost ?? clock() });
    } finally {
      if (asking === mine) asking = null;
    }
    plan();
  }

  return {
    state,
    now: () => clock() + state.shift,
    reset() {
      visit += 1;
      failures = 0;
      timers.clear(timer);
      update({ ...EMPTY, asked: {} });
    },
    async start() {
      if (state.open) return;
      state.open = true;
      await run(read);
      plan();
    },
    // Fora da vista, nada é perguntado. Ao voltar, a primeira pergunta é na hora.
    watch(visible) {
      if (visible === watching) return;
      watching = visible;
      if (visible && state.open && !state.loading) void ask();
      else plan();
    },
    async refresh() {
      if (await run(read)) plan();
    },
    changeLimit: (minutos) =>
      run(async () => {
        await request("/operacoes/inatividade", { method: "POST", body: { minutos } });
        return read();
      }),
    async check(id) {
      const mine = visit;
      const answer = (text) => mine === visit && update({ asked: { ...state.asked, [id]: text } });
      answer("Pedindo…");
      try {
        const { pedida } = await request(`/operacoes/${id}/conferencia`, { method: "POST" });
        answer(pedida ? "Consulta pedida. Ela aparece aqui em alguns segundos." : "Já foi pedida há pouco. Espere alguns segundos.");
      } catch (error) {
        answer(error.message);
      }
    },
  };
}
