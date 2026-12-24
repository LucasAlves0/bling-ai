// Redefinir a senha: sem um código no endereço, pede o link; com ele, escolhe a senha nova.

import { unreachable } from "./http.js";
import { UNSTABLE, isTemporary, passwordMistake, send, takeCode } from "./link.js";
import { installThemeControl } from "./theme-control.js";
import { $, busy, hold, release } from "./ui.js";

const SECTIONS = ["status", "request", "asked", "unavailable", "closed", "reset", "done"];
const LOOK_SECONDS = 20;
const SAVE_SECONDS = 60; // o banco desiste em 30; antes disso, a página não saberia o resultado
const AGAIN_SECONDS = 60; // o servidor ignora outro pedido no mesmo minuto
const UNKNOWN =
  "Não foi possível saber se a senha foi trocada. Tente entrar com a senha nova; se não der certo, tente de novo aqui.";

let code = "";
let opening = 0;

function show(id, focused = `${id}-title`) {
  for (const section of SECTIONS) $(section).hidden = section !== id;
  $(focused)?.focus();
}

function clear() {
  $("reset").reset();
  $("password").type = $("repeat").type = "password";
  explain("error", "");
}

function explain(place, message, field) {
  for (const id of ["password", "repeat", "factor", "address"]) $(id).removeAttribute("aria-invalid");
  $(place).textContent = message;
  if (!message) return;
  if (field) $(field).setAttribute("aria-invalid", "true");
  $(field ?? place).focus();
}

function askFactor(needed) {
  $("factor-row").hidden = !needed;
  $("factor").disabled = !needed; // um campo escondido e obrigatório travaria o envio
}

function close(message) {
  code = "";
  clear();
  $("closed-text").textContent = message;
  show("closed");
}

async function look() {
  const current = opening;
  const { status, data, detail, wait } = await send("/senha/consulta", { codigo: code }, LOOK_SECONDS);
  if (current !== opening) return;
  if (isTemporary(status)) {
    $("unavailable-text").textContent = status === 0 ? unreachable() : UNSTABLE;
    hold($("retry"), wait);
    return show("unavailable");
  }
  if (status !== 200) return close(detail || "Abra o link completo que você recebeu.");
  $("email").value = $("reset-account").textContent = data.email;
  askFactor(data.segundo_fator);
  show("reset");
}

function askForLink() {
  opening += 1;
  explain("request-error", "");
  show("request", "address");
}

function open() {
  opening += 1;
  code = takeCode();
  for (const id of ["save", "retry", "ask"]) release($(id));
  clear();
  if (!code) return askForLink();
  show("status");
  look();
}

async function request(event) {
  event.preventDefault();
  if ($("ask").disabled) return;
  const current = opening;
  explain("request-error", "");
  busy($("ask"), "Enviando…");
  const { status, detail, wait } = await send("/senha/recuperacao", { email: $("address").value }, LOOK_SECONDS);
  if (current !== opening) return release($("ask"));
  hold($("ask"), wait);
  if (status === 202) {
    hold($("ask-again"), AGAIN_SECONDS);
    show("asked");
  } else if (status === 422) {
    explain("request-error", "Confira o e-mail.", "address");
  } else {
    explain("request-error", status === 0 ? unreachable() : detail || UNSTABLE);
  }
}

async function save(event) {
  event.preventDefault();
  if ($("save").disabled) return;
  const mistake = passwordMistake("password", "repeat");
  if (mistake) return explain("error", ...mistake);
  explain("error", "");
  const answer = { codigo: code, nova_senha: $("password").value };
  if (!$("factor").disabled) answer.codigo_autenticador = $("factor").value.trim();
  const current = opening;
  busy($("save"), "Trocando…");
  const { status, data, detail, wait } = await send("/senha/redefinicao", answer, SAVE_SECONDS);
  if (current !== opening) return;
  hold($("save"), wait);
  const reason = data?.motivo;
  if (status === 200) {
    code = "";
    clear();
    show("done");
  } else if (status === 404 || status === 410) {
    close(detail);
  } else if (reason === "segundo_fator" || reason === "codigo_recusado") {
    askFactor(true);
    $("factor").value = "";
    explain("error", detail, "factor");
  } else if (isTemporary(status) && !(wait && detail)) {
    // Pode ter sido gravado antes da falha. Repetir é decisão da pessoa, e nunca automático.
    explain("error", UNKNOWN);
  } else {
    explain("error", detail || "Confira os campos e tente de novo.", reason === "senha_fraca" ? "password" : undefined);
  }
}

$("request").addEventListener("submit", request);
$("reset").addEventListener("submit", save);
for (const id of ["ask-again", "closed-ask"]) $(id).addEventListener("click", askForLink);
$("retry").addEventListener("click", () => {
  busy($("retry"), "Tentando…"); // um segundo clique não faz outra consulta
  look();
});
$("show").addEventListener("change", () => {
  $("password").type = $("repeat").type = $("show").checked ? "text" : "password";
});
// Nenhuma senha digitada fica na página guardada pelo navegador ao sair dela.
window.addEventListener("pagehide", clear);
// Outro link aberto na mesma aba muda só o que vem depois do "#", e a página não recarrega sozinha.
window.addEventListener("hashchange", () => window.location.hash && open());

installThemeControl();
open();
