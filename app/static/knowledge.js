// Estado da base técnica, sem acesso à página: busca, consulta, contribuições e curadoria.

const EMPTY = {
  open: false,
  view: null, // o que está em vigor, os formulários e o que esta pessoa pode
  found: null, // a busca na tela: o texto, os registros e a página
  answer: null,
  mine: null, // as contribuições desta pessoa
  queue: null, // as da empresa que esperam decisão, só para quem decide
  candidates: null,
  writing: null, // o que está no formulário: { tipo, alvo, anterior }
  loading: false,
  error: null,
};
const PATH = "/base-tecnica";
const WAITING = "/contribuicoes?todas=true&situacao=waiting";

export function createKnowledge({ request, onChange = () => {} }) {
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

  const get = (path) => request(PATH + path);
  const post = (path, body) => request(PATH + path, { method: "POST", body });

  async function read() {
    const view = await get("");
    if (!view.ligada) return { view };
    const [mine, queue] = await Promise.all([get("/contribuicoes"), view.curadoria ? get(WAITING) : null]);
    return { view, mine, queue };
  }
  // Depois de qualquer mudança, a tela mostra o que ficou gravado. Se alguém mudou antes, também.
  const change = (work, after = {}) =>
    run(async () => {
      try {
        await work();
      } catch (error) {
        if (error.status !== 409) throw error;
        return { ...(await read()), error: error.message };
      }
      return { ...(await read()), ...after };
    });
  async function pageOf(texto, pagina, before = []) {
    const { registros, tem_mais, parecidos } = await get(`/busca?${new URLSearchParams({ texto, pagina })}`);
    return { texto, pagina, registros: [...before, ...registros], tem_mais, parecidos };
  }
  async function candidatesOf(texto, pagina, before = []) {
    const { candidatos, tem_mais } = await get(`/candidatos?${new URLSearchParams({ texto, pagina })}`);
    return { texto, pagina, candidatos: [...before, ...candidatos], tem_mais };
  }
  async function longer(name, path) {
    const { contribuicoes, tem_mais } = await get(`${path}${path.includes("?") ? "&" : "?"}antes=${state[name].contribuicoes.at(-1).id}`);
    return { [name]: { contribuicoes: [...state[name].contribuicoes, ...contribuicoes], tem_mais } };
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
      if (!state.view) state.open = false; // uma falha não impede tentar de novo ao voltar
    },
    refresh: () => run(read),
    search: (texto) => run(async () => ({ found: await pageOf(texto, 1) })),
    more: () => run(async () => ({ found: await pageOf(state.found.texto, state.found.pagina + 1, state.found.registros) })),
    consult: (question) => {
      state.answer = null; // a resposta anterior não responde à pergunta nova
      return run(async () => ({ answer: await post("/consulta", question) }));
    },
    write: (tipo, more = {}) => update({ writing: { tipo, alvo: null, anterior: null, ...more }, error: null }),
    cancel: () => update({ writing: null, error: null }),
    save(content) {
      const { tipo, anterior } = state.writing;
      const path = anterior ? `/contribuicoes/${anterior.id}/correcao` : "/contribuicoes";
      return change(() => post(path, { ...content, tipo, ...(anterior ? { vista: anterior.versao } : {}) }), { writing: null });
    },
    withdraw: ({ id, versao }) => change(() => post(`/contribuicoes/${id}/retirada`, { vista: versao })),
    decide: ({ id, versao }, decisao, motivo) => change(() => post(`/contribuicoes/${id}/decisao`, { vista: versao, decisao, motivo: motivo || null })),
    moreMine: () => run(() => longer("mine", "/contribuicoes")),
    moreQueue: () => run(() => longer("queue", WAITING)),
    async export(novamente) {
      let file = null;
      const done = await change(async () => {
        file = await post("/contribuicoes/exportacao", { novamente });
      });
      return done ? file : null;
    },
    explore: (texto) => run(async () => ({ candidates: await candidatesOf(texto, 1) })),
    moreCandidates: () => run(async () => ({ candidates: await candidatesOf(state.candidates.texto, state.candidates.pagina + 1, state.candidates.candidatos) })),
  };
}
