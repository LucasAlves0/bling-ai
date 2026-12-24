// Desenha a entrada, a confirmação do e-mail, a escolha da empresa, a confirmação da senha e o menu da conta.

import { factorPanel, installFactorView } from "./factor-view.js";
import { installOwnView, ownPanel } from "./own-view.js";
import { $, ROLES, busy, el, hold, release } from "./ui.js";

const DELIVERIES = {
  none: "Peça o link, abra a mensagem que chegar e confirme. Isto é feito uma vez só.",
  waiting: "Pedido registrado. A mensagem sai em instantes.",
  sent: "A mensagem foi enviada. Abra o link recebido e, se ela não chegar, confira a caixa de spam.",
  failed: "A mensagem não pôde ser enviada. Peça outro link; se continuar assim, avise quem administra a empresa.",
  unknown: "Não sabemos se a mensagem foi enviada. Se ela não chegar, peça outro link.",
};
const LINK_OPEN = "Você abriu o link recebido. Falta só confirmar que este endereço é seu.";

const PANELS = [
  "checking", "unavailable", "sign-in", "email-proof", "second-factor", "enrollment", "recovery-codes", "company",
  "security", "new-password", "own-sessions", "own-email", "use-email", "leaving", "blocked", "sales", "team",
];
const INCOMPLETE = new Set(["email", "second_factor", "enrollment"]);

function places(units) {
  if (!units.length) return "";
  return `${units.length === 1 ? "Sua unidade" : "Suas unidades"}: ${units.join(", ")}`;
}

// Quem não consulta pedidos aqui, mas administra, começa pela equipe.
function areaOf({ step, can, area }) {
  if (step !== "ready") return null;
  if (!can.includes("pessoas")) return "sales";
  return can.includes("pedidos") ? area : "team";
}

function panelFor(state) {
  if (state.step === "signed_out") return "sign-in";
  if (state.step === "email") return "email-proof";
  const protection = ownPanel(state) ?? factorPanel(state);
  if (protection) return protection;
  if (state.step === "company" || (state.step === "ready" && state.switching)) return "company";
  if (areaOf(state) === "team") return "team";
  if (state.step === "ready") return state.can.includes("pedidos") ? "sales" : "blocked";
  return state.step;
}

function clearPassword(form) {
  const { senha, mostrar, codigo } = form.elements;
  senha.value = "";
  if (codigo) codigo.value = "";
  senha.type = "password";
  mostrar.checked = false;
}

