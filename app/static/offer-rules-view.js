// Desenha as regras de sugestão: a lista, o formulário de rascunho e a simulação com uma venda inventada.

import { $, el, moment } from "./ui.js";

const COMPATIBILITY = { unknown: "Compatibilidade não confirmada", confirmed: "Compatibilidade confirmada", incompatible: "Marcada como incompatível" };
// Por que uma sugestão não sairia. O motivo vem do servidor; a frase, daqui.
export const REASONS = {
  venda_com_duvida: "a venda tem uma dúvida em aberto",
  venda_nao_aberta: "a venda não está aberta",
  sem_unidade: "a venda não tem uma unidade conhecida",
  itens_incompletos: "falta saber o produto de algum item",
  regra_pausada: "a regra está pausada",
  fora_da_vigencia: "fora do período da regra",
  conexao_antiga: "a empresa conectou de novo ao Bling: escolha os produtos outra vez",
  outra_unidade: "a regra é de outra unidade",
  compatibilidade_nao_confirmada: "a compatibilidade não foi confirmada",
  sem_o_produto_x: "o produto da regra não está na venda",
  produto_y_ja_incluido: "o produto sugerido já está na venda",
  estoque_desconhecido: "o estoque do produto sugerido é desconhecido",
  estoque_insuficiente: "não há estoque bastante do produto sugerido",
};

const amount = (value) => Number(value).toLocaleString("pt-BR", { maximumFractionDigits: 4 });
const productText = ({ descricao, codigo, id }) => `${descricao} (${codigo ? `código ${codigo}, ` : ""}ID ${id})`;

function period({ inicio, fim }) {
  if (!inicio && !fim) return null;
  return [inicio && `a partir de ${moment(inicio)}`, fim && `até ${moment(fim)}`].filter(Boolean).join(" ");
}

function lines(version) {
  return [
    `Quem leva ${productText(version.produto_x)} pode precisar de ${productText(version.produto_y)}.`,
    [version.unidade?.nome ?? "Todas as unidades", `prioridade ${version.prioridade}`, `estoque mínimo ${amount(version.estoque_minimo)}`, period(version)].filter(Boolean).join(" · "),
    `${COMPATIBILITY[version.compatibilidade]}${version.evidencia ? `: ${version.evidencia}` : ""}`,
    version.observacao,
  ].filter(Boolean);
}

