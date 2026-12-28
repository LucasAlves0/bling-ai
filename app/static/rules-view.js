// Desenha as regras de negócio: a que vale, o rascunho, a simulação e as versões antigas.

import { formatDate, formatMoney } from "./sales.js";
import { $, el, moment } from "./ui.js";

const USES = { nenhum: "Não definida (fica fora)", incluidas: "Entra no total", excluidas: "Fora do total", canceladas: "Venda cancelada (fora do total)", abertas: "Pedido em aberto" };
const GROUPS = ["incluidas", "excluidas", "canceladas", "abertas"];
const WEEKS = { segunda: "na segunda-feira", domingo: "no domingo" };
const PREVIOUS = "ontem, semana passada e mês passado são o dia, a semana e o mês inteiros do calendário";
const ENDS = { hoje: "até hoje", fim: "até o último dia" };
const APPLIED = { entra: "Entra no total", fora: "Fora do total", cancelada: "Venda cancelada, fora do total", aberta: "Pedido em aberto, fora do total", nao_citada: "Não definida, fora do total" };
const PROBLEMS = { ausente: "não existe na conta do Bling", ambigua: "aparece mais de uma vez na conta; escolha qual" };
const PENDING = "Ainda não definido";

const plain = (name) => name.normalize("NFKD").replace(/\p{M}/gu, "").toLowerCase().trim().replace(/\s+/g, " ");
const names = (statuses) => statuses.map(({ nome, id }) => (id ? `${nome} (ID ${id})` : nome)).join(", ");
export const versionName = ({ numero }) => (numero ? `Versão ${numero}` : "Regra inicial do Teseu");

export function describeRule(rule) {
  const { periodos } = rule;
  return [
    ["Entram no total", names(rule.incluidas)],
    ["Ficam fora", rule.excluidas.length ? `${names(rule.excluidas)} e todas as outras` : "Todas as outras, inclusive canceladas e em devolução"],
    ["Vendas canceladas", rule.canceladas.length ? names(rule.canceladas) : PENDING],
    ["Pedidos em aberto", rule.abertas.length ? names(rule.abertas) : PENDING],
    ["“Mais vendidos”", rule.mais_vendidos_por ? `Por ${rule.mais_vendidos_por}` : PENDING],
    ["Valor", "Campo total do pedido, sem recalcular desconto ou frete"],
    ["Data", "Data do pedido, com o primeiro e o último dia"],
    ["Lojas", "Todas somadas"],
    ["Hoje, esta semana e este mês", periodos ? `Fuso ${periodos.fuso}; a semana começa ${WEEKS[periodos.semana_comeca_em]}; semana e mês vão ${ENDS[periodos.vai_ate]}` : PENDING],
    ["Ontem, semana passada e mês passado", periodos?.anteriores ? `${PREVIOUS[0].toUpperCase()}${PREVIOUS.slice(1)}` : PENDING],
  ];
}

const facts = (entries) => el("dl", {}, ...entries.map(([term, value]) =>
  el("div", {}, el("dt", { textContent: term }), el("dd", { textContent: value }))));

// As situações da conta e, se o Bling não respondeu ou não as tem mais, também as que a regra já cita.
export function statusRows(rule, catalog) {
  const rows = (catalog ?? []).map(({ id, nome }) => ({ id, nome, twin: catalog.some((other) => other.id !== id && plain(other.nome) === plain(nome)) }));
  const uses = (row, status) => plain(row.nome) === plain(status.nome) && (status.id === null || status.id === row.id);
  const found = rows.map((row) => ({ ...row, use: GROUPS.find((group) => rule[group].some((status) => uses(row, status))) ?? "nenhum" }));
  const lost = GROUPS.flatMap((use) => rule[use].filter((status) => !rows.some((row) => uses(row, status))).map((status) => ({ ...status, twin: status.id !== null, use, lost: catalog !== null })));
  return [...found, ...lost];
}

