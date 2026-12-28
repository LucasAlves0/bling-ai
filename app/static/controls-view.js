// O que pode ser desligado na empresa, e a contagem da trilha. Desligar pede uma confirmação que diz o que para.

import { ACTIONS } from "./team-view.js";
import { el, missing, moment } from "./ui.js";

export const SWITCHES = {
  bling: { name: "Conexão com o Bling", path: "/auth/bling/disconnect", stops: "Ninguém consulta pedidos, produtos ou estoque. O que estava esperando o Bling é descartado, e as ligações de lojas e pessoas perdem o efeito.", back: "Em Administração, conectando de novo." },
  avisos: { name: "Avisos de venda do Bling", path: "/painel/controles/avisos/desligamento", stops: "As vendas novas deixam de chegar na hora. O Teseu passa a achá-las só pela conferência periódica.", back: "Por quem instala o Teseu, registrando a fonte de novo com outro segredo." },
  sugestoes: { name: "Sugestões de venda", path: "/sugestoes/modo", body: { modo: "off" }, stops: "Nenhuma venda é avaliada, e as sugestões que estavam na tela dos vendedores somem.", back: "Em Sugestões. As de antes não voltam." },
  assistente: { name: "Assistente e modelos", path: "/assistente/desligamento", stops: "As respostas que estão sendo escritas param. As conversas guardadas não são apagadas.", back: "Em Administração, na configuração do assistente." },
  alertas: { name: "Alertas da loja", path: "/painel/alertas/ligacao", body: { ligados: false }, stops: "Os alertas somem da tela de todos, e nenhum outro é criado.", back: "Na aba Alertas. Os de antes não voltam." },
};
export const ENDINGS = { signed_out: "a pessoa saiu", all_signed_out: "a pessoa saiu de todas", access_changed: "o acesso mudou", idle: "ficou parada" };

function row(control, panel) {
  const about = SWITCHES[control.id];
  const state = el("span", { className: "status-tag", textContent: control.ligado ? "Ligado" : "Desligado" });
  state.dataset.tone = control.ligado ? "on" : "wait";
  const off = el("button", { type: "button", className: "secondary", textContent: "Desligar" });
  off.setAttribute("aria-label", `Desligar: ${about.name}`);
  const actions = el("div", { className: "actions" });
  const idle = () => actions.replaceChildren(...(control.ligado && control.pode_desligar ? [off] : []));
  const explained = el("p", { textContent: control.ligado ? `Ao desligar: ${about.stops}` : `Para ligar: ${about.back}` });
  const question = el("p", { className: "message warning", role: "alert" });
  off.addEventListener("click", () => {
    question.textContent = `Desligar agora? ${about.stops}`;
    explained.hidden = true;  // a pergunta já diz o que para
    const yes = el("button", { type: "button", className: "danger", textContent: "Sim, desligar" });
    const no = el("button", { type: "button", className: "secondary", textContent: "Cancelar" });
    yes.addEventListener("click", () => {
      yes.disabled = true;
      void panel.send(about.path, about.body);
    });
    no.addEventListener("click", () => {
      question.textContent = "";
      explained.hidden = false;
      idle();
      off.focus();
    });
    actions.replaceChildren(yes, no);
    no.focus();
  });
  idle();
  return el("li", {}, el("div", {}, el("strong", { textContent: about.name }), state,
    explained, question), actions);
}

export function controls(found, _filters, panel) {
  const { sessoes, trilha } = found;
  const ended = Object.entries(sessoes.encerradas).map(([reason, times]) => `${times} porque ${ENDINGS[reason] ?? "outro motivo"}`);
  const heads = ["Ação", "Feitas", "Recusadas", "Falhas", "Última"];
  return [
    el("ul", { className: "rows" }, ...found.controles.map((one) => row(one, panel))),
    el("h3", { textContent: "Sessões nesta empresa" }),
    el("p", { textContent: `${sessoes.abertas} abertas, de ${sessoes.pessoas} pessoas. Encerradas em 24 horas: ${ended.join("; ") || "nenhuma"}.` }),
    el("p", { className: "hint", textContent: "Para encerrar as de alguém, abra Administração." }),
    el("h3", { textContent: `O que mudou em ${found.dias} dias` }),
    trilha.length
      ? el("div", { className: "table", tabIndex: 0, role: "region", ariaLabel: "Contagem da trilha" }, el("table", {},
        el("thead", {}, el("tr", {}, ...heads.map((textContent) => el("th", { scope: "col", textContent })))),
        el("tbody", {}, ...trilha.map((one) => el("tr", {},
          el("th", { scope: "row", textContent: ACTIONS[one.acao] ?? one.acao }),
          ...[one.feitas, one.recusadas, one.falhas, moment(one.ultima_em)].map((textContent) => el("td", { textContent })))))))
      : el("p", { className: "empty", textContent: "Nada mudou no período." }),
    missing(found.sem_dados),
  ];
}
