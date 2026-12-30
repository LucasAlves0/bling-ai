// Desenha a base técnica: a situação, a busca, a consulta, as contribuições, a curadoria e os candidatos.

import { $, el, moment } from "./ui.js";

const KINDS = { part: "Peça", model: "Modelo", error_code: "Código de erro", variant: "Versão do modelo", compatibility: "Compatibilidade", equivalence: "Substituição" };
const RESULTS = {
  confirmada: ["Comprovado", "on"], com_condicao: ["Só com uma condição", "wait"], encontrada: ["Está na base", "on"],
  falta_dado: ["Falta um dado", "wait"], sem_prova: ["Sem prova na base", "bad"],
};
const STATES = {
  waiting: ["Esperando decisão", "wait"], returned: ["Devolvida para corrigir", "bad"], accepted: ["Aceita", "on"],
  rejected: ["Recusada", "bad"], withdrawn: ["Retirada", "wait"],
};
const DOUBTS = { candidate: "Só coletado", conflicting: "As fontes divergem", incomplete: "Faltam dados", obsolete: "Fonte antiga" };
// Que campos cada pergunta usa. Os outros somem e não são enviados.
const USES = {
  compatibilidade: ["codigo", "marca_da_peca", "modelo", "marca", "etiqueta", "revisao", "tensao"],
  equivalencia: ["codigo", "marca_da_peca", "outro_codigo"],
  peca: ["codigo", "marca_da_peca"],
  modelo: ["modelo", "marca", "etiqueta"],
  tensao: ["modelo", "marca", "aparelho"],
  erro: ["erro", "marca", "aparelho", "modelo"],
};
const TARGETS = { part: "part", model: "appliance_model", error_code: "error_code" };

export const who = (name) => name ?? "alguém que saiu";
const plural = (many, one, more) => `${many.toLocaleString("pt-BR")} ${many === 1 ? one : more}`;

export function tag([textContent, tone]) {
  const node = el("span", { className: "status-tag", textContent });
  node.dataset.tone = tone;
  return node;
}
export const said = (textContent, className = "") => el("p", { className, textContent });
export const pairs = (rows) => el("dl", {}, ...rows.map(([name, value]) => el("div", {}, el("dt", { textContent: name }), el("dd", { textContent: value }))));
const sources = (fontes) => (fontes.length ? el("details", {}, el("summary", { textContent: "De onde veio" }), el("ul", {}, ...fontes.map((textContent) => el("li", { textContent })))) : null);

function table({ titulo, colunas, linhas }) {
  return el("div", { className: "table", role: "region", ariaLabel: titulo ?? "Registros", tabIndex: 0 }, el("table", {},
    el("thead", {}, el("tr", {}, ...colunas.map((textContent) => el("th", { scope: "col", textContent })))),
    el("tbody", {}, ...linhas.map((row) => el("tr", {}, ...row.map((textContent) => el("td", { textContent: textContent ?? "" })))))));
}

