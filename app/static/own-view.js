// Desenha as sessões abertas e a troca do e-mail, em Configurações, Segurança.

import { settingsPanel } from "./settings-view.js";
import { $, el, moment, spaced } from "./ui.js";

// Os códigos de emergência só aparecem uma vez: vêm antes.
export const ownPanel = ({ step, hasNewEmail, codes }) => (step === "ready" && hasNewEmail && !codes ? "use-email" : null);

export function installOwnView(auth, renderButton) {
  const { own, factor } = auth;
  let listed = null;
  let ending = null; // a sessão que a pessoa pediu para encerrar e ainda não confirmou

  const nameOf = (item) => item.apelido ?? (item.esta ? "Este navegador" : (item.empresa ?? "Entrada incompleta"));

  function confirmEnding(item) {
    ending = item;
    $("end-session-text").textContent = `${nameOf(item)}, usada em ${moment(item.usada_em)}. Quem estiver nela precisa entrar de novo.`;
    $("end-session").showModal();
    $("end-session-cancel").focus();
  }

  // Quem escolheu um apelido o vê no campo; uma lista nova não apaga o que está sendo escrito.
  function renderLabel({ sessions, busy }) {
    const mine = sessions?.find((item) => item.esta);
    const field = $("label-name");
    $("label-row").hidden = !mine;
    if (field.dataset.saved === undefined || field.value === field.dataset.saved || !mine) field.value = mine?.apelido ?? "";
    field.dataset.saved = mine?.apelido ?? "";
    renderButton($("label-send"), busy === "naming_session", "Salvando…", { wait: 0 });
  }

  function sessionLine(item) {
    const name = nameOf(item);
    const place = item.empresa && item.empresa !== name ? `${item.empresa} · ` : "";
    const button = el("button", {
      type: "button",
      className: "secondary",
      textContent: "Encerrar",
      onclick: () => confirmEnding(item),
    });
    button.setAttribute("aria-label", `Encerrar ${name}, usada em ${moment(item.usada_em)}`);
    return el("li", {},
      el("div", {},
        el("strong", { textContent: name }),
        item.esta ? el("span", { className: "tag", textContent: "Sessão atual" }) : null,
        el("p", { textContent: `${place}Último uso em ${moment(item.usada_em)} · aberta em ${moment(item.aberta_em)}` })),
      item.esta ? null : button);
  }

  function renderComputer({ computer, busy }) {
    const { situacao, nome, conferencia, unidade, vale_ate: until } = computer ?? {};
    const unknown = situacao === "unknown";
    $("own-computer").hidden = !computer;
    $("own-computer-form").hidden = !unknown;
    $("own-computer-remove").hidden = !computer || unknown;
    $("own-computer-remove").dataset.label = situacao === "pending" ? "Cancelar o pedido" : "Retirar este computador";
    $("own-computer-text").textContent = {
      unknown: "Este computador não está autorizado para você.",
      pending: `Pedido de ${nome} em aberto. Mostre o número ${spaced(conferencia)} a quem administra a empresa.`,
      authorized: `${nome} está autorizado${unidade ? ` em ${unidade}` : ""} até ${until && moment(until)}.`,
    }[situacao] ?? "";
    renderButton($("own-computer-ask"), busy === "asking_computer", "Pedindo…", { wait: 0 });
    renderButton($("own-computer-remove"), busy === "leaving_computer", "Retirando…", { wait: 0 });
  }

  function render(state) {
    const { sessions, busy, error, person, pendingEmail } = state;
    const panel = ownPanel(state) ?? settingsPanel(state);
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
    renderLabel(state);
    renderComputer(state);
    renderButton($("end-session-send"), busy === "ending_session", "Encerrando…", { wait: 0 });
    if (panel !== "own-sessions" && $("end-session").open) $("end-session").close();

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
  $("label-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!$("label-send").disabled) void own.nameSession($("label-name").value.trim());
  });
  $("own-computer-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    if ($("own-computer-ask").disabled) return;
    await own.askComputer($("own-computer-name").value.trim());
    if (auth.state.computer?.situacao === "unknown") return;
    $("own-computer-name").value = "";
    $("own-computer-title").focus(); // o formulário que tinha o foco saiu da tela
  });
  $("own-computer-remove").addEventListener("click", async () => {
    await own.leaveComputer();
    if ($("own-computer-remove").hidden) $("own-computer-title").focus();
  });
  $("end-session-cancel").addEventListener("click", () => $("end-session").close());
  $("end-session-send").addEventListener("click", async () => {
    if (auth.state.busy) return;
    await own.endSession(ending.id);
    $("end-session").close();
    // O botão que abriu a pergunta saiu da lista com a sessão.
    if (settingsPanel(auth.state) === "own-sessions") $("own-sessions-title").focus();
  });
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
