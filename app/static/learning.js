// Estado das recomendações aprendidas com as vendas passadas, sem acesso à página.

const EMPTY = {
  open: false,
  view: null, // as análises e o que está em vigor
  details: null, // a análise aberta, com os pares
  deciding: null, // o par no formulário
  rehearsal: null,
  loading: false,
  error: null,
};
const PATH = "/aprendizado";

// As decisões que uma publicação levaria: aceitas e com a compatibilidade confirmada.
export const ready = (details) =>
  (details?.pares ?? []).filter(({ decisao }) => decisao?.aceito && decisao.compatibilidade === "confirmed").map(({ decisao }) => decisao.id);

export function createLearning({ request, onChange = () => {}, onPublished = () => {} }) {
  const state = { ...EMPTY };
  let visit = 0; // cada limpeza muda o número: uma resposta de antes dela não chega à tela de outra pessoa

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
      return !changes.error;
    } catch (error) {
      if (mine === visit) update({ loading: false, error: error.message });
      return false;
    }
  }

  const post = (path, body) => request(PATH + path, { method: "POST", body });
  const pairs = (id) => request(`${PATH}/analises/${id}`);
  // Depois de qualquer mudança, a tela mostra o que ficou gravado.
  async function read() {
    const id = state.details?.analise.id;
    const [view, details] = [await request(PATH), id ? await pairs(id) : null];
    // O par no formulário também se renova: a decisão seguinte precisa partir da que vale agora.
    return { view, details, deciding: details?.pares.find((one) => one.id === state.deciding?.id) ?? null };
  }
  const change = (path, body) =>
    run(async () => {
      try {
        await post(path, body);
      } catch (error) {
        if (error.status !== 409) throw error;
        return { ...(await read()), error: error.message }; // alguém mudou antes: a tela mostra o que há agora
      }
      return read();
    });
  async function publishing(path, body) {
    const done = await change(path, { ...body, vista: state.view.em_vigor?.id ?? null });
    if (done) onPublished();
    return done;
  }

  return {
    state,
    reset() {
      visit += 1;
      update({ ...EMPTY });
    },
    async start() {
      if (state.open) return;
      state.open = true;
      await run(read);
    },
    refresh: () => run(read),
    ask: (unidade) => change("/analises", { unidade }),
    show: ({ id }) => run(async () => ({ details: await pairs(id), deciding: null })),
    decide: (pair) => update({ deciding: pair, error: null }),
    async save(content) {
      const { id, decisao } = state.deciding;
      const saved = await change(`/pares/${id}/decisao`, { ...content, vista: decisao?.numero ?? 0 });
      if (saved) update({ deciding: null });
      return saved;
    },
    publish: () => publishing("/publicacao", { analise: state.details.analise.id, decisoes: ready(state.details) }),
    restore: ({ id }) => publishing("/publicacao/restauracao", { publicacao: id }),
    revert: () => publishing("/publicacao/reversao", {}),
    rehearse: () => run(async () => ({ rehearsal: await request(`${PATH}/experimento`) })),
  };
}
