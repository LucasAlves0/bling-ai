// Desenha a biblioteca da loja: a lista, a busca por trecho, um documento e o envio.

import { pairs, said, tag, who } from "./knowledge-view.js";
import { $, el, moment } from "./ui.js";

const STATES = {
  valendo: ["Valendo", "on"], em_analise: ["Em análise", "wait"], recusado: ["Recusado", "bad"],
  vencido: ["Vencido", "bad"], retirado: ["Retirado", "wait"],
};
const VERSIONS = { ready: "pronta", waiting: "em análise", refused: "recusada" };
const day = (value) => value.split("-").reverse().join("/");

export function installLibraryView(library, { confirm = (text) => window.confirm(text) } = {}) {
  const [search, form] = ["library-search", "library-form"].map($);
  let writing = null;
  let drawn = {};

  const button = (textContent, onclick, className = "secondary") => el("button", { type: "button", className, textContent, onclick });
  const option = ({ valor, rotulo }) => el("option", { value: valor, textContent: rotulo });
  const named = (options, value) => options.find(({ valor }) => valor === value)?.rotulo ?? value;

  // O botão usado costuma sumir com a lista: o foco vai para o que chegou, e a situação é dita a quem não vê a tela.
  async function act(work, message, target = () => null) {
    const from = document.activeElement;
    const done = await work;
    if (done && message) $("library-said").textContent = message;
    const { activeElement: here, body } = document;
    if (here !== body && !$("library").contains(here)) return done;
    const back = from !== body && from.isConnected && !from.disabled ? from : null;
    ((done ? target() : null) ?? back ?? $("library-title")).focus();
    return done;
  }

  function document_(one, { curadoria, tipos, direitos }) {
    const { id, titulo, tipo, aparelho, marca, modelos, unidade, publico, edicao, valido_ate: until, versao, vale, situacao, motivo, no_chat: speaks } = one;
    const where = [named(tipos, tipo), aparelho, marca, modelos.slice(0, 5).join(", "), edicao ? `edição ${edicao}` : null, unidade ? `só na unidade ${unidade}` : null];
    return el("li", {}, el("div", {},
      el("p", {}, el("strong", { textContent: titulo }), tag(STATES[situacao] ?? [situacao, "wait"])),
      said(where.filter(Boolean).join(" · ")),
      motivo ? said(motivo, "warning") : null,
      vale !== null && vale !== versao ? said(speaks ? `Enquanto isso, a versão ${vale} continua valendo.` : `A versão ${vale} continua guardada, mas o assistente não a usa.`, "hint") : null,
      until && situacao === "valendo" ? said(`Vale até ${day(until)}.`, "hint") : null,
      curadoria && situacao === "valendo" && !speaks
        ? said(publico === "curators" ? "O assistente não usa: só quem cuida da curadoria vê." : `O assistente não usa: ${named(direitos, one.direito).toLowerCase()}.`, "hint") : null),
    el("div", { className: "actions" },
      situacao === "retirado" && !curadoria ? null : button("Abrir", () => void act(library.look(id), "Documento aberto.", () => $("library-open-title"))),
      curadoria && situacao !== "retirado" ? button("Trocar por outra versão", () => library.write(one)) : null,
      curadoria && situacao !== "retirado"
        ? button("Retirar", () => confirm(`Retirar “${titulo}”? O texto é apagado daqui e deixa de responder. Para voltar, será preciso enviar o arquivo de novo.`)
          && void act(library.withdraw(one), "Documento retirado. Os trechos foram apagados."), "danger") : null));
  }

  function found({ texto, trechos }) {
    return [
      el("h4", { id: "library-found-title", tabIndex: -1, textContent: `Trechos para “${texto}”` }),
      trechos.length ? el("ul", { className: "rows" }, ...trechos.map((one) => el("li", {}, el("div", {},
        el("p", {}, el("strong", { textContent: one.referencia }), one.exato ? tag(["Código exato", "on"]) : one.parecido ? tag(["Assunto parecido", "wait"]) : null),
        el("blockquote", { textContent: one.texto })),
      el("div", { className: "actions" }, button("Abrir documento", () => void act(library.look(one.documento), "Documento aberto.", () => $("library-open-title")))))))
        : said("Nenhum trecho encontrado. Isso não quer dizer que a loja não tenha uma regra: ela pode não estar aqui.", "empty"),
    ];
  }

  function opened({ documento, versoes, trechos, tem_mais: more, paginas_sem_texto: silent }, { direitos, curadoria }) {
    return [
      el("h4", { id: "library-open-title", tabIndex: -1, textContent: documento.titulo }),
      pairs([
        ["De onde veio", documento.origem], ["A loja pode usar?", named(direitos, documento.direito)],
        ["Versão em uso", documento.vale === null ? "Nenhuma" : String(documento.vale)], ["Vale até", documento.valido_ate ? day(documento.valido_ate) : "Sem prazo"],
        ["Atualizado em", moment(documento.atualizado_em)],
      ]),
      silent.length ? said(`Sem texto ${silent.length === 1 ? "na página" : "nas páginas"} ${new Intl.ListFormat("pt-BR").format(silent.map(String))}. O que está em imagem ali não é lido, e a busca não o encontra. Confira no original.`, "warning") : null,
      trechos.length ? el("div", { className: "stack" }, ...trechos.map(({ pagina, secao, texto }) => el("section", {},
        pagina || secao ? said([pagina ? `Página ${pagina}` : null, secao].filter(Boolean).join(" · "), "hint") : null,
        el("p", { className: "passage", textContent: texto })))) : said("Não há texto para mostrar.", "empty"),
      more ? button("Mostrar mais", () => void act(library.lookMore(), "Mais trechos carregados.")) : null,
      curadoria ? el("details", {}, el("summary", { textContent: "Versões" }), el("ul", {}, ...versoes.map((one) =>
        el("li", { textContent: `Versão ${one.versao}, ${VERSIONS[one.situacao] ?? one.situacao}, enviada por ${who(one.por)} em ${moment(one.enviada_em)}.${one.motivo ? ` ${one.motivo}` : ""}` })))) : null,
      el("div", { className: "actions" }, button("Fechar", () => { library.close(); $("library-title").focus(); })),
    ];
  }

  const everywhere = { valor: "todas", rotulo: "Todas" };

  function fill({ replaces }, { pdf, aparelhos, unidades }) {
    form.reset();
    // A unidade do documento pode ter sido desativada. Cair em “Todas” abriria o texto para a empresa inteira.
    const gone = replaces?.id_unidade && !unidades.some(({ valor }) => valor === replaces.id_unidade);
    const lost = gone ? [option({ valor: "", rotulo: `Escolha: ${replaces.unidade ?? "a unidade"} foi desativada` })] : [];
    $("library-form-unit").replaceChildren(...lost, option(everywhere), ...unidades.map(option));
    $("library-form-title").textContent = replaces ? `Outra versão de “${replaces.titulo}”` : "Adicionar documento";
    $("library-form-hint").textContent = `${replaces ? "A versão de agora vale até a nova ficar pronta. Então o texto dela é apagado. " : ""}${
      pdf ? "PDF ou texto (.txt, .md), até 10 MB. Um PDF só com imagens não é lido." : "Texto (.txt, .md), até 10 MB. O envio de PDF ainda não está ativado."}`;
    form.elements.arquivo.accept = pdf ? ".txt,.md,text/plain,text/markdown,application/pdf" : ".txt,.md,text/plain,text/markdown";
    if (replaces) {
      const { tipo, titulo, edicao, marca, modelos, publico, origem, direito, valido_ate: until } = replaces;
      const known = { tipo, titulo, edicao, marca, modelos: modelos.join(", "), publico, origem, direito, valido_ate: until };
      for (const [name, value] of Object.entries(known)) form.elements[name].value = value ?? "";
      form.elements.aparelho.value = aparelhos.find(({ rotulo }) => rotulo === replaces.aparelho)?.valor ?? "";
      form.elements.unidade.value = gone ? "" : replaces.id_unidade ?? everywhere.valor;
    }
    $("library-form-title").focus();
  }

  const submit = (node, work) => node.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!library.state.loading) work();
  });
  submit(search, () => {
    const texto = search.elements.texto.value.trim();
    if (texto) void act(library.search(texto, search.elements.tipo.value), "Busca pronta.", () => $("library-found-title"));
  });
  submit(form, () => {
    const value = (name) => form.elements[name].value.trim();
    const about = { tipo: value("tipo"), titulo: value("titulo"), origem: value("origem"), direito: value("direito"), publico: value("publico") };
    for (const name of ["aparelho", "marca", "edicao", "valido_ate"]) if (value(name)) about[name] = value(name);
    if (value("unidade") !== everywhere.valor) about.unidade = value("unidade");
    else if (library.state.writing.replaces?.id_unidade) about.todas = true;
    const modelos = value("modelos").split(/[,;\n]/).map((one) => one.trim()).filter(Boolean);
    if (modelos.length) about.modelos = modelos;
    const [file] = form.elements.arquivo.files;
    if (file) void act(library.send(file, about), "Documento recebido. Se for um PDF, ele só vale depois da análise.");
  });
  $("library-add").addEventListener("click", () => library.write());
  $("library-cancel").addEventListener("click", () => { library.cancel(); $("library-title").focus(); });
  $("library-refresh").addEventListener("click", () => void act(library.refresh(), "Atualizado."));
  $("library-withdrawn").addEventListener("click", () => void act(library.showWithdrawn(!library.state.withdrawn), "Lista atualizada."));

  function draw(id, data, make) {
    const next = JSON.stringify(data ?? null);
    if (drawn[id] === next) return;
    drawn[id] = next;
    $(id).hidden = !data;
    $(id).replaceChildren(...(data ? make().filter(Boolean) : []));
  }

  return {
    forget() {
      for (const one of [search, form]) one.reset();
      drawn = {};
      writing = null;
      for (const id of ["library-said", "library-form-hint"]) $(id).textContent = "";
      for (const id of ["library-found", "library-open", "library-list", "library-kind", "library-form-kind", "library-form-category", "library-form-unit", "library-form-rights"]) $(id).replaceChildren();
    },
    render({ shelf, withdrawn, found: hits, opened: one, writing: chosen, progress, loading, error }) {
      $("library-loading").textContent = progress !== null ? `Enviando… ${Math.round(progress * 100)}%` : loading ? "Carregando…" : "";
      $("library-error").textContent = error ?? "";
      if (loading) $("library-said").textContent = "";
      $("library").hidden = !shelf && !error;
      form.hidden = !chosen;
      for (const id of ["library-add", "library-withdrawn"]) $(id).hidden = !shelf?.curadoria;
      $("library-withdrawn").textContent = withdrawn ? "Ver os que valem" : "Ver retirados";
      $("library-withdrawn").ariaPressed = String(withdrawn);
      if (shelf && !$("library-kind").options.length) {
        const choose = option({ valor: "", rotulo: "Escolha" });
        $("library-kind").replaceChildren(option({ valor: "", rotulo: "Todos" }), ...shelf.tipos.map(option));
        $("library-form-kind").replaceChildren(choose, ...shelf.tipos.map(option));
        $("library-form-rights").replaceChildren(choose.cloneNode(true), ...shelf.direitos.map(option));
        $("library-form-category").replaceChildren(option({ valor: "", rotulo: "Qualquer um" }), ...shelf.aparelhos.map(option));
      }
      draw("library-list", shelf && { ...shelf, withdrawn }, () => [
        shelf.documentos.length ? el("ul", { className: "rows" }, ...shelf.documentos.map((each) => document_(each, shelf)))
          : said(withdrawn ? "Nenhum documento retirado." : "Nenhum documento na biblioteca.", "empty"),
        shelf.tem_mais ? button("Mostrar mais", () => void act(library.more(), "Mais documentos carregados.")) : null,
      ]);
      draw("library-found", hits, () => found(hits));
      draw("library-open", one, () => opened(one, shelf));
      for (const each of $("library").querySelectorAll("button")) each.disabled = loading && each.id !== "library-cancel";
      if (chosen !== writing) {
        writing = chosen;
        if (chosen) fill(chosen, shelf);
      }
    },
  };
}
