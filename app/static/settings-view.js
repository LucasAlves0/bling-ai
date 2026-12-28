// A janela de configurações: categorias, preferências e perfil. As partes da segurança são desenhadas pelo
// factor-view.js e pelo own-view.js.

import { $, ROLES, initials } from "./ui.js";

// O que `state.securing` abre, e a categoria de cada parte.
const PARTS = {
  general: ["general", "general"],
  memory: ["memory", "memory"],
  profile: ["profile", "profile"],
  true: ["security", "security"],
  password: ["new-password", "security"],
  sessions: ["own-sessions", "security"],
  email: ["own-email", "security"],
};
const CATEGORIES = { general: "general", profile: "profile", security: true, memory: "memory" };
const OWN_STATUS = { general: "general-status", profile: "profile-status", memory: "memory-status" };

// O cadastro do segundo fator, os códigos de emergência e o link de um e-mail novo ocupam a página, e não a janela:
// um clique fora dela não pode descartá-los.
export function settingsPanel({ step, securing, codes, enrollment, hasNewEmail }) {
  if (step !== "ready" || !securing || codes || enrollment || hasNewEmail) return null;
  return PARTS[securing][0];
}

export function installSettingsView(auth, renderButton) {
  const { factor, profile } = auth;
  const dialog = $("settings");
  const themes = [...$("theme-cards").querySelectorAll("input")];
  let shown = null;
  let seen = ""; // o nome que estava na tela quando a pessoa começou a escrever

  function open(panel) {
    for (const [id] of Object.values(PARTS)) $(id).hidden = id !== panel;
    if (panel === shown) return;
    const first = shown === null;
    shown = panel;
    if (!panel) {
      if (dialog.open) dialog.close();
      return;
    }
    const category = PARTS[auth.state.securing][1];
    for (const name of Object.keys(CATEGORIES)) {
      if (name === category) $(`settings-${name}`).setAttribute("aria-current", "page");
      else $(`settings-${name}`).removeAttribute("aria-current");
    }
    if (!dialog.open) dialog.showModal();
    // Quem percorre o seletor pelo teclado continua nele: o foco só vai ao título quando algo foi aberto por um botão.
    const choosing = !first && document.activeElement === $("settings-area");
    $("settings-area").value = category;
    if (!choosing) $(`${panel}-title`).focus();
  }

  function renderGeneral({ preferences, trying, busy, error, notice }) {
    const now = { ...preferences, ...trying };
    for (const option of themes) option.checked = option.value === now.tema;
    $("enter-sends").checked = Boolean(now.enter_envia);
    $("enter-help").textContent = now.enter_envia
      ? "Use Shift + Enter para pular uma linha."
      : "O Enter pula uma linha. Para enviar, use o botão ao lado do campo.";
    const saving = busy === "saving_preferences";
    $("general-status").textContent = saving ? "Salvando…" : (shown === "general" && notice) || "";
    $("general-error").textContent = shown === "general" && !busy && error
      ? `${error} A escolha voltou à última que foi salva.`
      : "";
  }

  function renderProfile(state) {
    const { person, company, units, busy, error, notice } = state;
    const name = person?.name ?? "";
    const field = $("profile-name");
    // Um nome novo do servidor não apaga o que a pessoa está escrevendo.
    if (shown !== "profile" || field.value === seen) {
      field.value = name;
      seen = name;
    }
    $("profile-initials").textContent = initials(name);
    $("profile-current").textContent = name;
    $("profile-role").textContent = ROLES[company?.perfil] ?? "";
    $("profile-email").textContent = person?.email ?? "";
    $("profile-company").textContent = company?.nome ?? "";
    $("profile-units").textContent = units.join(", ") || (["owner", "admin"].includes(company?.perfil) ? "Todas" : "Nenhuma");
    const mistake = shown === "profile" && !busy ? (error ?? "") : "";
    $("profile-error").textContent = mistake;
    if (mistake) field.setAttribute("aria-invalid", "true");
    else field.removeAttribute("aria-invalid");
    $("profile-status").textContent = (shown === "profile" && !busy && notice) || "";
    renderButton($("profile-send"), busy === "saving_name", "Salvando…", shown === "profile" ? state : { wait: 0 });
  }

  function render(state) {
    open(settingsPanel(state));
    renderGeneral(state);
    renderProfile(state);
    $("settings-notice").textContent = shown && !OWN_STATUS[shown] ? (state.notice ?? "") : "";
  }

  async function rename(event) {
    event.preventDefault();
    const field = $("profile-name");
    if ($("profile-send").disabled) return;
    const saved = await profile.rename(field.value.trim(), seen);
    // Depois de uma recusa, o nome atual já está na tela: salvar de novo é uma decisão tomada com ele à vista.
    seen = auth.state.person?.name ?? "";
    if (saved) field.value = seen;
    else if (auth.state.error) field.focus();
  }

  async function prefer(choice) {
    await profile.prefer(choice);
    render(auth.state); // se nada pôde ser salvo agora, o controle volta ao que vale
  }

  // Uma mudança a caminho não é interrompida por um clique: a resposta dela precisa ter onde aparecer.
  const waiting = () => Boolean(auth.state.busy) && !auth.state.busy.startsWith("loading_");

  $("open-profile").addEventListener("click", () => factor.secure("profile"));
  $("open-settings").addEventListener("click", () => factor.secure("general"));
  for (const [name, part] of Object.entries(CATEGORIES)) {
    $(`settings-${name}`).addEventListener("click", () => waiting() || factor.secure(part));
  }
  $("settings-area").addEventListener("change", ({ target }) => {
    if (waiting()) target.value = PARTS[auth.state.securing][1];
    else factor.secure(CATEGORIES[target.value]);
  });
  $("settings-close").addEventListener("click", () => waiting() || factor.secure(false));
  dialog.addEventListener("cancel", (event) => event.target === dialog && waiting() && event.preventDefault());
  dialog.addEventListener("close", (event) => {
    if (event.target === dialog && settingsPanel(auth.state)) factor.secure(false);
  });
  for (const option of themes) option.addEventListener("change", () => void prefer({ tema: option.value }));
  $("enter-sends").addEventListener("change", ({ target }) => void prefer({ enter_envia: target.checked }));
  $("profile").addEventListener("submit", rename);
  $("profile-change-email").addEventListener("click", auth.own.openEmail);

  return render;
}
