// O painel de quem acompanha a loja. Cada parte é lida quando aparece. Sem acesso à página.

const EMPTY = { open: false, part: "visao", filters: { dias: "7", unidade: "", vendedor: "" }, data: null, loading: false, error: null, notice: null, can: [] };

const DISCONNECT = "/auth/bling/disconnect"; // o que as vendas mostram era desta conexão

export function createPanel({ request, askProof = () => false, onChange = () => {}, onDisconnect = () => {} }) {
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

  // As regras e as unidades só são pedidas para quem pode mudá-las.
  async function load() {
    if (state.part !== "alertas") return request(address());
    const [found, rules, units] = await Promise.all([request(address()), ...(state.can.includes("regras") ? [request("/painel/alertas/regras"), request("/equipe/unidades")] : [])]);
    return { ...found, regras: rules ?? null, unidades: (units ?? []).filter((one) => one.ativa) };
  }

  async function read() {
    const mine = ++turn;
    update({ loading: true, error: null, notice: null });
    try {
      const data = await load();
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
    allow: (can) => update({ can }),
    // Só os alertas, por uma rota que não conta como atividade: a tela aberta não prolonga a sessão de ninguém.
    async follow() {
      if (!state.open || state.part !== "alertas" || state.loading || !state.data) return;
      const mine = turn;
      try {
        const found = await request(address());
        const changed = Object.keys(found).some((key) => JSON.stringify(found[key]) !== JSON.stringify(state.data?.[key]));
        if (mine === turn && changed) update({ data: { ...state.data, ...found } });
      } catch (error) {
        if (mine === turn) update({ error: error.message });
      }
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
        // O servidor quer a senha de novo: depois dela, o mesmo pedido é repetido.
        if (mine === turn && askProof(error, () => this.send(path, body, { again }))) return null;
        refused = error.message;
      }
      if (mine !== turn) return null;
      if (answer && path === DISCONNECT) onDisconnect();
      if (again) await read();
      if (refused && !state.error) update({ notice: refused });
      return answer;
    },
  };
}
