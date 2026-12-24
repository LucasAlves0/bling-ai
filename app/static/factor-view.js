// Desenha o segundo fator: o código ao entrar, o cadastro, os códigos de emergência e a segurança da conta.

import { passwordMistake } from "./link.js";
import { $, el } from "./ui.js";

const CODE = {
  app: { label: "Código do aplicativo autenticador", other: "Usar um código de emergência", mode: "numeric" },
  recovery: { label: "Código de emergência", other: "Usar o código do aplicativo", mode: "text" },
};

// O que a página lembra a quem já entrou. Vazio se estiver tudo certo.
export function reminder(factor) {
  if (!factor?.ativo) return "";
  if (!factor.codigos_guardados) {
    return "Você ainda não disse que guardou seus códigos de emergência. Se não os tiver, gere outros em Segurança da conta.";
  }
  if (factor.codigos_restantes > 2) return "";
  const left = { 0: "Seus códigos de emergência acabaram.", 1: "Resta 1 código de emergência." };
  return `${left[factor.codigos_restantes] ?? "Restam 2 códigos de emergência."} Gere outros em Segurança da conta.`;
}

export function factorPanel({ step, codes, securing, enrollment }) {
  if (step === "second_factor") return "second-factor";
  if (step === "enrollment") return "enrollment";
  if (codes && (step === "company" || step === "ready")) return "recovery-codes";
  if (step === "ready" && securing === "password") return "new-password";
  if (step === "ready" && securing === true) return enrollment ? "enrollment" : "security";
  return null;
}

