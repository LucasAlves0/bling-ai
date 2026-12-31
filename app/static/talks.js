// As conversas da pessoa e a resposta que está sendo escrita. Sem acesso à página: o talks-view.js desenha `state`.

import { STALE, unreachable } from "./http.js";

const LIST = { pinned: [], recent: [], next: null, loading: false, error: null, search: "", archived: false };
const CUT = "A transmissão caiu antes do fim. Veja abaixo o que ficou guardado.";
const LOST = "A transmissão caiu. Esta conversa não é guardada: pergunte de novo.";
const RELOAD = "Não foi possível conferir o que ficou guardado. Atualize a conversa.";
const WAIT_MS = 1500;
const WAITS = 45;
const MAX_BEFORE = 6; // o mesmo limite do servidor
const MAX_CHARS = 6000;

// As últimas trocas de uma conversa temporária, que só esta página tem. O resultado de uma consulta não vai.
function past(turns) {
  const chosen = [];
  let room = MAX_CHARS;
  for (const { pergunta, resposta } of turns.slice(-MAX_BEFORE).reverse()) {
    if (resposta?.estado !== "concluida") continue;
    const said = resposta.tipo === "consulta" ? "" : resposta.texto.slice(0, 4000);
    room -= pergunta.length + said.length;
    if (room < 0) break;
    chosen.unshift({ pergunta, tipo: resposta.tipo, resposta: said, ...(resposta.consulta ? { consulta: resposta.consulta } : {}) });
  }
  return chosen;
}

// A tentativa mais nova que esta página conhece: é ela que diz ao servidor se o pedido já foi atendido.
const newest = ({ resposta, pendente, versoes = [] }) => Math.max(resposta?.tentativa ?? 0, pendente?.tentativa ?? 0, ...versoes);
const unfinished = (turn) => (turn?.pendente ?? turn?.resposta)?.estado === "escrevendo";