// O campo de data e hora não tem fuso: vale o deste computador.
const toInput = (value) => {
  if (!value) return "";
  const date = new Date(value);
  return new Date(date - date.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};
const fromInput = (value) => (value ? new Date(value).toISOString() : null);

export function installOfferRulesView(rules, { confirm = (text) => window.confirm(text) } = {}) {
  const form = $("offer-form");
  const trial = $("offer-simulation-form");
  let drawn = null;
  let editing = null;

  const button = (textContent, onclick, className = "secondary") => el("button", { type: "button", className, textContent, onclick, disabled: rules.state.loading });
  const tag = (textContent, tone) => {
    const node = el("span", { className: "status-tag", textContent });
    node.dataset.tone = tone;
    return node;
  };

  function versionBlock(heading, version) {
    return [
      el("p", {}, el("strong", { textContent: `${heading} · versão ${version.numero}` })),
      ...lines(version).map((textContent) => el("p", { textContent })),
      version.conexao_atual ? null : el("p", { className: "warning", textContent: "A empresa conectou de novo ao Bling. Escolha os produtos outra vez: até lá, esta versão não sugere nada." }),
    ];
  }

  function ruleRow(rule, history) {
    const { publicada, rascunho, pausada } = rule;
    const shown = rascunho ?? publicada;
    const state = rule.ignorada ? ["Ignorada: recurso desligado", "wait"] : pausada ? ["Pausada", "wait"] : publicada ? ["Em vigor", "on"] : ["Só rascunho", ""];
    const more = history
      ? el("details", { open: true }, el("summary", { textContent: "Versões publicadas" }), el("ul", {}, ...history.map((version) =>
        el("li", { textContent: `Versão ${version.numero}, por ${version.publicada_por ?? "alguém que saiu"} em ${moment(version.publicada_em)}${version.terminou_em ? `, até ${moment(version.terminou_em)}` : ""}: ${lines(version).join(" ")}` }))))
      : null;
    return el("li", {}, el("div", {},
      el("p", { className: "sale-title" }, el("strong", { textContent: shown.titulo }), tag(...state), rule.aprendida ? tag("Aprendida", "") : null),
      ...(publicada ? versionBlock("Publicada", publicada) : []),
      ...(rascunho ? versionBlock("Rascunho, ainda não vale", rascunho) : []),
      more),
    el("div", { className: "actions" },
      rule.aprendida ? null : button(rascunho ? "Editar rascunho" : "Editar", () => rules.edit(rule)),
      rascunho ? button("Publicar", () => confirm(`Publicar “${rascunho.titulo}”? Ela passa a valer para as próximas vendas.`) && void rules.publish(rule), "") : null,
      publicada ? button(pausada ? "Retomar" : "Pausar", () => void rules.pause(rule, !pausada)) : null,
      publicada && !history ? button("Ver versões", () => void rules.readHistory(rule)) : null,
      button("Arquivar", () => confirm(`Arquivar “${shown.titulo}”? Ela deixa de valer e sai desta lista. O histórico continua guardado.`) && void rules.archive(rule), "danger")));
  }

  function fill(rule, units) {
    const version = rule.rascunho ?? rule.publicada ?? null;
    form.reset();
    const { elements } = form;
    $("offer-unit").replaceChildren(el("option", { value: "", textContent: "Todas" }), ...units.map(({ id, nome }) => el("option", { value: id, textContent: nome })));
    if (!version) return;
    elements.titulo.value = version.titulo;
    elements.produto_x.value = version.produto_x.id;
    elements.produto_y.value = version.produto_y.id;
    elements.unidade.value = version.unidade?.id ?? "";
    elements.compatibilidade.value = version.compatibilidade;
    elements.evidencia.value = version.evidencia ?? "";
    elements.observacao.value = version.observacao ?? "";
    elements.estoque_minimo.value = version.estoque_minimo;
    elements.prioridade.value = version.prioridade;
    elements.inicio.value = toInput(version.inicio);
    elements.fim.value = toInput(version.fim);
  }

  function simulated({ avaliadas, escolhida }) {
    return [
      el("h4", { textContent: escolhida ? `Sugeriria “${avaliadas.find(({ versao }) => versao === escolhida).titulo}”` : "Não sugeriria nada" }),
      el("ul", { className: "rows" }, ...avaliadas.map((one) => el("li", {}, el("div", {},
        el("strong", { textContent: `${one.titulo}${one.rascunho ? " (rascunho)" : ""}` }),
        el("p", { textContent: one.versao === escolhida ? "Seria a sugestão desta venda."
          : one.recusada_por ? `Não: ${one.conferencias.filter(({ passou }) => !passou).map(({ motivo }) => REASONS[motivo] ?? motivo).join("; ")}.`
            : "Também serviria, mas outra regra tem prioridade. Só uma sugestão por venda." }))))),
    ];
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (rules.state.loading) return;
    const { elements } = form;
    const text = (name) => elements[name].value.trim() || null;
    const saved = await rules.save({
      titulo: text("titulo"), produto_x: text("produto_x"), produto_y: text("produto_y"), unidade: text("unidade"),
      compatibilidade: elements.compatibilidade.value, evidencia: text("evidencia"), observacao: text("observacao"),
      estoque_minimo: elements.estoque_minimo.value, prioridade: Number(elements.prioridade.value),
      inicio: fromInput(elements.inicio.value), fim: fromInput(elements.fim.value),
    });
    if (saved) $("offers-rules-title").focus();
  });
  $("offer-cancel").addEventListener("click", () => rules.edit(null));
  $("offer-new").addEventListener("click", () => rules.edit({}));
  trial.addEventListener("submit", (event) => {
    event.preventDefault();
    const { produtos, unidade, estoque, aberta } = trial.elements;
    const codes = produtos.value.split(/[\s,;]+/).filter(Boolean);
    // O mesmo estoque para todos os produtos sugeridos: a simulação testa as regras, e não o saldo real.
    const offered = (rules.state.view?.regras ?? []).map((rule) => (rule.rascunho ?? rule.publicada).produto_y.id);
    const stock = estoque.value === "" ? {} : Object.fromEntries(offered.map((id) => [id, estoque.value]));
    void rules.simulate({ itens: codes.map((produto) => ({ produto })), unidade: unidade.value || null, aberta: aberta.checked, estoque: stock });
  });

  return {
    forget() {
      form.reset();
      trial.reset();
      drawn = editing = null;
      for (const id of ["offer-rules-list", "offer-simulation", "offer-unit", "offer-trial-unit"]) $(id).replaceChildren();
    },
    render({ view, loading, error, editing: chosen, history, simulation }) {
      $("offer-rules-loading").textContent = loading ? "Carregando…" : "";
      $("offer-rules-error").textContent = error ?? "";
      for (const id of ["offer-new", "offer-save"]) $(id).disabled = loading;
      $("offer-rules-unavailable").hidden = !view || view.produtos_disponiveis;
      $("offer-rules-unavailable").textContent = view?.motivo ? `${view.motivo} Sem ela, uma regra não pode ser escrita nem publicada.` : "";
      $("offer-new").hidden = !view?.produtos_disponiveis || chosen !== null;
      form.hidden = !view || chosen === null;
      trial.hidden = !view?.regras.length;
      if (!view) return;
      if (chosen !== editing) {
        editing = chosen;
        if (chosen) {
          fill(chosen, view.unidades);
          $("offer-form-title").textContent = chosen.id ? "Editar a regra" : "Nova regra";
          form.elements.titulo.focus();
        }
      }
      const next = JSON.stringify([view, loading, history, simulation]);
      if (next === drawn) return;
      drawn = next;
      const unit = $("offer-trial-unit").value;
      $("offer-trial-unit").replaceChildren(el("option", { value: "", textContent: "Sem unidade" }), ...view.unidades.map(({ id, nome }) => el("option", { value: id, textContent: nome })));
      $("offer-trial-unit").value = unit;
      $("offer-rules-list").replaceChildren(view.regras.length
        ? el("ul", { className: "rows" }, ...view.regras.map((rule) => ruleRow(rule, history[rule.id])))
        : el("p", { className: "empty", textContent: "Nenhuma regra ainda. Sem regras, o Teseu não sugere nada." }));
      $("offer-simulation").replaceChildren(...(simulation ? simulated(simulation) : []));
    },
  };
}
