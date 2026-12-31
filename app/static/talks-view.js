// Desenha as conversas. O texto do modelo e o das perguntas entram sempre como texto, nunca como HTML.

import { attached, confirmed } from "./files-view.js";
import { $, busy, el, icon, moment, release } from "./ui.js";

const KINDS = {
  geral: "Resposta geral do assistente, sem consultar os dados da loja. Confira medidas e compatibilidade antes de vender.",
  esclarecimento: null,
  consulta: null,
  recusa: null,
};
const STATES = {
  escrevendo: "A resposta ainda está sendo escrita.",
  parada: "Você parou esta resposta.",
  interrompida: "A resposta foi interrompida antes de terminar.",
  falhou: "A resposta não pôde ser concluída.",
};
const DOING = { pesquisando: "Pesquisando na internet…" };
const ASK_WEB = "Pesquise na internet: ";
const OFF = "O assistente está desligado nesta empresa. Você ainda pode ler suas conversas.";
const NO_FILES = { state: { kept: [] }, ready: () => [], blocked: () => false, load: async () => {}, clear: () => {} };
const BUSY = "Espere a análise dos arquivos, ou tire os que foram recusados.";
const WITHHELD = "Você não tem mais acesso aos dados desta resposta.";

const ABSENT = { sem_provedor: "falta configurar no servidor", aposentado: "saiu de uso", sem_preco: "sem preço conferido" };
const PASSED = {
  capacidade: "não lê o que foi enviado", contexto: "a conversa não cabe", orcamento: "passaria do limite por pergunta",
  instavel: "está instável", recusou: "recusou a pergunta sem responder",
};

const origin = ({ nome, revisada }) => `Fonte: ${nome}${revisada ? "" : ", ainda sem a revisão de quem conhece o assunto"}.`;

// Quem respondeu. No modo automático, também quem ficou de fora, e por quê: a troca nunca é em silêncio.
export function writtenBy({ nome, no_lugar_de: passed = [] }) {
  const why = passed.map((one) => `${one.nome} (${PASSED[one.motivo] ?? "não pôde responder"})`).join(", ");
  return why ? `Respondido por ${nome}, no lugar de ${why}.` : `Respondido por ${nome}.`;
}

export function table({ titulo, colunas, linhas, nota }) {
  const head = el("tr", {}, ...colunas.map((name) => el("th", { scope: "col", textContent: name })));
  const rows = linhas.map((cells) => el("tr", {}, ...cells.map((cell) => el("td", { textContent: cell ?? "Não informado" }))));
  const caption = el("caption", { textContent: titulo });
  // Rola sozinha em telas estreitas, inclusive pelo teclado.
  const box = el("div", { className: "scroll", tabIndex: 0 }, el("table", {}, caption, el("thead", {}, head), el("tbody", {}, ...rows)));
  box.setAttribute("role", "region");
  box.setAttribute("aria-label", titulo);
  return nota ? el("div", { className: "stack" }, box, el("p", { className: "hint", textContent: nota })) : box;
}

export function sources(details) {
  if (!details?.fonte) return null;
  const { fonte, em, criterios = [], avisos = [], simulada } = details;
  const lines = [["Fonte", simulada ? `${fonte} (dados simulados)` : fonte], ["Consultado em", em ? moment(em) : null], ...criterios];
  const list = el("dl", {}, ...lines.filter(([, value]) => value).flatMap(([name, value]) => [el("dt", { textContent: name }), el("dd", { textContent: value })]));
  const notes = avisos.map((text) => el("p", { className: "message warning", textContent: text }));
  return el("details", { className: "sources" }, el("summary", { textContent: "De onde veio" }), list, ...notes);
}

// As páginas em que a resposta se apoia. O endereço vem de fora: só https vira um link, e a página aberta não sabe de onde.
export function references(details) {
  const pages = (details?.referencias ?? []).filter(({ url }) => /^https:\/\/[^\s]+$/i.test(url));
  if (!pages.length) return null;
  const line = ({ titulo, site, url, acessada_em, lida }) => el("li", {},
    el("a", { href: url, target: "_blank", rel: "noopener noreferrer nofollow", textContent: titulo || site }),
    ` ${site} · ${lida ? "aberta" : "vista no buscador"} em ${moment(acessada_em)}`);
  return el("div", { className: "stack" },
    el("p", { className: "hint", textContent: "Páginas da internet, sem conferência da loja. Os links abrem fora do Teseu." }),
    el("ol", { className: "references" }, ...pages.map(line)),
    el("p", { className: "hint", textContent: "Se servir para a loja, confira e registre em Base técnica, com o endereço da página." }));
}

