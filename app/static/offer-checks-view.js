// Desenha se as vendas são avaliadas e os números da avaliação.

import { REASONS } from "./offer-rules-view.js";
import { $, el, moment } from "./ui.js";

const MODES = {
  off: { name: "Desligada", tone: "", text: "Nenhuma venda é avaliada, e ninguém recebe sugestões." },
  shadow: { name: "Em silêncio", tone: "wait", text: "O Teseu decide e registra o que sugeriria. Ninguém é avisado." },
  live: { name: "Avisando", tone: "on", text: "Quem está na venda recebe a sugestão." },
};
const ASK = {
  off: "Desligar a avaliação? As sugestões que ainda não saíram são canceladas.",
  live: "Passar a avisar as pessoas? Confira antes, em silêncio, se as sugestões fazem sentido.",
};
// Como cada decisão terminou. O motivo vem do servidor; a frase, daqui.
export const OUTCOMES = {
  ...REASONS,
  sugerida: "sugerida",
  em_silencio: "sugeriria, mas estava em silêncio",
  pessoa_pausou: "a pessoa pausou as sugestões",
  ja_sugerida: "a venda já tinha recebido uma sugestão",
  nenhuma_regra: "nenhuma regra servia",
  sem_consulta_de_estoque: "a consulta de estoque não está disponível",
  desligada: "a avaliação foi desligada",
  avisos_desligados: "os avisos estão desligados neste servidor",
  atrasada: "o aviso do Bling chegou tarde demais",
  falha_na_consulta: "o Bling não respondeu",
  substituida: "a venda mudou antes de ser avaliada",
  venda_mudou: "a venda mudou durante a avaliação",
  regra_mudou: "a regra mudou durante a avaliação",
  regras_mudaram: "as regras da empresa mudaram durante a avaliação",
  modo_mudou: "o modo das sugestões mudou durante a avaliação",
  antes_do_modo: "o aviso chegou antes do modo atual das sugestões",
  estoque_mudou: "os depósitos da unidade mudaram durante a avaliação",
  estoque_antigo: "a consulta de estoque ficou antiga",
  destino_mudou: "a pessoa ou o computador mudou durante a avaliação",
  no_connection: "a empresa não estava conectada ao Bling",
  old_connection: "o aviso era de uma conexão anterior",
  unknown_store: "a loja não está ligada a uma unidade",
  unknown_person: "o vendedor não está ligado a uma pessoa",
  confirm_again: "um vínculo precisa ser confirmado de novo",
  many_people: "vendedor e operador eram pessoas diferentes",
  out_of_unit: "a pessoa não atua naquela unidade",
  no_computer: "a pessoa não estava em um computador autorizado",
  many_computers: "a pessoa estava em mais de um computador",
};
const STEPS = {
  aviso_ate_leitura: "Do aviso do Bling até a venda lida",
  leitura_ate_decisao: "Da venda lida até a decisão",
  aviso_ate_decisao: "Da mudança na venda até a decisão",
  idade_do_estoque: "Idade do estoque ao decidir",
};

const seconds = (value) => (value === null ? "poucas medidas" : `${value.toLocaleString("pt-BR", { maximumFractionDigits: 1 })} s`);
const byCount = (counts) => Object.entries(counts).sort(([one, a], [other, b]) => b - a || one.localeCompare(other));

function counted(title, counts) {
  return [
    el("h4", { textContent: title }),
    el("ul", { className: "counts" }, ...byCount(counts).map(([reason, count]) => el("li", {}, el("strong", { textContent: count.toLocaleString("pt-BR") }), ` ${OUTCOMES[reason] ?? reason}`))),
  ];
}

function times(steps) {
  const measured = Object.entries(steps).filter(([, { medidas }]) => medidas);
  if (!measured.length) return [];
  const heads = ["Passo", "Medidas", "Metade em até", "95% em até", "99% em até", "Pior"];
  return [
    el("h4", { textContent: "Tempos" }),
    el("div", { className: "table", role: "region", ariaLabel: "Tempos da avaliação", tabIndex: 0 }, el("table", {},
      el("thead", {}, el("tr", {}, ...heads.map((textContent) => el("th", { scope: "col", textContent })))),
      el("tbody", {}, ...measured.map(([step, one]) => el("tr", {},
        el("th", { scope: "row", textContent: STEPS[step] ?? step }),
        ...[String(one.medidas), seconds(one.p50), seconds(one.p95), seconds(one.p99), seconds(one.maximo)].map((textContent) => el("td", { textContent }))))))),
  ];
}

function numbers(report) {
  if (!report.avaliadas) return [el("p", { className: "empty", textContent: "Nenhuma venda foi avaliada neste período." })];
  return [
    el("p", { textContent: `${report.avaliadas.toLocaleString("pt-BR")} avaliações, ${report.esperando} ainda em andamento, e ${report.consultas_de_estoque.toLocaleString("pt-BR")} consultas de estoque ao Bling. Nenhuma usa a IA.` }),
    report.incompleta ? el("p", { className: "warning", textContent: "Havia mais do que isto. Só as mais novas foram contadas." }) : null,
    ...counted("Como terminaram", report.resultados),
    ...(Object.keys(report.motivos_das_regras).length ? counted("Por que as regras não serviram", report.motivos_das_regras) : []),
    ...times(report.tempos),
  ].filter(Boolean);
}

export function installOfferChecksView(checks, { confirm = (text) => window.confirm(text) } = {}) {
  let owner = false;
  $("offer-days").addEventListener("change", ({ target }) => void checks.refresh(Number(target.value)));
  $("offer-checks-refresh").addEventListener("click", () => void checks.refresh());

  const choice = (mode, textContent, className) =>
    el("button", { type: "button", className, textContent, disabled: checks.state.loading, onclick: () => (!ASK[mode] || confirm(ASK[mode])) && void checks.change(mode) });

  return {
    allow: (can) => {
      owner = can.includes("regras");
      $("offer-checks-numbers").hidden = !can.includes("auditoria");
    },
    forget() {
      $("offer-mode").replaceChildren();
      $("offer-checks-report").replaceChildren();
      $("offer-days").value = "7";
    },
    render({ mode, report, loading, error }) {
      $("offer-checks-loading").textContent = loading ? "Carregando…" : "";
      $("offer-checks-error").textContent = error ?? "";
      if (!mode) return;
      const { name, tone, text } = MODES[mode.modo];
      const tag = el("span", { className: "status-tag", textContent: name });
      tag.dataset.tone = tone;
      $("offer-mode").replaceChildren(...[
        el("p", {}, tag, mode.desde ? ` desde ${moment(mode.desde)}` : ""),
        el("p", { textContent: text }),
        mode.modo === "live" && !mode.avisos_liberados ? el("p", { className: "warning", textContent: "Os avisos estão desligados neste servidor: por enquanto, ninguém recebe nada." }) : null,
        owner ? el("div", { className: "actions" },
          mode.modo === "shadow" ? null : choice("shadow", "Avaliar em silêncio", ""),
          mode.modo !== "live" && mode.avisos_liberados ? choice("live", "Passar a avisar", "secondary") : null,
          mode.modo === "off" ? null : choice("off", "Desligar", "secondary")) : null,
      ].filter(Boolean));
      $("offer-checks-report").replaceChildren(...(report ? numbers(report) : []));
    },
  };
}
