// O painel de quem acompanha a loja. Cada parte é lida quando aparece. Sem acesso à página.

const EMPTY = { open: false, part: "visao", filters: { dias: "7", unidade: "", vendedor: "" }, data: null, loading: false, error: null, notice: null };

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
    update({ loading: true, error: null, notice: null });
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
    // Muda algo no servidor e lê de novo. Uma recusa aparece, e a tela volta ao que está gravado.
    async send(path, body = {}, { again = true } = {}) {
      const mine = turn;
      let answer = null;
      let refused = null;
      try {
        answer = await request(path, { method: "POST", body });
      } catch (error) {
        refused = error.message;
      }
      if (mine !== turn) return null;
      if (again) await read();
      if (refused && !state.error) update({ notice: refused });
      return answer;
    },
  };
}
