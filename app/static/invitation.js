// Aceite de um convite. O código do link fica só na memória desta página: nada é guardado no navegador.

import { unreachable } from "./http.js";
import { UNSTABLE, isTemporary, passwordMistake, send, takeCode } from "./link.js";
import { installThemeControl } from "./theme-control.js";
import { $, ROLES, busy, hold, release } from "./ui.js";

const SECTIONS = ["status", "unavailable", "closed", "invitation", "done"];
const LOOK_SECONDS = 20;
const ACCEPT_SECONDS = 60; // o banco desiste em 30; antes disso, a página não saberia o resultado
const INCOMPLETE = "Abra o link completo que você recebeu. Se recarregou esta página, abra de novo o link original.";
const UNKNOWN =
  "Não foi possível saber se o cadastro foi concluído. Confira a conexão e escolha “Aceitar convite” de novo: " +
  "se já tiver dado certo, a página avisa, e nada é cadastrado duas vezes.";

const form = $("invitation");
let code = "";
let opening = 0;

function show(id, focused) {
  for (const section of SECTIONS) $(section).hidden = section !== id;
  if (focused) $(focused).focus();
}

function clearForm() {
  form.reset();
  $("password").type = $("repeat").type = "password";
}

// Encerramento definitivo: o código não serve para mais nada.
function close(title, message) {
  code = "";
  clearForm();
  $("closed-title").textContent = title;
  $("closed-text").textContent = message;
  show("closed", "closed-title");
}

// O campo só aparece depois de o servidor dizer que a conta usa o segundo fator.
function askFactor(needed) {
  $("factor-row").hidden = !needed;
  $("factor").disabled = !needed; // um campo escondido e obrigatório travaria o envio
  $("factor").value = "";
}

function chooseKind() {
  const first = form.elements.kind.value === "primeiro_acesso";
  for (const [row, input] of [["name-row", "name"], ["repeat-row", "repeat"]]) {
    $(row).hidden = !first;
    $(input).disabled = !first; // um campo escondido e obrigatório travaria o envio
  }
  askFactor(false);
  $("password").value = $("repeat").value = "";
  $("password").autocomplete = first ? "new-password" : "current-password";
  $("password-label").textContent = first ? "Crie uma senha" : "Sua senha atual";
  $("password-help").hidden = !first;
  // Um texto escondido ainda seria lido pelo leitor de tela.
  if (first) $("password").setAttribute("aria-describedby", "password-help");
  else $("password").removeAttribute("aria-describedby");
  explain("");
}

function explain(message, field) {
  for (const id of ["password", "repeat", "factor"]) $(id).removeAttribute("aria-invalid");
  $("error").textContent = message;
  if (!message) return;
  if (field) $(field).setAttribute("aria-invalid", "true");
  $(field ?? "error").focus();
}

async function look() {
  const current = opening;
  const answer = await send("/convites/consulta", { codigo: code }, LOOK_SECONDS);
  if (current !== opening) return;
  const { status, data, detail, wait } = answer;
  if (isTemporary(status)) {
    $("unavailable-text").textContent = status === 0 ? unreachable() : status === 429 && detail ? detail : UNSTABLE;
    hold($("retry"), wait);
    return show("unavailable", "unavailable-title");
  }
  if (status !== 200) return close("Convite indisponível", detail || INCOMPLETE);
  $("company").textContent = data.empresa;
  $("role").textContent = ROLES[data.perfil] ?? data.perfil;
  $("units").textContent = data.unidades.join(", ");
  $("units-row").hidden = data.unidades.length === 0;
  $("expires").textContent = new Date(data.valido_ate).toLocaleString("pt-BR", { dateStyle: "long", timeStyle: "short" });
  $("email").value = $("invited").textContent = data.email;
  show("invitation", "invitation-title");
}

function retry() {
  if (!code) return;
  busy($("retry"), "Tentando…"); // um segundo clique não faz outra consulta
  look();
}

function open() {
  opening += 1;
  code = takeCode();
  release($("accept"));
  release($("retry"));
  clearForm();
  chooseKind();
  if (!code) return close("Abra o link do convite", INCOMPLETE);
  show("status");
  look();
}

async function accept(event) {
  event.preventDefault();
  if ($("accept").disabled) return;
  const kind = form.elements.kind.value;
  const first = kind === "primeiro_acesso";
  const mistake = first ? passwordMistake("password", "repeat") : null;
  if (mistake) return explain(...mistake);
  explain("");
  const answer = { tipo: kind, codigo: code, senha: $("password").value };
  if (first) answer.nome = $("name").value;
  if (!$("factor").disabled) answer.codigo_autenticador = $("factor").value.trim();
  const current = opening;
  busy($("accept"), "Confirmando…");
  const { status, detail, wait, data } = await send("/convites/aceite", answer, ACCEPT_SECONDS);
  if (current !== opening) return;
  hold($("accept"), wait);
  if (status === 200) {
    code = "";
    clearForm();
    $("done-company").textContent = $("company").textContent;
    show("done", "done-title");
  } else if (status === 404 || status === 410) {
    close("Convite indisponível", detail);
  } else if (data?.motivo === "segundo_fator") {
    askFactor(true);
    explain(detail, "factor");
  } else if (isTemporary(status) && status !== 429 && !(wait && detail)) {
    // Pode ter sido gravado antes da falha. Repetir é decisão da pessoa, e nunca automático.
    // Um 429, ou um 503 com prazo e explicação, é uma recusa antes de começar.
    explain(UNKNOWN);
  } else {
    explain(detail || "Confira os campos e tente de novo.");
  }
}

form.addEventListener("submit", accept);
$("retry").addEventListener("click", retry);
for (const option of form.elements.kind) option.addEventListener("change", chooseKind);
$("show").addEventListener("change", () => {
  $("password").type = $("repeat").type = $("show").checked ? "text" : "password";
});
// Outro link aberto na mesma aba muda só o que vem depois do "#", e a página não recarrega sozinha.
window.addEventListener("hashchange", () => window.location.hash && open());

installThemeControl();
open();
