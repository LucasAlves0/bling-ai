// Se as vendas são avaliadas, e o que a avaliação fez. Só contagens e tempos, sem acesso à página.

const EMPTY = { open: false, mode: null, report: null, days: 7, loading: false, error: null };

export function createOfferChecks({ request, onChange = () => {} }) {
  const state = { ...EMPTY };
  let visit = 0; // cada limpeza muda o número: uma resposta de antes dela não chega à tela de outra pessoa
  let counted = false; // se esta pessoa pode ver os números

  function update(changes) {
    Object.assign(state, changes);
    onChange(state);
  }

  async function run(work) {
    if (state.loading) return;
    const mine = visit;
    update({ loading: true, error: null });
    try {
      const changes = await work();
      if (mine === visit) update({ ...changes, loading: false });
    } catch (error) {
      if (mine === visit) update({ loading: false, error: error.message });
    }
  }

  const read = async (days = state.days) => ({
    days,
    mode: await request("/sugestoes/modo"),
    report: counted ? await request(`/sugestoes/avaliacao?dias=${days}`) : null,
  });

  return {
    state,
    reset() {
      visit += 1;
      update({ ...EMPTY });
    },
    async start(mayCount) {
      if (state.open) return;
      state.open = true;
      counted = mayCount;
      await run(read);
    },
    refresh: (days) => run(() => read(days)),
    change: (modo) =>
      run(async () => {
        await request("/sugestoes/modo", { method: "POST", body: { modo } });
        return read();
      }),
  };
}
