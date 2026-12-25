// O painel de quem acompanha a loja. Cada parte é lida quando aparece. Sem acesso à página.

const EMPTY = { open: false, part: "visao", filters: { dias: "7", unidade: "", vendedor: "" }, data: null, loading: false, error: null };

export function createPanel({ request, onChange = () => {} }) {
  const state = structuredClone(EMPTY);
  let turn = 0; // só a leitura mais nova chega à tela: a de um filtro ou de uma pessoa anterior se perde

  function update(changes) {
    Object.assign(state, changes);
    onChange(state);
  }

  function address() {
    if (state.part !== "visao") return `/painel/${state.part}`;
    return `/painel/visao?${new URLSearchParams(Object.entries(state.filters).filter(([, value]) => value))}`;
  }

  async function read() {
    const mine = ++turn;
    update({ loading: true, error: null });
    try {
      const data = await request(address());
      if (mine === turn) update({ data, loading: false });
    } catch (error) {
      if (mine === turn) update({ loading: false, error: error.message });
    }
  }

  return {
    state,
    reset() {
      turn += 1;
      update(structuredClone(EMPTY));
    },
    async start(part = state.part) {
      if (state.open && part === state.part) return;
      update({ open: true, part, data: null });
      await read();
    },
    async filter(changes) {
      update({ filters: { ...state.filters, ...changes } });
      await read();
    },
    refresh: read,
  };
}
