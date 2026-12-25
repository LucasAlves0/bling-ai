// Desenha o painel. Nenhum número aparece sem dizer o que é: fato, incompleto ou inconclusivo.

import { $, el, moment } from "./ui.js";

export const NATURES = { fato: "Fato", estimativa: "Estimativa", incompleto: "Incompleto", inconclusivo: "Inconclusivo" };
const TONES = { fato: "on", estimativa: "wait", incompleto: "wait", inconclusivo: "wait" };
const MONEY = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });

const number = (value) => Number(value).toLocaleString("pt-BR");
const money = (value) => (value === null ? "Sem valor" : MONEY.format(Number(value)));

function figure(one) {
  if (one.valor === null) return "Sem dados";
  if (one.unidade === "BRL") return money(one.valor);
  return one.de === null ? number(one.valor) : `${number(one.valor)} de ${number(one.de)}`;
}

function tile(one) {
  const nature = el("span", { className: "status-tag", textContent: NATURES[one.natureza] });
  nature.dataset.tone = TONES[one.natureza];
  return el("li", { className: "tile" },
    el("h4", { textContent: one.nome }),
    el("p", { className: "figure", textContent: figure(one) }),
    nature,
    one.motivo ? el("p", { textContent: one.motivo }) : null,
    el("p", { className: "hint", textContent: one.criterio }));
}

function table(label, first, rows, choose) {
  const heads = [first, "Finalizadas", "Valor", "Valor médio", "Canceladas", "Sem confirmação"];
  return el("div", { className: "table", role: "region", ariaLabel: label, tabIndex: 0 }, el("table", {},
    el("thead", {}, el("tr", {}, ...heads.map((textContent) => el("th", { scope: "col", textContent })))),
    el("tbody", {}, ...rows.map((one) => {
      const name = one.id && choose ? el("button", { type: "button", className: "link", textContent: one.nome }) : one.nome;
      if (one.id && choose) name.addEventListener("click", () => choose(one.id));
      const values = [number(one.finalizadas), money(one.total), one.ticket_medio === null ? "Sem dados" : money(one.ticket_medio), number(one.canceladas), number(one.sem_confirmacao)];
      return el("tr", {}, el("th", { scope: "row" }, name), ...values.map((textContent) => el("td", { textContent })));
    }))));
}

function fill(select, all, options, chosen) {
  select.replaceChildren(el("option", { value: "", textContent: all }), ...options.map(({ id, nome }) => el("option", { value: id, textContent: nome })));
  select.value = chosen;
  if (select.value === chosen) return;
  // A opção escolhida sumiu do período: continua escolhida, para os números não mudarem de sentido calados.
  select.append(el("option", { value: chosen, textContent: "Sem vendas neste período" }));
  select.value = chosen;
}

function overview(found, filters, panel) {
  fill($("panel-unit"), "Todas", found.filtro_unidades, filters.unidade);
  fill($("panel-seller"), "Todos", found.filtro_vendedores, filters.vendedor);
  const read = found.ultima_consulta_em ? `Última resposta do Bling: ${moment(found.ultima_consulta_em)}.` : "O Bling ainda não respondeu sobre nenhuma venda.";
  const none = !found.unidades.length;
  return [
    el("p", { className: "hint", textContent: `De ${moment(found.desde)} a ${moment(found.ate)}, pela data em que o Teseu soube da venda. ${read}` }),
    found.falta.length ? el("div", { className: "message" }, el("strong", { textContent: "O que falta nestes números" }), el("ul", {}, ...found.falta.map((textContent) => el("li", { textContent })))) : null,
    el("ul", { className: "tiles" }, ...found.indicadores.map(tile)),
    none ? el("p", { className: "empty", textContent: "Nenhuma venda acompanhada com estes filtros." }) : null,
    ...(none ? [] : [
      el("h3", { textContent: "Por unidade" }), table("Vendas por unidade", "Unidade", found.unidades, (unidade) => void panel.filter({ unidade })),
      el("h3", { textContent: "Por vendedor" }), table("Vendas por vendedor", "Vendedor", found.vendedores, (vendedor) => void panel.filter({ vendedor })),
    ]),
    el("details", {}, el("summary", { textContent: "O que este painel não mostra" }),
      el("dl", {}, ...Object.entries(found.sem_dados).flatMap(([name, why]) => [el("dt", { textContent: name }), el("dd", { textContent: why })]))),
  ];
}