export function installAuthView(auth) {
  let shown = null;
  let wait = 0;
  let listed = "";

  function show(state) {
    const panel = panelFor(state);
    for (const id of PANELS) $(id).hidden = id !== panel;
    $("areas").hidden = !["sales", "team"].includes(panel) || !state.can.includes("pessoas") || !state.can.includes("pedidos");
    for (const area of ["sales", "team"]) {
      if (area === panel) $(`area-${area}`).setAttribute("aria-current", "page");
      else $(`area-${area}`).removeAttribute("aria-current");
    }
    $("connection").hidden = panel !== "sales" || !state.can.includes("bling");
    if (panel === shown) return;
    if (shown === "sign-in") clearPassword($("sign-in"));
    const first = shown === null || shown === "checking";
    shown = panel;
    // Quem usa teclado ou leitor de tela precisa saber que a tela mudou.
    if (panel === "sign-in") $(first ? "email" : "sign-in-title").focus();
    else if (panel === "second-factor") $("factor-code").focus();
    else if (!first) $(`${panel}-title`)?.focus();
  }

  function renderAccount({ step, person, company, companies, units, busy: working }) {
    const inside = person !== null && step !== "leaving";
    $("account").hidden = !inside;
    if (!inside) {
      $("account").open = false;
      return;
    }
    const incomplete = INCOMPLETE.has(step);
    $("open-security").hidden = step !== "ready";
    $("account-name").textContent = person.name ?? person.email;
    $("account-company").textContent = incomplete
      ? "Entrada incompleta"
      : (company?.nome ?? (companies.length ? "Escolha a empresa" : "Sem empresa"));
    $("leave-everywhere").hidden = incomplete; // o servidor só aceita de quem terminou de entrar
    $("account-email").textContent = person.email;
    $("account-role").textContent = company ? ROLES[company.perfil] : "";
    $("account-units").textContent = places(units);
    $("switch-company").hidden = !company || companies.length < 2;
    for (const id of ["switch-company", "open-security", "leave", "leave-everywhere"]) $(id).disabled = Boolean(working);
  }

  // Só refaz a lista quando ela muda: a conferência automática tiraria o foco de quem está escolhendo.
  function listCompanies(companies, currentId) {
    const next = JSON.stringify([companies, currentId]);
    if (next === listed) return;
    listed = next;
    const focused = document.activeElement?.dataset.company;
    $("company-list").replaceChildren(...companies.map((item) => {
      const current = item.id === currentId;
      const button = el("button", {
        type: "button",
        className: "secondary choice-button",
        disabled: current,
        onclick: () => auth.chooseCompany(item.id),
      },
        el("strong", { textContent: item.nome }),
        el("span", { textContent: current ? `${ROLES[item.perfil]} · empresa atual` : ROLES[item.perfil] }));
      button.dataset.company = item.id;
      return el("li", {}, button);
    }));
    if (focused) [...$("company-list").querySelectorAll("button")].find((node) => node.dataset.company === focused)?.focus();
  }

  function renderCompanies({ companies, company, switching, busy: working, error }) {
    $("company-title").textContent = companies.length ? "Escolha a empresa" : "Sua conta ainda não está em uma empresa";
    $("company-none").hidden = companies.length > 0;
    listCompanies(companies, company?.id);
    // Sem desativar os botões: um botão desativado perde o foco. Um segundo clique é ignorado por auth.
    $("company-list").setAttribute("aria-busy", String(Boolean(working)));
    $("company-error").textContent = error ?? "";
    $("company-back").hidden = !switching;
  }

  function renderEmail(state) {
    const { step, person, delivery, hasLink, busy: working, error } = state;
    if (step !== "email") return;
    $("email-proof-address").textContent = person.email;
    $("email-proof-text").textContent = hasLink ? LINK_OPEN : DELIVERIES[delivery ?? "none"];
    $("email-proof-error").textContent = working ? "" : (error ?? "");
    $("email-proof-use").hidden = !hasLink;
    $("email-proof-send").className = hasLink ? "secondary" : "";
    $("email-proof-send").dataset.label = delivery || hasLink ? "Enviar outro link" : "Enviar o link";
    renderButton($("email-proof-use"), working === "confirming_email", "Confirmando…", { wait: 0 });
    renderButton($("email-proof-send"), working === "requesting_link", "Pedindo…", state);
  }

  function renderConfirming({ confirming, factor, busy: working, error }) {
    const dialog = $("confirm");
    $("confirm-code-row").hidden = !factor?.ativo;
    $("confirm-code").disabled = !factor?.ativo; // um campo escondido e obrigatório travaria o envio
    if (confirming && !dialog.open) {
      $("confirm-text").textContent = confirming.message;
      dialog.showModal();
      $("confirm-form").elements.senha.focus();
    }
    if (!confirming && dialog.open) dialog.close();
    if (!confirming) clearPassword($("confirm-form"));
    $("confirm-error").textContent = confirming && !working ? (error ?? "") : "";
  }

  // O botão de enviar mostra o andamento e a espera pedida pelo servidor.
  function renderButton(button, working, label, state) {
    if (working) return busy(button, label);
    if (state.wait && state.wait !== wait) return hold(button, state.wait);
    if (!state.wait) release(button);
  }

  function render(state) {
    renderAccount(state);
    renderCompanies(state);
    renderConfirming(state);
    renderEmail(state);
    renderFactor(state);
    renderOwn(state);
    $("notice").textContent = state.unconfirmed
      ? "Não foi possível confirmar sua sessão agora. Se continuar assim, os dados sairão da tela."
      : (state.notice ?? "");
    $("sign-in-error").textContent = state.step === "signed_out" ? (state.error ?? "") : "";
    $("sign-in").setAttribute("aria-busy", String(state.busy === "entering"));
    renderButton($("enter"), state.busy === "entering", "Entrando…", state);
    renderButton($("confirm-send"), state.busy === "confirming", "Confirmando…", state);
    wait = state.busy ? 0 : state.wait;
    $("unavailable-text").textContent = state.step === "unavailable" ? (state.error ?? "") : "";
    $("blocked-text").textContent = state.obstacle ?? "";
    $("blocked-units").textContent = places(state.units);
    $("leaving-text").textContent = state.error ?? "";
    $("leaving-title").textContent = state.error ? "Sua saída não foi confirmada" : "Saindo…";
    $("leaving-options").hidden = !state.error;
    show(state);
  }

  // Aceita ou recusada, a senha sai do campo assim que o servidor responde.
  async function send(form, action) {
    const { senha } = form.elements;
    if (form.querySelector("[type=submit]").disabled || !senha.value) return;
    await action(senha.value, form.elements.codigo?.value.trim());
    clearPassword(form);
    if (auth.state.error) senha.focus();
  }

  const renderFactor = installFactorView(auth, renderButton);
  const renderOwn = installOwnView(auth, renderButton);

  $("sign-in").addEventListener("submit", (event) => {
    event.preventDefault();
    void send(event.target, (senha) => auth.signIn($("email").value, senha));
  });
  $("confirm-form").addEventListener("submit", (event) => {
    event.preventDefault();
    void send(event.target, auth.confirmPassword);
  });
  for (const form of [$("sign-in"), $("confirm-form")]) {
    form.elements.mostrar.addEventListener("change", ({ target }) => {
      form.elements.senha.type = target.checked ? "text" : "password";
    });
  }
  $("email-proof-use").addEventListener("click", auth.confirmEmail);
  $("email-proof-send").addEventListener("click", auth.requestLink);
  $("confirm-cancel").addEventListener("click", auth.cancelConfirming);
  $("confirm").addEventListener("cancel", (event) => auth.state.busy && event.preventDefault());
  $("confirm").addEventListener("close", () => auth.state.confirming && auth.cancelConfirming());
  $("retry-session").addEventListener("click", auth.recheck);
  for (const area of ["sales", "team"]) $(`area-${area}`).addEventListener("click", () => auth.openArea(area));
  $("switch-company").addEventListener("click", () => {
    $("account").open = false;
    auth.switchCompany(true);
  });
  $("company-back").addEventListener("click", () => auth.switchCompany(false));
  for (const id of ["leave", "leave-again"]) $(id).addEventListener("click", auth.leave);
  $("leave-everywhere").addEventListener("click", auth.leaveEverywhere);
  $("stay").addEventListener("click", auth.recheck);
  // Escape ou um clique fora fecham o menu.
  document.addEventListener("keydown", ({ key }) => {
    if (key !== "Escape" || !$("account").open) return;
    $("account").open = false;
    $("account").querySelector("summary").focus();
  });
  document.addEventListener("click", ({ target }) => {
    if (!$("account").contains(target)) $("account").open = false;
  });
  // Nenhuma senha digitada fica na página guardada pelo navegador ao sair dela.
  window.addEventListener("pagehide", () => {
    clearPassword($("sign-in"));
    clearPassword($("confirm-form"));
    auth.suspend();
  });
  window.addEventListener("pageshow", ({ persisted }) => persisted && void auth.recheck());
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && auth.state.person) void auth.check();
  });

  return render;
}