export function installRulesView(team, { button, line, ask }) {
  let rows = [];

  function fillForm(rule, catalog) {
    rows = statusRows(rule, catalog);
    $("rules-statuses").replaceChildren(...rows.map((row, index) => {
      const select = el("select", { id: `rules-status-${index}` }, ...Object.entries(USES).map(([value, textContent]) => el("option", { value, textContent })));
      select.value = row.use;
      return el("li", {},
        el("label", { htmlFor: select.id, textContent: row.twin ? `${row.nome} (ID ${row.id})` : row.nome }),
        row.lost ? el("span", { className: "warning", textContent: "Não existe na conta conectada" }) : null, select);
    }));
    $("rules-ranking").value = rule.mais_vendidos_por ?? "";
    const { periodos } = rule;
    $("rules-relative").checked = periodos !== null;
    $("rules-zone").value = periodos?.fuso ?? "";
    $("rules-week").value = periodos?.semana_comeca_em ?? "";
    $("rules-end").value = periodos?.vai_ate ?? "";
    $("rules-previous").checked = Boolean(periodos?.anteriores);
    followRelative();
  }

  function followRelative() {
    const on = $("rules-relative").checked;
    $("rules-relative-row").hidden = !on;
    for (const id of ["rules-zone", "rules-week", "rules-end", "rules-previous"]) $(id).disabled = !on; // escondido e obrigatório travaria o envio
  }

  function wantedRule() {
    const chosen = rows.map((row, index) => ({ row, use: $(`rules-status-${index}`).value }));
    const group = (name) => chosen.filter(({ use }) => use === name).map(({ row }) => ({ nome: row.nome, id: row.twin ? row.id : null }));
    return {
      incluidas: group("incluidas"), excluidas: group("excluidas"), canceladas: group("canceladas"), abertas: group("abertas"),
      periodos: $("rules-relative").checked
        ? {
          fuso: $("rules-zone").value.trim(), semana_comeca_em: $("rules-week").value, vai_ate: $("rules-end").value,
          anteriores: $("rules-previous").checked ? "calendario" : null,
        } : null,
      mais_vendidos_por: $("rules-ranking").value || null,
    };
  }

  function drawVersion(version, ...actions) {
    return line(versionName(version), [
      version.publicada_em ? `Publicada em ${moment(version.publicada_em)} por ${version.publicada_por ?? "alguém que saiu"}` : null,
      version.terminou_em ? `Valeu até ${moment(version.terminou_em)}` : null,
      version.restaurada_da ? `Copiada da versão ${version.restaurada_da}` : null,
      `Entram no total: ${names(version.regra.incluidas)}`,
    ], ...actions);
  }

  function draw({ rules }) {
    const { ativa, rascunho, historico, pode_alterar: mine, situacoes } = rules;
    $("rules-active").replaceChildren(
      el("h3", { textContent: `Em vigor: ${versionName(ativa)}` }),
      ativa.publicada_em
        ? el("p", { textContent: `Publicada em ${moment(ativa.publicada_em)} por ${ativa.publicada_por ?? "alguém que saiu"}.` })
        : el("p", { textContent: "Vale até a empresa publicar a própria regra." }),
      facts(describeRule(ativa.regra)));
    $("rules-only-owner").hidden = mine;
    $("rules-draft").hidden = !mine;
    if (mine) {
      $("rules-draft-title").textContent = rascunho ? "Rascunho" : "Preparar uma mudança";
      $("rules-draft-state").textContent = rascunho
        ? `Gravado em ${moment(rascunho.versao)}${rascunho.restaurada_da ? `, copiado da versão ${rascunho.restaurada_da}` : ""}. Ainda não vale para nenhuma consulta.`
        : "Escolha o que entra no total. Nada muda até você publicar.";
      $("rules-offline").hidden = situacoes !== null;
      fillForm(rascunho?.regra ?? ativa.regra, situacoes);
      for (const id of ["rules-discard", "rules-publish", "rules-simulation-form"]) $(id).hidden = !rascunho;
    }
    $("rules-empty").hidden = historico.length > 0;
    $("rules-list").replaceChildren(...historico.map((version) => drawVersion(version, ...(mine
      ? [button("Copiar para o rascunho", versionName(version), () => ask(
        `Copiar a ${versionName(version).toLowerCase()} para o rascunho?`,
        [rascunho ? "O rascunho atual será substituído." : "A regra em vigor não muda.", "Depois de conferir, publique: ela volta com um número novo."],
        "Copiar", () => team.restoreRules(version)))] : []))));
  }

  const amount = (total) => (total === null ? "Não foi possível calcular"
    : `${formatMoney(total.valor)} em ${total.quantidade} ${total.quantidade === 1 ? "pedido" : "pedidos"}${total.completo ? "" : " (incompleto)"}`);

  function drawSimulation({ simulation, busy }) {
    $("rules-simulating").textContent = busy === "simulating" ? "Lendo os pedidos do período…" : "";
    const place = $("rules-simulation");
    if (!simulation) return place.replaceChildren();
    const { atual, rascunho, situacoes, problemas, periodo } = simulation;
    const partial = [atual, rascunho].find((total) => total && !total.completo);
    return place.replaceChildren(
      el("h4", { textContent: `De ${formatDate(periodo.data_inicial)} a ${formatDate(periodo.data_final)}` }),
      ...problemas.map(({ nome, problema }) => el("p", { className: "warning", textContent: `“${nome}” ${PROBLEMS[problema]}.` })),
      partial ? el("p", { className: "warning", textContent: `Comparação incompleta. ${partial.motivo_incompleto}` }) : null,
      facts([["Com a regra em vigor", amount(atual)], ["Com o rascunho", amount(rascunho)]]),
      el("ul", { className: "rows" }, ...situacoes.map(({ nome, uso }) => line(nome, [APPLIED[uso]]))));
  }

  $("rules-relative").addEventListener("change", followRelative);
  $("rules-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const rule = wantedRule();
    $("rules-form-error").textContent = rule.incluidas.length ? "" : "Escolha pelo menos uma situação que entra no total.";
    if (rule.incluidas.length && !team.state.busy) void team.saveRules(rule);
  });
  $("rules-simulation-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const { de, ate } = event.target.elements;
    void team.simulateRules({ data_inicial: de.value, data_final: ate.value });
  });
  $("rules-discard").addEventListener("click", () => ask("Descartar o rascunho?", ["A regra em vigor não muda."], "Descartar", team.discardRules));
  $("rules-publish").addEventListener("click", () => ask("Publicar esta regra?", [
    "Os próximos totais de toda a empresa, na tela e no chat, passam a usar o rascunho gravado. O que você mudou e ainda não gravou fica de fora.",
    "Antes, o Teseu confere no Bling se as situações existem. A versão atual continua no histórico.",
  ], "Publicar", team.publishRules));

  return {
    draw, drawSimulation,
    forget() {
      for (const id of ["rules-active", "rules-statuses", "rules-simulation"]) $(id).replaceChildren();
      for (const id of ["rules-form", "rules-simulation-form"]) $(id).reset();
      followRelative();
    },
  };
}