export function createTalks({
  request,
  stream,
  newId = () => globalThis.crypto.randomUUID(),
  wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms)),
  onChange = () => {},
}) {
  const state = {
    open: false,
    list: LIST,
    talk: null, // { id, title, pinned, archived, turns, before }: a conversa na tela; null é uma nova
    opening: false,
    writing: null, // { turn, text, tables, stopping }: a resposta a caminho
    draftError: null, // a pergunta não foi aceita: o texto volta para a caixa
    note: null,
    models: null, // { ligado, modelos } | null: ainda não se sabe
    model: null, // o escolhido; null é o modo automático
  };
  // Cada limpeza ou troca de conversa muda os números: o que foi pedido antes não chega à tela de depois.
  let visit = 0;
  let current = 0;
  let listing = 0;
  let controller = null;
  const tables = new Map(); // o que cada resposta mostrou nesta tela: trocar de versão não o perde

  function update(changes) {
    Object.assign(state, changes);
    onChange(state);
  }
  const updateList = (changes) => update({ list: { ...state.list, ...changes } });

  async function loadList(more = false) {
    const mine = visit;
    const asked = ++listing;
    const { search, archived, next } = state.list;
    updateList({ loading: true, error: null });
    const query = new URLSearchParams({ busca: search, arquivadas: archived, ...(more && next ? { cursor: next } : {}) });
    try {
      const found = await request(`/conversas?${query}`);
      if (mine !== visit || asked !== listing) return;
      const recent = more ? [...state.list.recent, ...found.recentes] : found.recentes;
      updateList({ loading: false, recent, pinned: more ? state.list.pinned : found.fixadas, next: found.proximo });
    } catch (error) {
      if (mine === visit && asked === listing) updateList({ loading: false, error: error.message });
    }
  }

  // O que falhar aqui não impede perguntar: quem decide é o servidor, e ele explica a recusa.
  async function loadModels() {
    const mine = visit;
    const models = await request("/assistente/modelos").catch(() => null);
    if (mine !== visit || !models) return;
    const model = models.modelos.some((one) => one.id === state.model) ? state.model : null;
    update({ models, model });
  }

  const choice = () => (state.model ? { modelo: state.model } : {});

  const known = (view) => ({ id: view.id, title: view.titulo, pinned: view.fixada, archived: view.arquivada });

  // Sair de uma conversa no meio de uma resposta para a resposta: ninguém a leria.
  function leave() {
    current += 1;
    controller?.abort();
    controller = null;
    tables.clear();
  }

  function start({ temporary = false } = {}) {
    leave();
    const talk = temporary ? { id: null, title: "Conversa temporária", temporary, turns: [], before: null } : null;
    update({ talk, opening: false, writing: null, draftError: null, note: null });
  }

  async function show(id) {
    leave();
    const mine = current;
    update({ talk: null, opening: true, writing: null, draftError: null, note: null });
    try {
      const view = await request(`/conversas/${id}`);
      if (mine !== current) return;
      update({ opening: false, talk: { ...known(view), turns: view.perguntas, before: view.anteriores } });
      if (unfinished(view.perguntas.at(-1))) await reconcile(mine);
    } catch (error) {
      if (mine === current) update({ opening: false, note: error.message });
    }
  }

  async function earlier() {
    const mine = current;
    const { talk } = state;
    if (!talk?.before) return;
    try {
      const view = await request(`/conversas/${talk.id}?antes=${talk.before}`);
      if (mine !== current || state.talk?.id !== talk.id) return;
      update({ talk: { ...state.talk, turns: [...view.perguntas, ...state.talk.turns], before: view.anteriores } });
    } catch (error) {
      if (mine === current) update({ note: error.message });
    }
  }

  // O servidor diz como a conversa ficou. Nada é perguntado de novo aqui.
  async function reconcile(mine, note = null) {
    const { id } = state.talk;
    for (let turn = 0; turn < WAITS; turn += 1) {
      try {
        const view = await request(`/conversas/${id}`);
        if (mine !== current) return;
        const waiting = unfinished(view.perguntas.at(-1));
        const old = state.talk.turns.filter((one) => one.numero < (view.perguntas[0]?.numero ?? Infinity));
        const talk = { ...known(view), turns: [...old, ...view.perguntas], before: old.length ? state.talk.before : view.anteriores };
        update({ talk, writing: null, note });
        if (!waiting) return;
      } catch {
        if (mine === current) update({ writing: null, note: RELOAD });
        return;
      }
      await wait(WAIT_MS);
      if (mine !== current) return;
    }
  }

  const replaceLast = (turn) => {
    const { talk } = state;
    return { ...talk, turns: [...talk.turns.filter((one) => one.id !== turn.id && (!turn.chave || one.chave !== turn.chave)), turn] };
  };

  // Como a pergunta fica. Uma versão que não terminou não tira a que já estava pronta.
  function settled(asked, id, answer) {
    const before = asked.anterior;
    const { anterior, ...turn } = asked;
    if (before && answer.estado !== "concluida") return { ...turn, id: before.id, resposta: before.resposta, pendente: answer };
    if (!state.talk.temporary) return { ...turn, id, resposta: answer, pendente: null, versoes: answer.estado === "concluida" ? [...(turn.versoes ?? []), answer.tentativa] : [] };
    // Só esta página tem as versões de uma conversa temporária: o número é a ordem delas.
    const guardadas = answer.estado === "concluida" ? [...(turn.guardadas ?? []), answer] : [];
    const numbered = guardadas.map((one, index) => ({ ...one, tentativa: index + 1 }));
    return { ...turn, id, resposta: numbered.at(-1) ?? answer, pendente: null, guardadas: numbered, versoes: numbered.map((one) => one.tentativa) };
  }

  // Lê uma resposta até o fim. Só o evento `fim` diz como ela terminou.
  async function follow(mine, path, body, asked) {
    controller = new AbortController();
    const { signal } = controller;
    let ended = false;
    let began = false;
    let moved = null; // a sessão mudou no meio: não foi a conexão que caiu
    update({ writing: { turn: asked, text: "", tables: [], stopping: false, answer: null }, draftError: null, note: null });
    try {
      for await (const { kind, data } of stream(path, { body, signal })) {
        if (mine !== current) return false;
        const { writing } = state;
        if (kind === "inicio") {
          began = true;
          const turn = { ...asked, id: data.pergunta };
          update({ writing: { ...writing, turn, answer: data.resposta } });
        } else if (kind === "texto") {
          update({ writing: { ...writing, text: writing.text + data.texto } });
        } else if (kind === "andamento") {
          update({ writing: { ...writing, doing: data.etapa } });
        } else if (kind === "dados") {
          update({ writing: { ...writing, tables: [...writing.tables, data] } });
        } else if (kind === "fim") {
          ended = true;
          began = true;
          if (data.situacao.estado === "escrevendo") {
            await reconcile(mine);
            return true;
          }
          // As tabelas ficam só nesta tela. Ao reabrir, a conversa mostra o que foi consultado, sem os registros.
          const answer = { ...data.situacao, tabelas: data.situacao.estado === "concluida" ? writing.tables : [], mensagem: data.mensagem };
          if (answer.tabelas.length) tables.set(answer.id, answer.tabelas);
          update({ talk: replaceLast(settled(writing.turn, data.pergunta, answer)), writing: null });
        }
      }
    } catch (error) {
      if (mine !== current) return false;
      if (error.reason === STALE) moved = error.message;
      if (!began && error.status) {
        // Recusada antes de guardar a pergunta.
        update({ writing: null, draftError: error.message });
        void loadModels(); // a lista pode ter mudado: um modelo retirado, ou o assistente desligado
        return false;
      }
    }
    if (mine !== current) return false;
    if (ended) return true;
    if (state.talk.temporary) {
      update({ writing: null, draftError: LOST });
      return false; // o texto volta para a caixa: não há onde relê-lo
    }
    await reconcile(mine, moved ?? (began ? CUT : unreachable()));
    return true;
  }

  // Uma conversa guardada para receber a pergunta ou um arquivo. Vazia, ela não aparece na lista.
  async function ensure() {
    const mine = current;
    if (state.talk) return state.talk.id;
    try {
      const { id } = await request("/conversas", { method: "POST", body: { chave: newId() } });
      if (mine !== current) return null;
      // Dois arquivos soltos juntos podem chegar aqui ao mesmo tempo: fica a primeira.
      if (!state.talk) update({ talk: { id, title: null, pinned: false, archived: false, turns: [], before: null } });
      return state.talk.id;
    } catch (error) {
      if (mine === current) update({ writing: null, draftError: error.message });
      return null;
    }
  }

  // Devolve se a pergunta foi aceita: só então a caixa de texto pode ser limpa.
  async function ask(text, attachments = [], key = newId()) {
    const message = text.trim();
    if (!message || state.writing || state.opening) return false;
    const mine = current;
    let { talk } = state;
    if (!talk) {
      update({ writing: { turn: { id: null, pergunta: message }, text: "", tables: [], stopping: false, answer: null }, draftError: null });
      if (!(await ensure()) || mine !== current) return false;
      ({ talk } = state);
    }
    const turn = { id: null, chave: key, numero: (talk.turns.at(-1)?.numero ?? 0) + 1, pergunta: message, resposta: null };
    if (talk.temporary) return follow(mine, "/conversa-temporaria", { chave: key, mensagem: message, anteriores: past(talk.turns), ...choice() }, turn);
    const accepted = await follow(mine, `/conversas/${talk.id}/perguntas`, { chave: key, mensagem: message, ...choice(), ...(attachments.length ? { anexos: attachments } : {}) }, turn);
    if (accepted) {
      await loadList();
      // O título vem da primeira pergunta, e quem o escreve é o servidor.
      const title = [...state.list.pinned, ...state.list.recent].find((one) => one.id === talk.id)?.titulo;
      if (mine === current && title && !state.talk.title) update({ talk: { ...state.talk, title } });
    }
    return accepted;
  }

  async function again() {
    const last = state.talk?.turns.at(-1);
    if (!last?.resposta || state.writing) return;
    if (state.talk.temporary) {
      update({ talk: { ...state.talk, turns: state.talk.turns.slice(0, -1) } });
      await ask(last.pergunta, [], last.chave); // a mesma chave: as tentativas somam no mesmo limite
      return;
    }
    const path = `/conversas/${state.talk.id}/perguntas/${last.id}/tentativa`;
    await follow(current, path, { tentativa: last.resposta.tentativa, ...choice() }, { ...last, resposta: null });
  }

  // Outra versão de uma resposta pronta, só com um gesto da pessoa. A anterior fica guardada.
  async function another() {
    const last = state.talk?.turns.at(-1);
    if (last?.resposta?.estado !== "concluida" || state.writing) return;
    const asked = { ...last, anterior: last, resposta: null, pendente: null };
    if (state.talk.temporary) {
      await follow(current, "/conversa-temporaria", { chave: last.chave, mensagem: last.pergunta, anteriores: past(state.talk.turns.slice(0, -1)), ...choice() }, asked);
      return;
    }
    const path = `/conversas/${state.talk.id}/perguntas/${last.id}/tentativa`;
    await follow(current, path, { tentativa: newest(last), outra_versao: true, ...choice() }, asked);
  }

  // A versão escolhida passa a valer também para a próxima pergunta.
  async function version(turn, number) {
    const mine = current;
    const place = (found) => update({ talk: { ...state.talk, turns: state.talk.turns.map((one) => (one.id === turn.id ? { ...one, ...found } : one)) }, note: null });
    if (state.writing || !turn.versoes?.includes(number)) return;
    if (state.talk.temporary) {
      place({ resposta: turn.guardadas[number - 1] });
      return;
    }
    try {
      const found = await request(`/conversas/${state.talk.id}/perguntas/${turn.id}/versao`, { method: "POST", body: { tentativa: number } });
      if (mine === current) place({ ...found, resposta: { ...found.resposta, tabelas: tables.get(found.resposta.id) ?? [] } });
    } catch (error) {
      if (mine === current) update({ note: error.message });
    }
  }

  // O servidor encerra a transmissão com o que valeu: se a resposta terminou antes, é ela que fica.
  async function stop() {
    const { writing } = state;
    const mine = current;
    if (!writing?.answer || writing.stopping) return;
    update({ writing: { ...writing, stopping: true } });
    try {
      const place = state.talk.temporary ? "/conversa-temporaria" : "/conversas/respostas";
      await request(`${place}/${writing.answer}/parada`, { method: "POST" });
    } catch (error) {
      if (mine === current && state.writing) update({ writing: { ...state.writing, stopping: false }, note: error.message });
    }
  }

  async function rate(turn, value) {
    const { talk } = state;
    const answer = turn.resposta;
    const next = answer.avaliacao === value ? null : value;
    const mine = current;
    try {
      await request(`/conversas/respostas/${answer.id}/avaliacao`, { method: "POST", body: { valor: next } });
      if (mine !== current) return;
      const turns = state.talk.turns.map((one) => (one.id === turn.id ? { ...one, resposta: { ...one.resposta, avaliacao: next } } : one));
      update({ talk: { ...state.talk, turns } });
    } catch (error) {
      if (mine === current && talk) update({ note: error.message });
    }
  }

  async function change(changes) {
    const { talk } = state;
    const mine = current;
    if (!talk) return false;
    try {
      const view = await request(`/conversas/${talk.id}`, { method: "POST", body: changes });
      if (mine === current) update({ talk: { ...state.talk, ...known(view) }, note: null });
      void loadList();
      return true;
    } catch (error) {
      if (mine === current) update({ note: error.message });
      return false;
    }
  }

  async function erase() {
    const { talk } = state;
    const mine = current;
    if (!talk) return;
    try {
      await request(`/conversas/${talk.id}/exclusao`, { method: "POST" });
      if (mine === current) start();
      void loadList();
    } catch (error) {
      if (mine === current) update({ note: error.message });
    }
  }

  return {
    state,
    reset() {
      visit += 1;
      state.open = false;
      state.list = LIST;
      state.models = state.model = null;
      start();
    },
    async open() {
      if (state.open) return;
      state.open = true;
      await Promise.all([loadList(), loadModels()]);
    },
    search({ search = state.list.search, archived = state.list.archived }) {
      state.list = { ...LIST, search, archived };
      return loadList();
    },
    choose: (model) => update({ model: model || null }),
    more: () => (state.list.loading ? undefined : loadList(true)),
    start,
    show,
    earlier,
    ensure,
    ask,
    again,
    another,
    version,
    stop,
    rate,
    change,
    erase,
  };
}
