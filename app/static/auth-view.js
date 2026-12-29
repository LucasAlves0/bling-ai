// Desenha a entrada, a confirmação do e-mail, a escolha da empresa, a confirmação da senha e o menu da conta.

import { factorPanel, installFactorView } from "./factor-view.js";
import { installOwnView, ownPanel } from "./own-view.js";
import { installSettingsView, settingsPanel } from "./settings-view.js";
import { showSidebar } from "./sidebar.js";
import { $, ROLES, busy, el, hold, initials, release } from "./ui.js";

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
  "use-email", "leaving", "blocked", "talks", "chat", "sales", "operations", "products", "knowledge", "offers", "panel", "team",
];
// As áreas da lateral e o que o servidor precisa permitir para cada uma: uma das citadas basta. Uma área nova entra aqui e no HTML.
// O chat de uma pergunta por vez fica para a instalação em que o assistente com conversas não está ativado.
const AREAS = { talks: "conversas", chat: "pedidos", sales: "pedidos", operations: "operacoes", products: "estoque", knowledge: "base", offers: "sugestoes curadoria auditoria", panel: "resultados auditoria assistente", team: "pessoas" };
// O título da aba, sem dizer quem está dentro.
const NAMES = { talks: "Conversas", chat: "Chat", sales: "Vendas", operations: "Operações", products: "Produtos", knowledge: "Base técnica", offers: "Sugestões", panel: "Painel", team: "Administração" };
const INCOMPLETE = new Set(["email", "second_factor", "enrollment"]);

function places(units) {
  if (!units.length) return "";
  return `${units.length === 1 ? "Sua unidade" : "Suas unidades"}: ${units.join(", ")}`;
}

export const opens = (name, can) => !(name === "chat" && can.includes(AREAS.talks)) && AREAS[name].split(" ").some((one) => can.includes(one));

// Quem não consulta pedidos aqui, mas administra, começa pela equipe.
export function areaOf({ can, area }) {
  const allowed = Object.keys(AREAS).filter((name) => opens(name, can));
  return allowed.includes(area) ? area : allowed[0];
}