export function installFactorView(auth, renderButton) {
  const { factor } = auth;
  let kind = "app";
  let drawn = null;
  let listed = null;
  let mistake = ""; // o que a própria página percebeu na senha nova

  function forgetPasswords() {
    mistake = "";
    $("new-password").reset();
  }

  function choose(next) {
    kind = next;
    const field = $("factor-code");
    field.value = "";
    field.inputMode = CODE[kind].mode;
    field.autocomplete = kind === "app" ? "one-time-code" : "off";
    $("factor-label").textContent = CODE[kind].label;
    $("factor-other").textContent = CODE[kind].other;
    $("factor-lost-row").hidden = kind === "app";
    $("factor-lost").checked = false;
  }

  // O QR é um traçado: a página não carrega nenhuma imagem.
  function draw(enrollment) {
    if (enrollment === drawn) return;
    drawn = enrollment;
    const { lado = 1, tracado = "" } = enrollment?.qr ?? {};
    $("enrollment-qr").setAttribute("viewBox", `0 0 ${lado} ${lado}`);
    $("enrollment-qr-path").setAttribute("d", tracado);
    $("enrollment-secret").textContent = enrollment?.chave.match(/.{1,4}/g).join(" ") ?? "";
    $("enrollment-manual").open = false;
    $("enrollment-code").value = "";
    if (enrollment) $("enrollment-code").focus();
  }

  function list(codes) {
    if (codes === listed) return;
    listed = codes;
    $("codes-list").replaceChildren(...(codes ?? []).map((code) => el("li", {}, el("code", { textContent: code }))));
    $("codes-saved").checked = false;
    $("codes-copied").textContent = "";
  }

  function render(state) {
    const { step, enrollment, codes, busy, error, factor: mine } = state;
    const shown = (panel) => (factorPanel(state) === panel && !busy ? (error ?? "") : "");
    if (step !== "second_factor" && ($("factor-code").value || kind !== "app")) choose("app");
    $("factor-error").textContent = shown("second-factor");
    renderButton($("factor-send"), busy === "presenting", "Confirmando…", state);

    const optional = step === "ready";
    $("enrollment-why").textContent = optional
      ? "Ao entrar, além da senha, você digita um código que só aparece no seu celular."
      : "Falta proteger a sua entrada: além da senha, você vai digitar um código que só aparece no seu celular.";
    $("enrollment-start").hidden = Boolean(enrollment);
    $("enrollment-key").hidden = !enrollment;
    $("enrollment-cancel").hidden = !optional;
    $("enrollment-error").textContent = shown("enrollment");
    draw(enrollment);
    renderButton($("enrollment-start"), busy === "starting_factor", "Gerando…", state);
    renderButton($("enrollment-send"), busy === "activating", "Ativando…", state);

    list(codes);
    $("codes-error").textContent = shown("recovery-codes");
    renderButton($("codes-done"), busy === "saving_codes", "Registrando…", state);

    $("security-state").textContent = mine?.ativo
      ? `A verificação em duas etapas está ativa. Códigos de emergência que restam: ${mine.codigos_restantes}.`
      : "A verificação em duas etapas não está ativa.";
    $("security-required").hidden = !mine?.obrigatorio;
    $("security-start").dataset.label = mine?.ativo ? "Trocar de aparelho" : "Ativar";
    $("security-codes").hidden = !mine?.ativo;
    $("security-remove").hidden = !mine?.ativo || mine.obrigatorio;
    $("security-error").textContent = shown("security");
    renderButton($("security-start"), busy === "starting_factor", "Gerando…", state);
    renderButton($("security-codes"), busy === "renewing_codes", "Gerando…", state);
    renderButton($("security-remove"), busy === "removing_factor", "Desativando…", state);
    $("next-code-row").hidden = !mine?.ativo;
    $("next-code").disabled = !mine?.ativo; // um campo escondido e obrigatório travaria o envio
    if (factorPanel(state) !== "new-password") forgetPasswords();
    $("new-password-error").textContent = shown("new-password") || mistake;
    renderButton($("new-password-send"), busy === "changing_password", "Trocando…", state);
    $("protection").textContent = step === "ready" && !codes ? reminder(mine) : "";
  }

  // O código sai do campo assim que o servidor responde, aceito ou não.
  function send(form, field, action) {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      if (form.querySelector("[type=submit]").disabled || !field.value.trim()) return;
      await action(field.value);
      field.value = "";
      if (auth.state.error) field.focus();
    });
  }

  async function changePassword(event) {
    event.preventDefault();
    if ($("new-password-send").disabled) return;
    const found = passwordMistake("next-password", "next-repeat");
    mistake = found?.[0] ?? "";
    $("new-password-error").textContent = mistake;
    if (found) return $(found[1]).focus();
    await factor.changePassword($("old-password").value, $("next-password").value, $("next-code").value.trim());
    // Aceitas ou não, as senhas saem dos campos.
    $("new-password").reset();
    if (auth.state.error) $("old-password").focus();
  }

  send($("second-factor"), $("factor-code"), (code) => factor.present(code, $("factor-lost").checked));
  send($("enrollment-form"), $("enrollment-code"), factor.activate);
  $("factor-other").addEventListener("click", () => {
    choose(kind === "app" ? "recovery" : "app");
    $("factor-code").focus();
  });
  $("enrollment-start").addEventListener("click", factor.start);
  $("enrollment-cancel").addEventListener("click", factor.cancelEnrollment);
  $("codes-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if ($("codes-saved").checked) void factor.codesSaved();
  });
  $("codes-copy").addEventListener("click", async () => {
    try {
      await window.navigator.clipboard.writeText(auth.state.codes.join("\n"));
      $("codes-copied").textContent = "Copiados. Cole em um lugar seguro e apague depois.";
    } catch {
      $("codes-copied").textContent = "O navegador não deixou copiar. Anote os códigos.";
    }
  });
  $("open-security").addEventListener("click", () => {
    $("account").open = false;
    factor.secure(true);
  });
  $("security-back").addEventListener("click", () => factor.secure(false));
  $("security-password").addEventListener("click", () => factor.secure("password"));
  $("new-password").addEventListener("submit", changePassword);
  $("new-password-cancel").addEventListener("click", () => factor.secure(true));
  window.addEventListener("pagehide", forgetPasswords);
  $("security-start").addEventListener("click", factor.start);
  $("security-codes").addEventListener("click", factor.renewCodes);
  $("security-remove").addEventListener("click", factor.remove);

  return render;
}
