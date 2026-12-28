// A caixa de sugestões de quem está no balcão, sem acesso à página. Pergunta sozinha enquanto a aba está à vista.

const EMPTY = {
  view: null, // a última resposta do servidor
  shift: 0, // quanto o relógio do servidor está à frente do deste computador, em milissegundos
  notices: null, // se este navegador avisa, ou por que não: ver browser-notices.js
  busy: false,
  error: null,
  lost: false,
};
const EVERY = 10000;
const RARELY = 60000; // desligada: só para notar quando alguém ligar

export function createOffers({
  request,
  notices,
  clock = () => Date.now(),
  timers = { set: (work, delay) => setTimeout(work, delay), clear: (timer) => clearTimeout(timer) },
  chance = Math.random,
  onChange = () => {},
}) {
  const state = { ...EMPTY };
  let visit = 0; // cada limpeza muda o número, e cada geração da sessão é uma limpeza: o que é de antes não age mais
  let here = false; // há uma pessoa que pode receber
  let visible = false; // a aba está à vista
  let shown = false; // e a área das sugestões, aberta
  let timer = null;
  let failures = 0;
  let asking = null;
  let marked = new Set();

  function update(changes) {
    Object.assign(state, changes);
    onChange(state);
  }

  // Vencida, ela sai da tela na hora, sem esperar a próxima resposta.
  const now = () => clock() + state.shift;
  const valid = () => (state.view?.sugestoes ?? []).filter(({ vence_em: until }) => Date.parse(until) > now());

  function plan() {
    timers.clear(timer);
    timer = null;
    if (!here || !visible) return;
    const running = !state.view || (state.view.modo === "live" && state.view.avisos_liberados);
    const wait = Math.min((running ? EVERY : RARELY) * 2 ** failures, RARELY);
    timer = timers.set(ask, wait * (1 + chance() / 5));
  }

  // Chegar à página não é ser vista: só conta com a aba à vista e a área aberta.
  async function mark() {
    const ids = valid().filter(({ id, vista_em: seen }) => !seen && !marked.has(id)).map(({ id }) => id);
    if (!visible || !shown || !ids.length) return;
    const mine = marked; // as desta geração: uma falha atrasada não desfaz as da próxima
    for (const id of ids) mine.add(id);
    onChange(state); // o número de novas some já
    try {
      await request("/sugestoes/vistas", { method: "POST", body: { ids } });
    } catch {
      for (const id of ids) mine.delete(id); // na próxima resposta, tenta de novo
      onChange(state);
    }
  }

  async function ask() {
    if (!here || asking === visit) return;
    const mine = visit;
    asking = mine;
    try {
      const view = await request("/sugestoes");
      const found = await notices.state(view).catch(() => "off");
      if (mine !== visit) return;
      failures = 0;
      update({ view, notices: found, shift: Date.parse(view.agora) - clock(), lost: false });
    } catch {
      if (mine !== visit) return;
      failures += 1;
      update({ lost: true });
    } finally {
      if (asking === mine) asking = null;
    }
    void mark();
    plan();
  }

  async function act(work) {
    if (state.busy) return;
    const mine = visit;
    update({ busy: true, error: null });
    try {
      await work();
    } catch (error) {
      if (mine === visit) update({ error: error.message });
    }
    if (mine !== visit) return;
    update({ busy: false });
    await ask();
  }

  const post = (path, body) => request(`/sugestoes/${path}`, { method: "POST", body });
  return {
    state,
    now,
    valid,
    // As que a pessoa ainda não abriu.
    fresh: () => valid().filter(({ id, vista_em: seen }) => !seen && !marked.has(id)),
    reset() {
      visit += 1;
      failures = 0;
      here = false;
      marked = new Set();
      timers.clear(timer);
      update({ ...EMPTY });
    },
    follow({ present, tab, area }) {
      const back = present && tab && !(here && visible);
      const opened = area && !shown;
      [here, visible, shown] = [present, tab, area];
      if (back) void ask();
      else if (opened) void mark();
      if (!present || !tab) plan();
    },
    tick: () => state.view && onChange(state), // o tempo passou: uma pode ter vencido
    refresh: ask,
    answer: (id, resposta) => act(() => post(`${id}/resposta`, { resposta })),
    pause: (pausada) => act(() => post("pausa", { pausada })),
    allowNotices: () =>
      act(async () => {
        const mine = visit;
        // O navegador espera a pessoa decidir. Se a sessão mudou nesse meio, a permissão era para a outra. Quem sabe
        // disso é o servidor: a troca pode ter sido em outra aba.
        const confirm = async () => {
          if (mine !== visit) return null;
          const { navegador } = await request("/sugestoes");
          return mine === visit ? navegador.chave : null;
        };
        await notices.subscribe(confirm, async (made) => mine === visit && post("navegador", made));
      }),
    // Primeiro o servidor: se o navegador falhar depois, nada mais é enviado para ele.
    stopNotices: () =>
      act(async () => {
        const mine = visit;
        await notices.unsubscribe(async () => mine === visit && post("navegador/desligamento")); // pode ter esperado outra aba
      }),
  };
}