export function installTalksView(talks, { enterSends = () => true, clipboard = globalThis.navigator?.clipboard, confirm = (text) => window.confirm(text), remember = () => {}, files = NO_FILES } = {}) {
  const form = $("talk-form");
  const box = $("talk-question");
  let drawn = { turns: null, writing: null, list: null, talk: undefined, files: null };

  function button(label, name, action, props = {}) {
    const made = el("button", { type: "button", className: "secondary", ...props }, icon(name), label);
    made.addEventListener("click", action);
    return made;
  }

  function actions(turn, last) {
    const answer = turn.resposta;
    const row = el("div", { className: "actions answer-actions" });
    if (answer.estado === "concluida" && !answer.retida) {
      if (clipboard) {
        const copy = button("Copiar", "file", async () => {
          const said = await clipboard.writeText(answer.texto).then(() => "Copiada", () => "Não foi possível copiar");
          copy.lastChild.textContent = said;
        });
        row.append(copy);
      }
      for (const [value, label] of talks.state.talk?.temporary ? [] : [[1, "Ajudou"], [-1, "Não ajudou"]]) {
        const chosen = answer.avaliacao === value;
        const rate = el("button", { type: "button", className: "secondary", textContent: label });
        rate.setAttribute("aria-pressed", String(chosen));
        rate.dataset.rating = `${turn.id} ${value}`;
        rate.addEventListener("click", () => void talks.rate(turn, value));
        row.append(rate);
      }
    }
    if (last && answer.estado === "concluida") row.append(button("Gerar outra resposta", "plus", renew));
    if (last && ["parada", "interrompida", "falhou"].includes(answer.estado)) {
      row.append(button("Tentar de novo", "send", () => void talks.again()));
    }
    return row.childElementCount ? row : null;
  }

  function reply(...content) {
    const mark = icon("fio-chat");
    mark.setAttribute("class", "fio fio-chat");
    return el("div", { className: "reply" }, mark, el("div", { className: "reply-body" }, ...content));
  }

  function answered(turn, last) {
    const answer = turn.resposta;
    if (!answer) return reply(el("p", { className: "message", textContent: STATES.interrompida }));
    if (answer.estado !== "concluida") {
      return reply(el("p", { className: "message warning", textContent: answer.mensagem ?? STATES[answer.estado] }), actions(turn, last));
    }
    if (answer.retida) return reply(el("p", { className: "message warning", textContent: WITHHELD }), ...versions(turn), actions(turn, last));
    const note = KINDS[answer.tipo];
    return reply(
      el("p", { className: "message answer", textContent: answer.texto }),
      ...(answer.tabelas ?? []).map(table),
      references(answer.detalhes),
      answer.detalhes?.origem ? el("p", { className: "hint", textContent: origin(answer.detalhes.origem) }) : null,
      note ? el("p", { className: "hint", textContent: note }) : null,
      answer.detalhes?.memoria ? el("p", { className: "hint", textContent: "Usou o que está na sua memória." }) : null,
      answer.detalhes?.modelo ? el("p", { className: "hint", textContent: writtenBy(answer.detalhes.modelo) }) : null,
      answer.detalhes?.anexos ? fromFiles(answer.detalhes.anexos) : null,
      sources(answer.detalhes),
      ...versions(turn),
      actions(turn, last),
    );
  }

  // Qual versão está na tela, e como ir para as outras. Uma que não terminou é só dita.
  function versions(turn) {
    const { versoes = [], pendente, resposta } = turn;
    const place = versoes.indexOf(resposta.tentativa);
    const made = [];
    if (pendente) {
      const why = pendente.mensagem ?? STATES[pendente.estado];
      made.push(el("p", { className: "message warning", textContent: `Outra versão: ${why}` }));
    }
    if (versoes.length < 2) return made;
    const move = (label, name, step) => {
      const one = el("button", { type: "button", className: "secondary", textContent: label });
      const off = !versoes[place + step];
      one.setAttribute("aria-label", name);
      one.setAttribute("aria-disabled", String(off)); // e não `disabled`: o foco fica onde estava
      one.dataset.rating = `${turn.id} versao ${step}`;
      one.addEventListener("click", () => (off ? undefined : void talks.version(turn, versoes[place + step])));
      return one;
    };
    const said = el("span", { textContent: `Versão ${place + 1} de ${versoes.length}` });
    said.setAttribute("role", "status");
    const row = el("div", { className: "actions answer-actions" }, move("Anterior", "Ver a versão anterior", -1), said, move("Próxima", "Ver a próxima versão", 1));
    row.setAttribute("role", "group");
    row.setAttribute("aria-label", "Versões da resposta");
    return [...made, row];
  }

  // Outra versão, e o anúncio dela para quem não a vê chegar.
  async function renew() {
    $("talk-done").textContent = "";
    await talks.another();
    announce();
    if (document.activeElement === document.body) box.focus();
  }

  // O que foi enviado com a pergunta. Um arquivo apagado simplesmente não aparece.
  function sentWith(turn) {
    const found = files.state.kept.filter((one) => one.pergunta === turn.id);
    return found.length ? el("ul", { className: "attachments", ariaLabel: "Arquivos da pergunta" }, ...found.map(attached)) : null;
  }

  // Quais arquivos a resposta usou, e o que saiu de cada um. Os dados vêm do arquivo: apagado, some tudo.
  function fromFiles(ids) {
    const lines = ids.map((id) => {
      const one = files.state.kept.find((other) => other.id === id);
      if (!one) return "um arquivo que foi apagado";
      const used = confirmed(one);
      return used ? `${one.nome} (versão ${one.versao}): ${used}` : `${one.nome}, sem nenhum dado conferido`;
    });
    return el("p", { className: "hint", textContent: `Arquivo considerado: ${lines.join("; ")}.` });
  }

  const asked = (text) => el("p", { className: "asked", textContent: text });

  function renderTurns({ talk, writing }) {
    const turns = talk?.turns ?? [];
    if (drawn.turns !== turns || drawn.files !== files.state.kept) {
      const focused = document.activeElement?.dataset?.rating;
      $("talk-turns").replaceChildren(
        ...turns.map((turn, index) => {
          const last = index === turns.length - 1 && !writing;
          return el("li", {}, asked(turn.pergunta), sentWith(turn), answered(turn, last));
        }),
      );
      drawn.turns = turns;
      drawn.files = files.state.kept;
      if (focused) document.querySelector(`[data-rating="${focused}"]`)?.focus();
    }
    // Uma nova tentativa toma o lugar da resposta que falhou.
    const replaced = writing?.turn.id && turns.some((turn) => turn.id === writing.turn.id || turn === writing.turn.anterior);
    $("talk-turns").lastElementChild?.classList.toggle("retrying", Boolean(replaced));
    const live = $("talk-writing");
    live.hidden = !writing;
    if (!writing) {
      // A resposta trocou de lugar: ela continua à vista, acima do campo.
      if (drawn.writing) $("talk-turns").lastElementChild?.scrollIntoView?.({ block: "nearest" });
      live.replaceChildren();
      drawn.writing = null;
      return;
    }
    if (drawn.writing !== writing.turn.pergunta) {
      const text = el("p", { id: "talk-text", className: "message answer" });
      const loading = el("p", { id: "talk-progress", className: "message loading" });
      live.replaceChildren(asked(writing.turn.pergunta), reply(loading, text, el("div", { id: "talk-tables", className: "stack" })));
      drawn.writing = writing.turn.pergunta;
      live.scrollIntoView?.({ block: "nearest" }); // a pergunta que acabou de ser feita, em uma conversa longa
    }
    $("talk-progress").hidden = Boolean(writing.text);
    $("talk-progress").textContent = writing.stopping ? "Parando…" : (DOING[writing.doing] ?? "Pensando na resposta…");
    if ($("talk-text").textContent !== writing.text) $("talk-text").textContent = writing.text;
    if ($("talk-tables").childElementCount !== writing.tables.length) $("talk-tables").replaceChildren(...writing.tables.map(table));
  }

  // Em uma tela estreita, a lista fica recolhida: a conversa vem primeiro.
  function settle() {
    $("talks-side").open = window.matchMedia?.("(min-width: 1000px)").matches ?? true;
  }

  function line(one, open) {
    const name = one.titulo ?? "Sem título";
    const made = el("button", { type: "button", className: "talk-line" }, el("span", { textContent: name }), el("small", { textContent: moment(one.ultima_em) }));
    if (one.id === open) made.setAttribute("aria-current", "true");
    made.dataset.talk = one.id;
    made.addEventListener("click", () => {
      settle();
      void talks.show(one.id);
      $("talk-title").focus();
    });
    return el("li", {}, made);
  }

  function renderList({ list, talk }) {
    const key = [list, talk?.id];
    if (drawn.list?.[0] === key[0] && drawn.list[1] === key[1]) return;
    drawn.list = key;
    const focused = document.activeElement?.dataset?.talk;
    $("talks-pinned").replaceChildren(...list.pinned.map((one) => line(one, talk?.id)));
    $("talks-pinned-title").hidden = $("talks-pinned").hidden = !list.pinned.length;
    $("talks-recent").replaceChildren(...list.recent.map((one) => line(one, talk?.id)));
    if (focused) document.querySelector(`[data-talk="${focused}"]`)?.focus();
    const empty = !list.loading && !list.error && !list.pinned.length && !list.recent.length;
    const nothing = list.search ? "Nenhuma conversa com esse texto." : list.archived ? "Nenhuma conversa arquivada." : "Suas conversas aparecem aqui.";
    $("talks-note").textContent = list.error ?? (list.loading ? "Procurando…" : empty ? nothing : "");
    $("talks-more").hidden = !list.next;
    $("talks-more").disabled = list.loading;
  }

  function renderModels({ models, model }) {
    // Com um só modelo não há o que escolher, e o nome dele aparece em cada resposta.
    $("talk-model-row").hidden = !((models?.modelos.length ?? 0) > 1);
    $("talk-web").hidden = !models?.internet;
    if (drawn.models !== models) {
      drawn.models = models;
      $("talk-model").replaceChildren(el("option", { value: "", textContent: "Automático" }),
        ...(models?.modelos ?? []).map(({ id, nome, instavel }) => el("option", { value: id, textContent: instavel ? `${nome} (instável agora)` : nome })));
      const absent = models?.indisponiveis ?? [];
      $("talk-model-absent").hidden = !absent.length;
      $("talk-model-absent").textContent = absent.map(({ nome, motivo }) => `${nome}: ${ABSENT[motivo] ?? "indisponível"}.`).join(" ");
    }
    $("talk-model").value = model ?? "";
  }

  function render(state) {
    const { talk, writing, opening, draftError, note } = state;
    const empty = !talk?.turns.length && !writing && !opening && !note;
    $("talk").dataset.empty = String(empty);
    $("talk-title").textContent = talk?.title ?? (empty ? "Como posso ajudar com sua loja hoje?" : "Nova conversa");
    $("talk-menu").hidden = !talk?.turns.length || Boolean(talk.temporary);
    $("talk-passing").hidden = !talk?.temporary;
    if (talk) {
      $("talk-pin").textContent = talk.pinned ? "Soltar do topo" : "Fixar no topo";
      $("talk-archive").textContent = talk.archived ? "Tirar do arquivo" : "Arquivar";
    }
    $("talk-temporary").setAttribute("aria-pressed", String(Boolean(talk?.temporary)));
    if (drawn.talk !== talk?.id) {
      drawn.talk = talk?.id;
      $("talk-menu").open = false;
      $("talk-rename").hidden = true;
    }
    $("talk-earlier").hidden = !talk?.before;
    renderTurns(state);
    $("talk-note").textContent = opening ? "Abrindo a conversa…" : (note ?? "");
    renderModels(state);
    const off = state.models?.ligado === false;
    $("talk-error").textContent = draftError ?? (off ? OFF : "");
    $("talk-send").hidden = Boolean(writing);
    $("talk-stop").hidden = !writing;
    $("talk-stop").disabled = !writing?.answer || writing.stopping;
    $("talk-send").disabled = opening || off || !box.value.trim();
    form.setAttribute("aria-busy", String(Boolean(writing)));
    renderList(state);
  }

  // Anunciada inteira, no fim: letra por letra, um leitor de tela não a acompanharia.
  function announce() {
    const turn = talks.state.talk?.turns.at(-1);
    const last = turn?.pendente ?? turn?.resposta;
    if (last) $("talk-done").textContent = last.estado === "concluida" ? `Resposta: ${last.texto ?? WITHHELD}` : (last.mensagem ?? STATES[last.estado]);
  }

  async function send() {
    const text = box.value;
    if (!text.trim() || talks.state.writing || talks.state.models?.ligado === false) return;
    if (files.blocked()) {
      $("talk-error").textContent = BUSY;
      return;
    }
    $("talk-done").textContent = "";
    box.value = "";
    const accepted = await talks.ask(text, files.ready());
    if (accepted) await files.load(); // agora eles são da pergunta que acabou de ser feita
    if (!accepted && !box.value && talks.state.draftError) box.value = text; // não foi guardada: não se perde
    if (accepted) announce();
    render(talks.state);
    if (document.activeElement === document.body) box.focus(); // o botão de parar sumiu com o foco
  }

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    void send();
  });
  box.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.isComposing || event.altKey || event.metaKey) return;
    const wants = enterSends() ? !event.shiftKey : event.ctrlKey;
    if (!wants) return;
    event.preventDefault();
    void send();
  });
  box.addEventListener("input", () => render(talks.state));
  $("talk-web").addEventListener("click", () => {
    if (!box.value.startsWith(ASK_WEB)) box.value = `${ASK_WEB}${box.value}`.slice(0, box.maxLength);
    box.focus();
    render(talks.state);
  });
  $("talk-model").addEventListener("change", (event) => talks.choose(event.target.value));
  $("talk-stop").addEventListener("click", () => void talks.stop());
  $("talk-new").addEventListener("click", () => {
    talks.start();
    box.focus();
  });
  $("talk-temporary").addEventListener("click", () => {
    settle();
    talks.start({ temporary: true });
    box.focus();
  });
  $("talk-remember").addEventListener("click", () => remember(talks.state.talk.id));
  $("talk-earlier").addEventListener("click", () => void talks.earlier());
  $("talks-more").addEventListener("click", () => void talks.more());
  const search = $("talks-search");
  const look = () => void talks.search({ search: search.elements.busca.value.trim(), archived: search.elements.arquivadas.checked });
  search.addEventListener("submit", (event) => {
    event.preventDefault();
    look();
  });
  search.elements.arquivadas.addEventListener("change", look);
  $("talk-pin").addEventListener("click", () => void talks.change({ fixada: !talks.state.talk.pinned }));
  $("talk-archive").addEventListener("click", () => void talks.change({ arquivada: !talks.state.talk.archived }));
  const rename = $("talk-rename");
  $("talk-name").addEventListener("click", () => {
    rename.hidden = false;
    rename.elements.titulo.value = talks.state.talk.title ?? "";
    rename.elements.titulo.focus();
  });
  rename.addEventListener("submit", async (event) => {
    event.preventDefault();
    const save = rename.querySelector("button");
    busy(save, "Salvando…");
    const saved = await talks.change({ titulo: rename.elements.titulo.value });
    release(save);
    if (saved) {
      rename.hidden = true;
      $("talk-title").focus();
    }
  });
  $("talk-erase").addEventListener("click", async () => {
    if (!confirm("Apagar esta conversa? As perguntas e as respostas somem, e não há como desfazer.")) return;
    await talks.erase();
    $("talk-title").focus();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && talks.state.writing && $("talk").contains(document.activeElement)) void talks.stop();
  });

  return {
    render,
    forget() {
      drawn = { turns: null, writing: null, list: null, talk: undefined, files: null };
      box.value = "";
      $("talk-done").textContent = "";
      rename.elements.titulo.value = "";
      search.reset();
    },
  };
}
