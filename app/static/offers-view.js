// Desenha a caixa de sugestões, o aviso no topo da página e os avisos do navegador.

import { BLOCKED } from "./browser-notices.js";
import { $, el } from "./ui.js";

const amount = (value) => Number(value).toLocaleString("pt-BR", { maximumFractionDigits: 4 });
const named = ({ descricao, codigo }) => (codigo ? `${descricao} (código ${codigo})` : descricao);
const saleName = ({ venda }) => (venda ? `Venda ${venda}` : "Venda em andamento");

function left(until, now) {
  const minutes = Math.ceil((Date.parse(until) - now) / 60000);
  return minutes <= 1 ? "Vale por menos de 1 minuto" : `Vale por ${minutes} minutos`;
}

export function installOffersView(offers, { open }) {
  let drawn = null;
  let announced = "";

  function card(offer) {
    const until = el("p", { className: "hint", textContent: left(offer.vence_em, offers.now()) });
    until.dataset.until = offer.vence_em;
    return el("li", { className: "card" },
      el("h3", { textContent: saleName(offer) }),
      el("p", {}, "Está levando ", el("strong", { textContent: named(offer.levou) }), "."),
      el("p", {}, "Ofereça também ", el("strong", { textContent: named(offer.sugerido) }), "."),
      offer.observacao ? el("p", { textContent: offer.observacao }) : null,
      el("p", { className: "hint", textContent: `${offer.unidade} · havia ${amount(offer.disponivel)} em estoque ao sugerir` }),
      until,
      answers(offer));
  }

  // Quem responde é a pessoa: a página nunca supõe que a peça foi oferecida.
  function answers(offer) {
    const button = (answer, textContent, className) => {
      const made = el("button", { type: "button", className, textContent, onclick: () => void offers.answer(offer.id, answer) });
      made.setAttribute("aria-label", `${textContent}: ${offer.sugerido.descricao}, ${saleName(offer).toLowerCase()}`);
      return made;
    };
    return el("div", { className: "actions" },
      offer.oferecida ? null : button("ja_ofereci", "Já ofereci", ""),
      button("dispensada", offer.oferecida ? "Não quis" : "Dispensar", "secondary"),
      button("incompativel", "Incompatível", "secondary"));
  }

  const recent = (offer) => el("li", { className: "card" },
    el("p", {}, `${saleName(offer)}: `, el("strong", { textContent: named(offer.sugerido) }), ` para quem levou ${named(offer.levou)}.`),
    offer.oferecida ? el("p", { className: "hint", textContent: "Você disse que ofereceu." }) : null,
    answers(offer));

  // Por que não há nada, se há um motivo. O que a pessoa pode resolver vem primeiro.
  function reason({ modo, avisos_liberados: allowed, computador_autorizado: authorized, pausada: paused }) {
    if (modo !== "live") return modo === "shadow" ? "As sugestões ainda estão em teste, sem avisar ninguém." : "As sugestões estão desligadas nesta empresa.";
    if (!allowed) return "As sugestões estão desligadas neste servidor.";
    if (!authorized) return "Este computador não está autorizado para você. Peça a autorização em Configurações: as sugestões só chegam a um computador autorizado.";
    if (paused) return "Você pausou as sugestões. Nada chega até você retomar.";
    return "Nenhuma sugestão agora. Quando uma venda sua tiver uma, ela aparece aqui.";
  }

  function drawNotices({ view, notices, busy }) {
    const button = $("offers-notices-change");
    $("offers-notices").hidden = view?.modo !== "live";
    $("offers-notices-text").textContent = BLOCKED[notices] ?? (notices === "on"
      ? "Ligados neste computador. O aviso só diz que há uma sugestão: os detalhes ficam nesta página."
      : "Desligados neste computador. Ligue para ser avisado com o Teseu em outra aba ou minimizado.");
    button.hidden = !["on", "off"].includes(notices);
    button.textContent = notices === "on" ? "Desligar avisos" : "Ligar avisos";
    button.disabled = busy;
  }

  $("offers-pause").addEventListener("click", () => void offers.pause(!offers.state.view.pausada));
  $("offers-notices-change").addEventListener("click", () => void (offers.state.notices === "on" ? offers.stopNotices() : offers.allowNotices()));
  $("offers-alert-open").addEventListener("click", open);

  return {
    forget() {
      drawn = null;
      announced = "";
      $("offers-inbox-list").replaceChildren();
      $("offers-recent-list").replaceChildren();
    },
    render(state, showing) {
      const { view, busy, error, lost } = state;
      const valid = offers.valid();
      const fresh = offers.fresh();
      const count = $("area-offers-count");
      count.textContent = fresh.length || "";
      count.hidden = !fresh.length;
      $("area-offers").setAttribute("aria-label", fresh.length ? `Sugestões, ${fresh.length} ${fresh.length === 1 ? "nova" : "novas"}` : "Sugestões");

      // O aviso no topo só aparece fora da área, e o leitor de tela o ouve uma vez por novidade.
      const text = fresh.length && !showing ? (fresh.length === 1 ? `${saleName(fresh[0])} tem uma sugestão.` : `Há ${fresh.length} sugestões para as suas vendas.`) : "";
      $("offers-alert").hidden = !text;
      if (text !== announced) {
        announced = text;
        $("offers-alert-text").textContent = text;
      }

      $("offers-inbox-error").textContent = error ?? (lost ? "O Teseu não está respondendo. As sugestões podem estar atrasadas." : "");
      $("offers-pause").hidden = view?.modo !== "live";
      if (!view) return;
      $("offers-pause").textContent = view.pausada ? "Retomar sugestões" : "Pausar sugestões";
      $("offers-pause").disabled = busy;
      drawNotices(state);
      $("offers-recent").hidden = !view.recentes.length;
      const next = JSON.stringify([valid, view.recentes, reason(view)]);
      if (next !== drawn) {
        drawn = next;
        $("offers-inbox-list").replaceChildren(valid.length
          ? el("ul", { className: "stack plain" }, ...valid.map(card))
          : el("p", { className: "empty", textContent: reason(view) }));
        $("offers-recent-list").replaceChildren(el("ul", { className: "stack plain" }, ...view.recentes.map(recent)));
      }
      for (const button of document.querySelectorAll("#offers-inbox-list button, #offers-recent-list button")) button.disabled = busy;
      for (const node of $("offers-inbox-list").querySelectorAll("[data-until]")) node.textContent = left(node.dataset.until, offers.now());
    },
  };
}