function panelFor(state) {
  if (state.step === "signed_out") return "sign-in";
  if (state.step === "email") return "email-proof";
  const protection = ownPanel(state) ?? factorPanel(state);
  if (protection) return protection;
  if (state.step === "company" || (state.step === "ready" && state.switching)) return "company";
  if (state.step === "ready") return areaOf(state) ?? "blocked";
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
    showShell(state, panel);
    if (panel === shown) return;
    document.title = NAMES[panel] ? `${NAMES[panel]} · Teseu` : "Teseu";
    if (shown === "sign-in") {
      clearPassword($("sign-in"));
      $("email").value = ""; // quem usar este computador depois não precisa saber quem entrou
    }
    const first = shown === null || shown === "checking";
    shown = panel;
    // Quem usa teclado ou leitor de tela precisa saber que a tela mudou.
    if (panel === "sign-in") $(first ? "email" : "sign-in-title").focus();
    else if (panel === "second-factor") $("factor-code").focus();
    else if (!first) $(`${panel}-title`)?.focus();
  }

  // A moldura da aplicação só existe para quem terminou de entrar. Antes disso, o menu da conta fica no topo.
  function showShell({ step, can, codes }, panel) {
    const inside = step === "ready";
    showSidebar(inside);
    const home = $(inside ? "sidebar-account" : "top-account");
    if ($("account").parentElement !== home) home.append($("account"));
    $("where").hidden = !inside;
    // Os códigos de emergência aparecem uma vez só: nada convida a sair dali antes de guardá-los.
    $("areas").hidden = Boolean(codes) || !Object.keys(AREAS).some((name) => opens(name, can));
    $("new-question").hidden = Boolean(codes) || !["talks", "chat"].some((name) => opens(name, can));
    for (const area of Object.keys(AREAS)) {
      $(`area-${area}`).hidden = !opens(area, can);
      if (area === panel) $(`area-${area}`).setAttribute("aria-current", "page");
      else $(`area-${area}`).removeAttribute("aria-current");
    }
    const working = inside && panel !== "settings";
    $("connection").hidden = !working || !can.includes("bling");
    $("connection-help").hidden = !working || !$("connection-help").textContent;
  }

  function renderAccount({ step, person, company, companies, units, busy: working }) {
    const inside = person !== null && step !== "leaving";
    $("account").hidden = !inside;
    if (!inside) {
      $("account").open = false;
      // Escondido não basta: o texto continuaria no computador para a próxima pessoa.
      for (const id of ["name", "initials", "role", "company", "email", "units"]) $(`account-${id}`).textContent = "";
      $("chat-title").textContent = "Olá!";
      return;
    }
    const incomplete = INCOMPLETE.has(step);
    for (const id of ["open-profile", "open-settings"]) $(id).hidden = step !== "ready";
    $("account-name").textContent = person.name ?? person.email;
    $("account-initials").textContent = initials(person.name ?? person.email);
    $("account-role").textContent = incomplete
      ? "Entrada incompleta"
      : (ROLES[company?.perfil] ?? (companies.length ? "Escolha a empresa" : "Sem empresa"));
    $("account-company").textContent = company?.nome ?? "";
    const [first] = (person.name ?? "").trim().split(/\s+/);
    $("chat-title").textContent = first ? `Olá, ${first}!` : "Olá!";
    $("leave-everywhere").hidden = incomplete; // o servidor só aceita de quem terminou de entrar
    $("account-email").textContent = person.email;
    $("account-units").textContent = places(units) || (["owner", "admin"].includes(company?.perfil) ? "Todas as unidades" : "");
    $("switch-company").hidden = !company || companies.length < 2;
    for (const id of ["open-profile", "open-settings", "switch-company", "leave", "leave-everywhere"]) $(id).disabled = Boolean(working);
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

  // Enquanto não se sabe quem está aqui, o tema não muda. O controle do topo é só de quem não entrou.
  function renderTheme({ step, preferences, trying }) {
    const settled = !["checking", "unavailable", "leaving"].includes(step);
    if (settled) window.teseuTheme?.follow(trying?.tema ?? preferences?.tema ?? null);
    $("theme").hidden = !window.teseuTheme || !settled || preferences !== null;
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
    renderTheme(state);
    $("notice").textContent = state.unconfirmed
      ? "Não foi possível confirmar sua sessão agora. Se continuar assim, os dados sairão da tela."
      : ((!settingsPanel(state) && state.notice) || ""); // com a janela aberta, o aviso aparece nela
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
    // Depois da página: a janela abre por cima dela, e o foco fica na janela.
    renderSettings(state);
    renderOwn(state);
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
  const renderSettings = installSettingsView(auth, renderButton);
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
  for (const area of Object.keys(AREAS)) $(`area-${area}`).addEventListener("click", () => auth.openArea(area));
  $("switch-company").addEventListener("click", () => auth.switchCompany(true));
  $("company-back").addEventListener("click", () => auth.switchCompany(false));
  for (const id of ["leave", "leave-again"]) $(id).addEventListener("click", auth.leave);
  $("leave-everywhere").addEventListener("click", auth.leaveEverywhere);
  $("stay").addEventListener("click", auth.recheck);
  // Nenhuma senha digitada fica na página guardada pelo navegador ao sair dela.
  window.addEventListener("pagehide", () => {
    clearPassword($("sign-in"));
    clearPassword($("confirm-form"));
    auth.suspend();
  });
  window.addEventListener("pageshow", ({ persisted }) => persisted && void auth.recheck());
  // A rede voltou: só confere a sessão. O que falhou é repetido pela pessoa.
  window.addEventListener("online", () => (auth.state.person || auth.state.step === "unavailable") && void auth.check());
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible" && auth.state.person) void auth.check();
  });

  return render;
}