export const STATES = { funcionando: "Funcionando", degradado: "Com problemas", indisponivel: "Parado", sem_movimento: "Sem movimento", desligado: "Desligado" };
const STATE_TONES = { funcionando: "on", degradado: "bad", indisponivel: "bad", sem_movimento: "wait", desligado: "wait" };
const seconds = (value) => `${number(value)} s`;

function healthPart(one) {
  const state = el("span", { className: "status-tag", textContent: STATES[one.estado] });
  state.dataset.tone = STATE_TONES[one.estado];
  const kinds = Object.entries(one.tipos_de_falha).map(([kind, times]) => `${kind}: ${number(times)}`);
  const lines = [
    one.ultima_vez_em ? `Último sinal: ${moment(one.ultima_vez_em)}` : null,
    one.total === null ? null : `${number(one.total)} no período, ${number(one.por_hora)} por hora`,
    one.esperando ? `${number(one.esperando)} esperando${one.esperando_desde ? `, desde ${moment(one.esperando_desde)}` : ""}` : null,
    one.falhas ? `${number(one.falhas)} com falha (${kinds.join("; ")})` : null,
    one.medidas ? `Metade terminou em até ${seconds(one.p50_segundos)}${one.p95_segundos === null ? "; poucas medidas para dizer os 5% mais lentos" : `, e 95% em até ${seconds(one.p95_segundos)}`} (${number(one.medidas)} medidas)` : null,
  ].filter(Boolean);
  return el("li", { className: "tile" }, el("h3", { textContent: one.nome }), state, el("p", { textContent: one.motivo }),
    lines.length ? el("ul", { className: "plain hint" }, ...lines.map((textContent) => el("li", { textContent }))) : null);
}

function health(found) {
  return [
    el("p", { className: "hint", textContent: `Situação em ${moment(found.agora)}. Os tempos são desta instalação, e não uma promessa de velocidade.` }),
    el("ul", { className: "tiles" }, ...found.partes.map(healthPart)),
  ];
}

// Cada parte e o que o servidor precisa permitir para ela. Uma parte nova entra aqui e no HTML.
const PARTS = {
  visao: { needs: "resultados", draw: overview, about: "As vendas do caixa que o Teseu acompanha. Não é o total de vendas da empresa." },
  saude: { needs: "auditoria", draw: health, about: "O que trabalha sozinho no Teseu, nas últimas 24 horas. Abrir esta tela não consulta o Bling." },
};

export function installPanelView(panel) {
  $("panel-refresh").addEventListener("click", () => void panel.refresh());
  $("panel-form").addEventListener("change", ({ target }) => void panel.filter({ [target.name]: target.value }));
  $("panel-form").addEventListener("submit", (event) => event.preventDefault());
  let allowed = [];
  for (const part of Object.keys(PARTS)) $(`panel-show-${part}`).addEventListener("click", () => void panel.start(part));

  return {
    allow(can) {
      allowed = Object.keys(PARTS).filter((part) => can.includes(PARTS[part].needs));
      for (const part of Object.keys(PARTS)) $(`panel-show-${part}`).hidden = !allowed.includes(part);
    },
    start: () => panel.start(allowed.includes(panel.state.part) ? panel.state.part : allowed[0]),
    forget() {
      $("panel-form").reset();
      for (const name of ["panel-unit", "panel-seller"]) $(name).replaceChildren();
      $("panel-report").replaceChildren();
    },
    render(state) {
      $("panel-loading").textContent = state.loading ? "Carregando…" : "";
      $("panel-error").textContent = state.error ?? "";
      $("panel-form").hidden = state.part !== "visao";
      $("panel-about").textContent = PARTS[state.part].about;
      for (const part of Object.keys(PARTS)) {
        if (part === state.part) $(`panel-show-${part}`).setAttribute("aria-current", "page");
        else $(`panel-show-${part}`).removeAttribute("aria-current");
      }
      // Um erro ao atualizar não pode deixar na tela números de outro filtro.
      if (state.error || !state.data) return $("panel-report").replaceChildren();
      if (!state.loading) $("panel-report").replaceChildren(...PARTS[state.part].draw(state.data, state.filters, panel).filter(Boolean));
    },
  };
}
