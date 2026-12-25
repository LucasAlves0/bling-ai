// Desenha os resultados das sugestões. Toda conta diz sobre quantas é, e nenhuma diz que a sugestão causou a venda.

import { $, el, moment } from "./ui.js";

// As chaves são as de app/offers/results.py, e um teste confere que nenhuma falta.
export const ENDINGS = {
  incluida_depois: "finalizada com a peça, incluída depois da sugestão",
  incluida_e_retirada: "finalizada sem a peça: ela entrou e saiu",
  nao_incluida: "finalizada sem a peça",
  ja_estava: "a peça já estava na venda antes de a pessoa ver a sugestão",
  momento_desconhecido: "finalizada com a peça, sem saber quando ela entrou",
  outro_vendedor: "finalizada por outra pessoa",
  em_andamento: "ainda aberta",
  cancelada: "cancelada ou excluída",
  mudou_de_unidade: "passou para outra unidade, que responde por ela",
  inconclusiva: "sem confirmação do Bling",
};
export const ANSWERS = { ja_ofereci: "Já ofereci", dispensada: "Dispensada", incompativel: "Incompatível" };
const FOR_A_RATE = 20; // com menos, uma venda a mais mudaria muito o percentual

const number = (value) => value.toLocaleString("pt-BR");
const share = ({ incluidas_depois: some, comparaveis: all }) =>
  `${number(some)} de ${number(all)}${all >= FOR_A_RATE ? ` (${(some / all).toLocaleString("pt-BR", { style: "percent" })})` : ""}`;

const counts = (title, entries) => !entries.some(([count]) => count) ? [] : [
  el("h4", { textContent: title }),
  el("ul", { className: "counts" }, ...entries.filter(([count]) => count).map(([count, text]) => el("li", {}, el("strong", { textContent: number(count) }), ` ${text}`))),
];

function table(label, heads, rows) {
  return el("div", { className: "table", role: "region", ariaLabel: label, tabIndex: 0 }, el("table", {},
    el("thead", {}, el("tr", {}, ...heads.map((textContent) => el("th", { scope: "col", textContent })))),
    el("tbody", {}, ...rows.map(([first, ...others]) => el("tr", {}, el("th", { scope: "row", textContent: first }), ...others.map((textContent) => el("td", { textContent })))))));
}

function drawTotals({ totais: totals, oportunidades: chances, em_silencio: silent, incompleto: cut }) {
  if (!totals.emitidas) {
    const text = silent ? "Nenhuma sugestão foi mostrada neste período. As decididas em silêncio não contam aqui." : "Nenhuma sugestão neste período.";
    return [el("p", { className: "empty", textContent: text })];
  }
  const seen = `entre as vistas (${number(totals.vistas)})`;
  return [
    !totals.comparaveis ? el("p", { textContent: "Ainda não há venda finalizada para comparar." }) : el("p", {}, "A peça sugerida entrou depois da sugestão e ficou em ", el("strong", { textContent: share(totals) }), " vendas finalizadas."),
    el("p", { className: "hint", textContent: "Isto mostra o que aconteceu. Não prova que a sugestão foi a causa: a pessoa poderia levar a peça de qualquer jeito." }),
    cut ? el("p", { className: "warning", textContent: "Havia mais do que isto. Só as mais novas foram contadas." }) : null,
    ...counts("Até chegar à pessoa", [
      [chances, "vendas em que uma regra servia"],
      [totals.emitidas, "sugestões criadas"],
      [totals.entregues, "entregues na página"],
      [totals.recebidas_pelo_navegador, "recebidas como aviso do navegador"],
      [totals.vistas, "vistas"],
      [silent, "decididas em silêncio, fora destas contas"],
    ]),
    ...counts(`O que a equipe respondeu, ${seen}`, [
      ...Object.entries(ANSWERS).map(([key, text]) => [totals.respostas[key], text.toLowerCase()]),
      [totals.sem_resposta, "sem resposta"],
    ]),
    ...counts("Fora das contas de venda", [[totals.respondidas_sem_ver, "respondidas depois de a venda andar, sem ninguém ter visto antes"]]),
    ...counts(`Como as vendas terminaram, ${seen}`, Object.entries(ENDINGS).map(([key, text]) => [totals.vendas[key], text])),
  ];
}

function drawRules(rules) {
  if (!rules.length) return [];
  const heads = ["Regra", "Vistas", "Já ofereci", "Dispensadas", "Incompatíveis", "Finalizadas com a peça"];
  return [
    el("h4", { textContent: "Por regra" }),
    table("Resultados por regra", heads, rules.map(({ titulo, totais }) => [
      titulo, number(totais.vistas), ...Object.keys(ANSWERS).map((key) => number(totais.respostas[key])), share(totais),
    ])),
    rules.some(({ totais }) => totais.respostas.incompativel)
      ? el("p", { className: "warning", textContent: "Alguém disse que uma peça não servia. Reveja a regra: ela não muda sozinha." }) : null,
  ];
}

function drawHistory(entries) {
  if (!entries.length) return [];
  const said = ({ vista, respostas }) => respostas.map((key) => ANSWERS[key]).join(", depois ") || (vista ? "Vista, sem resposta" : "Não vista");
  return [
    el("h4", { textContent: "Mais recentes" }),
    table("Sugestões mais recentes", ["Quando", "Venda", "Unidade", "Pessoa", "Levou", "Sugerido", "Resposta", "Como terminou"], entries.map((one) => [
      moment(one.criada_em), one.venda ?? "sem número", one.unidade, one.pessoa, one.levou, one.sugerido, said(one), ENDINGS[one.desfecho] ?? one.desfecho,
    ])),
  ];
}

export function installOfferResultsView(results) {
  $("offer-results-days").addEventListener("change", ({ target }) => void results.refresh(Number(target.value)));
  $("offer-results-refresh").addEventListener("click", () => void results.refresh());

  return {
    forget() {
      $("offer-results-report").replaceChildren();
      $("offer-results-days").value = "30";
    },
    render({ results: found, loading, error }) {
      $("offer-results-loading").textContent = loading ? "Carregando…" : "";
      $("offer-results-error").textContent = error ?? "";
      if (!found) return;
      $("offer-results-report").replaceChildren(...[...drawTotals(found), ...drawRules(found.regras), ...drawHistory(found.historico)].filter(Boolean));
    },
  };
}
