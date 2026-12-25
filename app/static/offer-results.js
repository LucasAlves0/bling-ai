// O que aconteceu com as sugestões, para quem acompanha a loja. Sem acesso à página.

const EMPTY = { open: false, days: 30, results: null, loading: false, error: null };

export function createOfferResults({ request, onChange = () => {} }) {
  const state = { ...EMPTY };
  let visit = 0; // cada limpeza muda o número: uma resposta de antes dela não chega à tela de outra pessoa

  function update(changes) {
    Object.assign(state, changes);
    onChange(state);
  }

  async function read(days = state.days) {
    const mine = visit;
    update({ loading: true, error: null });
    try {
      const results = await request(`/sugestoes/resultados?dias=${days}`);
      if (mine === visit) update({ results, days, loading: false });
    } catch (error) {
      if (mine === visit) update({ loading: false, error: error.message });
    }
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
      await read();
    },
    refresh: (days) => (state.loading ? undefined : read(days)),
  };
}
