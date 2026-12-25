// Estado da Central de Operações, sem acesso à página.

const EMPTY = {
  open: false, // a área foi aberta por esta pessoa
  view: null, // a última resposta do servidor
  shift: 0, // quanto o relógio do servidor está à frente do deste computador, em milissegundos
  loading: false,
  error: null,
  asked: {}, // o que foi respondido a cada pedido de nova consulta, pela venda
};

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

export function createOperations({ request, clock = () => Date.now(), onChange = () => {} }) {
  const state = { ...EMPTY };
  // Cada limpeza muda o número: uma resposta de antes dela não chega à tela de outra pessoa.
  let visit = 0;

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

  async function read() {
    const view = await request("/operacoes");
    return { view, shift: Date.parse(view.agora) - clock() };
  }

  return {
    state,
    now: () => clock() + state.shift,
    reset() {
      visit += 1;
      update({ ...EMPTY, asked: {} });
    },
    async start() {
      if (state.open) return;
      state.open = true;
      await run(read);
    },
    refresh: () => run(read),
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
