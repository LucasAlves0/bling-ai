// Estado das regras de sugestão ("quem leva X pode precisar de Y"), sem acesso à página.

const EMPTY = {
  open: false,
  view: null, // a última resposta do servidor
  loading: false,
  error: null,
  editing: null, // a regra no formulário: null fechado, {} para uma nova
  history: {}, // as versões já pedidas, pela regra
  simulation: null,
};

export function createOfferRules({ request, onChange = () => {}, onSaved = () => {} }) {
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
      return true;
    } catch (error) {
      if (mine === visit) update({ loading: false, error: error.message });
      return false;
    }
  }

  const post = (path, body) => request(`/sugestoes/regras${path}`, { method: "POST", body });
  const read = async () => ({ view: await request("/sugestoes/regras") });
  // Depois de qualquer mudança, a tela mostra o que ficou gravado, e a simulação antiga já não vale.
  async function change(path, body) {
    const saved = await run(async () => {
      await post(path, body);
      return { ...(await read()), history: {}, simulation: null };
    });
    if (saved) onSaved();
    return saved;
  }

  return {
    state,
    reset() {
      visit += 1;
      update({ ...EMPTY, history: {} });
    },
    async start() {
      if (state.open) return;
      state.open = true;
      await run(read);
    },
    refresh: () => run(read),
    edit: (rule) => update({ editing: rule, error: null }),
    async save(content) {
      const { id = null, revisao = 0 } = state.editing ?? {};
      const saved = await change("", { ...content, regra: id, revisao });
      if (saved) update({ editing: null });
      return saved;
    },
    publish: ({ id, revisao, rascunho }) => change(`/${id}/publicacao`, { revisao, rascunho: rascunho.id }),
    pause: ({ id, revisao }, pausada) => change(`/${id}/pausa`, { revisao, pausada }),
    archive: ({ id, revisao }) => change(`/${id}/arquivamento`, { revisao }),
    simulate: (sale) => run(async () => ({ simulation: await post("/simulacao", sale) })),
    readHistory: ({ id }) =>
      run(async () => ({ history: { ...state.history, [id]: (await request(`/sugestoes/regras/${id}/versoes`)).versoes } })),
  };
}
