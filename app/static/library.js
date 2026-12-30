// Estado da biblioteca da loja, sem acesso à página: a lista, a busca, um documento aberto e o envio.

const EMPTY = {
  open: false,
  shelf: null, // os documentos, o que este servidor aceita e o que esta pessoa pode
  withdrawn: false,
  found: null,
  opened: null,
  writing: null, // o que está no formulário: { replaces }, com o documento que será trocado ou null
  progress: null,
  loading: false,
  error: null,
};
const PATH = "/base-tecnica/biblioteca";
export const MAX_BYTES = 10 * 1024 * 1024;

export function createLibrary({ request, upload, onChange = () => {} }) {
  const state = { ...EMPTY };
  let visit = 0; // cada limpeza muda o número: uma resposta de antes dela não chega à tela de outra pessoa
  let sending = null;

  function update(changes) {
    Object.assign(state, changes);
    onChange(state);
  }

  async function run(work) {
    if (state.loading) return false;
    const mine = visit;
    update({ loading: true, error: null });
    try {
      const changes = await work(() => mine === visit);
      if (mine !== visit) return false;
      update({ ...changes, loading: false });
      return !changes.error;
    } catch (error) {
      if (mine === visit) update({ loading: false, progress: null, error: error.message });
      return false;
    }
  }

  async function listed(pagina = 1, before = [], retirados = state.withdrawn) {
    const shelf = await request(`${PATH}?${new URLSearchParams({ retirados, pagina })}`);
    return { withdrawn: retirados, shelf: { ...shelf, pagina, documentos: [...before, ...shelf.documentos] } };
  }
  async function openedOf(id, pagina = 1, before = []) {
    const { trechos, ...found } = await request(`${PATH}/${id}?pagina=${pagina}`);
    return { opened: { ...found, pagina, trechos: [...before, ...trechos] } };
  }
  // Depois de uma recusa, a tela mostra o que está gravado agora: outra pessoa pode ter mudado antes.
  const change = (work) =>
    run(async (here) => {
      try {
        await work(here);
      } catch (error) {
        if (!here()) return {};
        const now = await listed();
        const { writing } = state;
        const replaces = writing?.replaces && now.shelf.documentos.find(({ id }) => id === writing.replaces.id);
        if (replaces) writing.replaces = replaces; // no mesmo objeto: o formulário fica como a pessoa o deixou
        return { ...now, opened: null, progress: null, error: error.message };
      }
      return { ...(await listed()), opened: null, found: null, writing: null, progress: null };
    });

  return {
    state,
    reset() {
      visit += 1;
      sending?.abort();
      sending = null;
      update({ ...EMPTY });
    },
    async start() {
      if (state.open) return;
      state.open = true;
      await run(() => listed());
      if (!state.shelf) state.open = false; // uma falha não impede tentar de novo ao voltar
    },
    refresh: () => run(async () => ({ ...(await listed()), opened: null })),
    more: () => run(() => listed(state.shelf.pagina + 1, state.shelf.documentos)),
    showWithdrawn: (retirados) => run(async () => ({ ...(await listed(1, [], retirados)), opened: null })),
    search: (texto, tipo) =>
      run(async () => {
        const { trechos } = await request(`${PATH}/busca?${new URLSearchParams({ texto, ...(tipo ? { tipo } : {}) })}`);
        return { found: { texto, trechos } };
      }),
    look: (id) => run(() => openedOf(id)),
    lookMore: () => run(() => openedOf(state.opened.documento.id, state.opened.pagina + 1, state.opened.trechos)),
    close: () => update({ opened: null }),
    write: (replaces = null) => update({ writing: { replaces }, error: null }),
    cancel() {
      sending?.abort();
      update({ writing: null, error: null });
    },
    send(file, about) {
      if (!file.size || file.size > MAX_BYTES) {
        update({ error: `${file.name}: o arquivo está vazio ou passa de 10 MB.` });
        return Promise.resolve(false);
      }
      const { replaces } = state.writing;
      return change((here) => {
        sending = new AbortController();
        const described = { ...about, arquivo: file.name.slice(-200), ...(replaces ? { vista: replaces.versao } : {}) };
        return upload({
          path: replaces ? `${PATH}/${replaces.id}/versao` : PATH,
          file,
          headers: { "X-Documento": encodeURIComponent(JSON.stringify(described)) },
          signal: sending.signal,
          onProgress: (progress) => { if (here()) update({ progress }); },
        });
      });
    },
    withdraw: ({ id, versao }) => change(() => request(`${PATH}/${id}/retirada`, { method: "POST", body: { vista: versao } })),
  };
}
