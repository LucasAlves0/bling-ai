// Desenha as sessões abertas e a troca do e-mail, em Segurança da conta.

import { $, el, moment } from "./ui.js";

export function ownPanel({ step, securing, hasNewEmail, codes }) {
  if (step !== "ready" || codes) return null; // os códigos de emergência só aparecem uma vez: vêm primeiro
  if (hasNewEmail) return "use-email";
  return { sessions: "own-sessions", email: "own-email" }[securing] ?? null;
}

export function installOwnView(auth, renderButton) {
  const { own, factor } = auth;
  let listed = null;

  function sessionLine(item) {
    const name = item.esta ? "Este navegador" : (item.empresa ?? "Entrada incompleta");
    const place = item.esta && item.empresa ? `${item.empresa} · ` : "";
    const button = el("button", {
      type: "button",
      className: "secondary",
      textContent: "Encerrar",
      onclick: () => own.endSession(item.id),
    });
    button.setAttribute("aria-label", `Encerrar a sessão usada em ${moment(item.usada_em)}`);
    return el("li", {},
      el("div", {},
        el("strong", { textContent: name }),
        el("p", { textContent: `${place}Último uso em ${moment(item.usada_em)} · aberta em ${moment(item.aberta_em)}` })),
      item.esta ? null : button);
  }

  function render(state) {
    const { sessions, busy, error, person, pendingEmail } = state;
    const panel = ownPanel(state);
    const shown = (name) => (panel === name && !busy ? (error ?? "") : "");
    if (sessions !== listed) {
      listed = sessions;
      $("own-sessions-list").replaceChildren(...(sessions ?? []).map(sessionLine));
    }
    $("own-sessions-list").setAttribute("aria-busy", String(Boolean(busy)));
    $("own-sessions-text").textContent = sessions
      ? (sessions.length > 1 ? "Encerre as que você não reconhece e troque a sua senha." : "Só este navegador está conectado.")
      : (busy ? "Carregando…" : "");
    $("own-sessions-error").textContent = shown("own-sessions");

    $("own-email-current").textContent = person?.email ?? "";
    $("own-email-pending").hidden = !pendingEmail;
    $("own-email-address").textContent = pendingEmail ?? "";
    $("own-email-error").textContent = shown("own-email");
    // Enquanto a tela carrega, um clique seria ignorado sem explicação: o botão espera junto.
    const loading = busy === "loading_email";
    renderButton($("own-email-send"), loading || busy === "requesting_email", loading ? "Carregando…" : "Pedindo…", state);
    renderButton($("own-email-cancel"), busy === "cancelling_email", "Cancelando…", { wait: 0 });
    if (panel !== "own-email") $("own-email-new").value = "";

    $("use-email-current").textContent = person?.email ?? "";
    $("use-email-error").textContent = shown("use-email");
    renderButton($("use-email-send"), busy === "using_email", "Trocando…", { wait: 0 });
  }

  $("security-sessions").addEventListener("click", own.openSessions);
  $("security-email").addEventListener("click", own.openEmail);
  for (const id of ["own-sessions-back", "own-email-back"]) $(id).addEventListener("click", () => factor.secure(true));
  $("own-email").addEventListener("submit", (event) => {
    event.preventDefault();
    const email = $("own-email-new").value.trim();
    if (!$("own-email-send").disabled && email) void own.requestEmail(email);
  });
  $("own-email-cancel").addEventListener("click", own.cancelEmail);
  $("use-email-send").addEventListener("click", auth.useEmail);
  $("use-email-later").addEventListener("click", auth.dropNewEmail);

  return render;
}
