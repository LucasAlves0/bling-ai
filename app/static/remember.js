// O que a pessoa mandou o Teseu lembrar. Sem acesso à página: o remember-view.js desenha `state`.

const EMPTY = { open: false, loading: false, active: false, items: [], limit: 0, saving: false, error: null, notice: null, source: null };

export function createRemember({ request, onChange = () => {} }) {
  const state = { ...EMPTY };
  let visit = 0; // o que foi pedido antes de trocar de pessoa ou de empresa não chega à tela de depois

  function update(changes) {
    Object.assign(state, changes);
    onChange(state);
  }

  async function load() {
    const mine = visit;
    update({ loading: true, error: null });
    try {
      const found = await request("/memoria");
      if (mine === visit) update({ loading: false, active: found.ativa, items: found.itens, limit: found.maximo });
    } catch (error) {
      if (mine === visit) update({ loading: false, error: error.message });
    }
  }

  // Devolve se deu certo. Uma mudança por vez; a tela mostra só o que o servidor confirmou.
  async function send(path, body, notice, apply) {
    if (state.saving) return false;
    const mine = visit;
    update({ saving: true, error: null, notice: null });
    try {
      const answer = await request(path, { method: "POST", ...(body ? { body } : {}) });
      if (mine !== visit) return false;
      update({ saving: false, notice, ...apply(answer) });
      return true;
    } catch (error) {
      if (mine === visit) update({ saving: false, error: error.message });
      return false;
    }
  }

  return {
    state,
    reset() {
      visit += 1;
      update({ ...EMPTY });
    },
    // `source` é a conversa de onde a pessoa veio, para a origem ficar registrada.
    open(source = null) {
      update({ open: true, notice: null, source });
      return load();
    },
    close: () => state.open && update({ open: false, source: null, notice: null, error: null }),
    turn: (active) => send("/memoria/situacao", { ativa: active }, active ? "Memória ligada." : "Memória desligada. O que já existia continua aqui até você apagar.", () => ({ active })),
    add: (texto) =>
      send("/memoria/itens", { texto, ...(state.source ? { conversa: state.source } : {}) }, "Guardado.", (item) => ({
        items: [...state.items.filter((one) => one.id !== item.id), item],
        source: null,
      })),
    change: (id, texto) => send(`/memoria/itens/${id}`, { texto }, "Alterado.", (item) => ({ items: state.items.map((one) => (one.id === id ? item : one)) })),
    erase: (id) => send(`/memoria/itens/${id}/exclusao`, null, "Apagado.", () => ({ items: state.items.filter((one) => one.id !== id) })),
    eraseAll: () => send("/memoria/exclusao", null, "Toda a memória foi apagada.", () => ({ items: [] })),
  };
}
