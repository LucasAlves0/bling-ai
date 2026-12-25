// Estado da consulta de produtos e estoque, sem acesso à página.

const EMPTY = {
  open: false, // a área foi aberta por esta pessoa
  status: null, // o que o servidor diz que pode ser consultado
  asked: null, // a consulta que está na tela; a próxima página repete a mesma
  page: null,
  loading: false,
  error: null,
};

export function createProducts({ request, onChange = () => {} }) {
  const state = { ...EMPTY };
  // Cada limpeza muda o número: uma resposta de antes dela não chega à tela de outra pessoa.
  let visit = 0;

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

  function load(asked, pagina) {
    return run(async () => ({
      asked, page: await request(`/produtos?${new URLSearchParams({ ...asked, pagina })}`),
    }));
  }

  return {
    state,
    reset() {
      visit += 1;
      update(EMPTY);
    },
    async start() {
      if (state.open) return;
      state.open = true;
      await run(async () => ({ status: await request("/produtos/situacao") }));
      if (!state.status) state.open = false; // uma falha não impede tentar de novo ao voltar
    },
    search: ({ busca, por, unidade }) => {
      state.page = null; // o resultado anterior não responde à pergunta nova
      return load({ busca, por, ...(unidade ? { unidade } : {}) }, 1);
    },
    next: () => load(state.asked, state.page.proxima_pagina),
    previous: () => load(state.asked, state.page.pagina - 1),
  };
}