function download(file) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(file, null, 1)], { type: "application/json" }));
  el("a", { href: url, download: "contribuicoes.json" }).click();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export function installKnowledgeView(knowledge, { confirm = (text) => window.confirm(text), stock = null, save = download } = {}) {
  const [search, ask, form, explore] = ["knowledge-search", "knowledge-ask", "knowledge-form", "knowledge-explore"].map($);
  let writing = null;
  let drawn = {};

  const button = (textContent, onclick, className = "secondary") => el("button", { type: "button", className, textContent, onclick });
  const option = ({ valor, rotulo }) => el("option", { value: valor, textContent: rotulo });

  // O botão usado costuma sumir com a lista: o foco vai para o que chegou, e a situação é dita a quem não vê a tela.
  async function act(work, message, target = () => null) {
    const from = document.activeElement;
    const done = await work;
    if (done && message) $("knowledge-said").textContent = message;
    const { activeElement: here, body } = document;
    if (here !== body && !$("knowledge").contains(here)) return done;
    const back = from !== body && from.isConnected && !from.disabled ? from : null;
    ((done ? target() : null) ?? back ?? $("knowledge-title")).focus();
    return done;
  }

  // --- situação ---

  function status({ publicacao: now }) {
    if (!now) return [said("Nenhuma publicação em vigor. Até chegar uma, o Teseu não diz se uma peça serve. As contribuições continuam abertas.", "message")];
    const { parts = 0, appliance_models: models = 0, compatibilities = 0, equivalences = 0, error_codes: errors = 0 } = now.contagens;
    return [
      now.simulada ? said("Dados fictícios, para demonstração. Nada aqui vale para uma peça de verdade.", "warning") : null,
      said(`Verificados: ${[plural(parts, "peça", "peças"), plural(models, "modelo", "modelos"), plural(compatibilities, "compatibilidade", "compatibilidades"), plural(equivalences, "equivalência", "equivalências"), plural(errors, "código de erro", "códigos de erro")].join(", ")}.`),
      said(`Publicada em ${moment(now.publicada_em)}. Vale até ${moment(now.valida_ate)}.`, "hint"),
    ];
  }

  // --- busca e consulta ---

  function record(one) {
    const { id, tipo, codigo, titulo, marca, aparelho, exato, fontes } = one;
    return el("li", {}, el("div", {},
      el("p", {}, el("strong", { textContent: `${KINDS[tipo] ?? tipo} ${codigo}` }), exato ? tag(["Código exato", "on"]) : null),
      said([titulo === codigo ? null : titulo, marca, aparelho].filter(Boolean).join(" · ")),
      sources(fontes)),
    el("div", { className: "actions" },
      tipo === "part" ? button("Consultar", () => fillAsk("compatibilidade", { codigo, marca_da_peca: marca })) : null,
      tipo === "model" ? button("Consultar", () => fillAsk("compatibilidade", { modelo: codigo, marca })) : null,
      tipo === "part" && stock?.allowed() ? button("Ver no estoque", () => stock.open(codigo)) : null,
      TARGETS[tipo] ? button("Contestar", () => knowledge.write("correction", { alvo: { target_type: TARGETS[tipo], target_id: id, nome: `${KINDS[tipo]} ${codigo}, ${marca}` } })) : null));
  }

  function results({ texto, registros, tem_mais, parecidos }) {
    return [
      registros.length ? el("ul", { className: "rows" }, ...registros.map(record))
        : said(`Nada verificado para “${texto}”. Isso não quer dizer que a peça não exista ou não sirva.`, "empty"),
      parecidos.length ? said(`Códigos parecidos, de outros itens: ${parecidos.join(", ")}. Confira os números e os zeros na etiqueta.`, "warning") : null,
      tem_mais ? button("Mostrar mais", () => void act(knowledge.more(), "Mais registros carregados.")) : null,
    ];
  }

  function answered({ resultado, texto, tabela, fontes, avisos }) {
    return [
      el("p", {}, tag(RESULTS[resultado] ?? [resultado, "wait"])),
      said(texto),
      tabela ? table(tabela) : null,
      ...avisos.map((one) => said(one, "warning")),
      fontes.length ? pairs(fontes) : null,
    ];
  }

  function adapt() {
    const uses = USES[ask.elements.assunto.value];
    for (const field of ask.querySelectorAll("[data-field]")) {
      field.hidden = !uses.includes(field.dataset.field);
      field.querySelector("input, select").disabled = field.hidden;
    }
  }
  function fillAsk(assunto, values) {
    ask.reset();
    ask.elements.assunto.value = assunto;
    for (const [name, value] of Object.entries(values)) ask.elements[name].value = value ?? "";
    adapt();
    ask.elements[values.codigo ? "modelo" : "codigo"].focus();
  }

  // --- contribuições ---

  function control({ nome, rotulo, obrigatorio, opcoes, longo, sim_ou_nao: yes }, value) {
    const common = { name: nome, required: obrigatorio };
    if (yes) return el("label", { className: "choice" }, el("input", { ...common, type: "checkbox", checked: value === true }), rotulo);
    const label = `${rotulo}${obrigatorio ? "" : " (se souber)"} `;
    if (opcoes.length) {
      const select = el("select", common, option({ valor: "", rotulo: obrigatorio ? "Escolha" : "Não sei" }), ...opcoes.map(option));
      select.value = value ?? "";
      return el("label", {}, label, select);
    }
    if (longo) return el("label", { className: "wide" }, label, el("textarea", { ...common, rows: 2, maxLength: 600, value: value ?? "" }));
    return el("label", {}, label, el("input", { ...common, type: "text", maxLength: 120, autocomplete: "off", spellcheck: false, value: value ?? "" }));
  }

  function fill({ tipo, alvo, anterior }, { formularios, aparelhos }) {
    const kind = formularios.find((one) => one.tipo === tipo);
    form.reset();
    $("knowledge-form-title").textContent = anterior ? `Corrigir: ${kind.rotulo.toLowerCase()}` : kind.rotulo;
    $("knowledge-form-target").textContent = alvo?.nome ? `Registro: ${alvo.nome}.` : "";
    $("knowledge-category").replaceChildren(option({ valor: "", rotulo: "Escolha" }), ...aparelhos.map(option));
    $("knowledge-category").value = anterior?.aparelho ?? "";
    $("knowledge-fields").replaceChildren(...kind.campos.map((one) => control(one, anterior?.conteudo[one.nome])));
    form.elements.evidencia.value = anterior?.evidencia ?? "";
    $("knowledge-form-title").focus();
  }

  function contentOf(fields) {
    const found = {};
    for (const node of fields) {
      if (node.type === "checkbox") {
        if (node.checked) found[node.name] = true;
      } else if (node.value.trim()) found[node.name] = node.value.trim();
    }
    return found;
  }

  function facts(one, { formularios, aparelhos }) {
    const fields = formularios.find(({ tipo }) => tipo === one.tipo)?.campos ?? [];
    const shown = (value, { opcoes }) => (value === true ? "Sim" : (opcoes.find(({ valor }) => valor === value)?.rotulo ?? value));
    return pairs([
      ["Aparelho", aparelhos.find(({ valor }) => valor === one.aparelho)?.rotulo ?? one.aparelho],
      ...fields.filter(({ nome }) => nome in one.conteudo).map((field) => [field.rotulo, shown(one.conteudo[field.nome], field)]),
      ...(one.conteudo.target_id ? [["Registro contestado", one.registro ?? "Não está mais na base"]] : []),
      ["Como sabe", one.evidencia],
    ]);
  }

  function history({ historico }) {
    return el("details", {}, el("summary", { textContent: "Histórico" }), el("ul", {}, ...historico.map(({ em, por, versao, decisao, motivo }) =>
      el("li", { textContent: `${moment(em)}, ${who(por)}: ${decisao ? `${(STATES[decisao] ?? [decisao])[0].toLowerCase()}${motivo ? `, porque ${motivo}` : ""}` : `escreveu a versão ${versao}`}.` }))));
  }

  function own(one, view) {
    const last = one.historico.findLast(({ decisao }) => decisao);
    const open = ["waiting", "returned"].includes(one.situacao);
    return el("li", {}, el("div", {},
      el("p", {}, el("strong", { textContent: one.rotulo }), tag(STATES[one.situacao])),
      open && last?.motivo ? said(`Pedido de quem decide: ${last.motivo}`, "warning") : null,
      facts(one, view),
      one.exportada_em ? said("Enviada para a base. Só vale nas respostas se for verificada e publicada.", "hint") : null,
      history(one)),
    el("div", { className: "actions" },
      open ? button("Corrigir", () => knowledge.write(one.tipo, { anterior: one, alvo: one.conteudo.target_id ? { target_type: one.conteudo.target_type, target_id: one.conteudo.target_id, nome: one.registro } : null })) : null,
      open ? button("Retirar", () => confirm("Retirar esta contribuição? Ela não volta para a fila.") && void act(knowledge.withdraw(one), "Contribuição retirada.")) : null));
  }

  function waiting(one, view) {
    const reason = el("input", { type: "text", maxLength: 500, autocomplete: "off" });
    const decide = (decision, message) => {
      if (decision !== "accepted" && !reason.value.trim()) {
        $("knowledge-error").textContent = "Escreva o motivo, para quem enviou saber o que fazer.";
        reason.focus();
        return;
      }
      void act(knowledge.decide(one, decision, reason.value.trim()), message);
    };
    return el("li", {}, el("div", {},
      el("p", {}, el("strong", { textContent: one.rotulo }), said(`De ${who(one.autor)}, em ${moment(one.enviada_em)}.`, "hint")),
      facts(one, view), history(one),
      el("label", {}, "Motivo, para devolver ou recusar ", reason)),
    el("div", { className: "actions" },
      button("Aceitar para verificação", () => decide("accepted", "Aceita. Ela entra na próxima exportação."), ""),
      button("Devolver", () => decide("returned", "Devolvida para correção.")),
      button("Recusar", () => decide("rejected", "Recusada."), "danger")));
  }

  function listed({ contribuicoes, tem_mais }, draw, empty, more) {
    return [
      contribuicoes.length ? el("ul", { className: "rows" }, ...contribuicoes.map(draw)) : said(empty, "empty"),
      tem_mais ? button("Mostrar mais", () => void act(more(), "Mais contribuições carregadas.")) : null,
    ];
  }

  const candidate = ({ tipo, situacao, rotulo, marca, aparelho, tensao, mercados, divergencias, fontes }) => el("li", {}, el("div", {},
    el("p", {}, el("strong", { textContent: `${KINDS[tipo] ?? tipo} ${rotulo}` }), tag([DOUBTS[situacao] ?? situacao, "bad"])),
    said([marca, aparelho, tensao, mercados.length ? `mercado: ${mercados.join(", ")}` : null].filter(Boolean).join(" · ")),
    Object.keys(divergencias).length ? said(`Divergências: ${Object.entries(divergencias).map(([name, value]) => `${name}: ${[value].flat().map((one) => (typeof one === "object" ? JSON.stringify(one) : one)).join(" ou ")}`).join("; ")}.`, "warning") : null,
    sources(fontes)));

  // --- eventos ---

  const submit = (node, work) => node.addEventListener("submit", (event) => {
    event.preventDefault();
    if (!knowledge.state.loading) work();
  });
  submit(search, () => {
    const texto = search.elements.texto.value.trim();
    if (texto) void act(knowledge.search(texto), "Busca pronta.", () => $("knowledge-found-title"));
  });
  ask.elements.assunto.addEventListener("change", adapt);
  submit(ask, () => {
    const { assunto, ...fields } = contentOf([...ask.elements].filter((node) => node.name && !node.disabled));
    void act(knowledge.consult({ assunto, ...fields }), "Resposta pronta.", () => $("knowledge-answer"));
  });
  submit(form, () => {
    const { alvo } = knowledge.state.writing;
    const conteudo = contentOf($("knowledge-fields").querySelectorAll("input, select, textarea"));
    if (alvo) Object.assign(conteudo, { target_type: alvo.target_type, target_id: alvo.target_id });
    const content = { aparelho: $("knowledge-category").value, conteudo, evidencia: form.elements.evidencia.value.trim() };
    void act(knowledge.save(content), "Contribuição enviada. Ela espera uma decisão e não muda as respostas.", () => $("knowledge-mine-title"));
  });
  submit(explore, () => void act(knowledge.explore(explore.elements.texto.value.trim()), "Candidatos carregados.", () => $("knowledge-explore-title")));
  $("knowledge-cancel").addEventListener("click", () => {
    knowledge.cancel();
    $("knowledge-kind").focus();
  });
  $("knowledge-write").addEventListener("click", () => knowledge.write($("knowledge-kind").value));
  $("knowledge-refresh").addEventListener("click", () => void act(knowledge.refresh(), "Atualizado."));
  async function exporting(again) {
    let file = null;
    const work = knowledge.export(again).then((made) => { file = made; return made !== null; });
    if (await act(work, "Arquivo gerado. Ele é interno: entregue só a quem cuida da base.")) save(file);
  }
  $("knowledge-export").addEventListener("click", () => void exporting(false));
  $("knowledge-export-again").addEventListener("click", () => void exporting(true));
  adapt();

  // --- desenho ---

  // Cada parte só é refeita quando muda: um motivo sendo escrito não some porque outra lista chegou.
  function draw(id, data, make) {
    const next = JSON.stringify(data ?? null);
    if (drawn[id] === next) return;
    drawn[id] = next;
    $(id).hidden = !data;
    $(id).replaceChildren(...(data ? make().filter(Boolean) : []));
  }

  return {
    forget() {
      for (const one of [search, ask, form, explore]) one.reset();
      adapt();
      drawn = {};
      writing = null;
      for (const id of ["knowledge-said", "knowledge-form-target"]) $(id).textContent = "";
      for (const id of ["knowledge-status", "knowledge-found", "knowledge-answer", "knowledge-mine", "knowledge-queue", "knowledge-candidates", "knowledge-fields", "knowledge-category", "knowledge-kind", "knowledge-appliance"]) $(id).replaceChildren();
    },
    render({ view, found, answer, mine, queue, candidates, writing: chosen, loading, error }) {
      $("knowledge-loading").textContent = loading ? "Carregando…" : "";
      $("knowledge-error").textContent = error ?? "";
      if (loading) $("knowledge-said").textContent = "";
      const on = Boolean(view?.ligada);
      $("knowledge-reading").hidden = !on || !view.publicacao;
      $("knowledge-contributing").hidden = !on;
      $("knowledge-curation").hidden = !on || !view.curadoria;
      $("knowledge-exploring").hidden = !view?.exploratorio;
      form.hidden = !chosen;
      draw("knowledge-status", view, () => status(view));
      if (view && !$("knowledge-kind").options.length) {
        // Contestar parte de um registro da busca: sozinho, não diria de qual.
        $("knowledge-kind").replaceChildren(...view.formularios.filter(({ tipo }) => tipo !== "correction").map(({ tipo, rotulo }) => option({ valor: tipo, rotulo })));
        $("knowledge-appliance").replaceChildren(option({ valor: "", rotulo: "Não sei" }), ...view.aparelhos.map(option));
      }
      draw("knowledge-found", found, () => [el("h4", { id: "knowledge-found-title", tabIndex: -1, textContent: `Resultado de “${found.texto}”` }), ...results(found)]);
      draw("knowledge-answer", answer, () => answered(answer));
      draw("knowledge-mine", mine, () => listed(mine, (one) => own(one, view), "Você ainda não enviou nada.", knowledge.moreMine));
      draw("knowledge-queue", queue, () => listed(queue, (one) => waiting(one, view), "Nada esperando decisão.", knowledge.moreQueue));
      draw("knowledge-candidates", candidates, () => [
        candidates.candidatos.length ? el("ul", { className: "rows" }, ...candidates.candidatos.map(candidate)) : said("Nenhum candidato com esse texto.", "empty"),
        candidates.tem_mais ? button("Mostrar mais", () => void act(knowledge.moreCandidates(), "Mais candidatos carregados.")) : null,
      ]);
      $("knowledge-export").hidden = !view?.a_exportar;
      for (const one of $("knowledge").querySelectorAll("button:not(#library button)")) one.disabled = loading;
      if (chosen !== writing) {
        writing = chosen;
        if (chosen) fill(chosen, view);
      }
    },
  };
}
