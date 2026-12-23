// Aceite de um convite. O código do link fica só na memória desta página: nada é guardado no navegador.

const ROLES = { owner: "Proprietário", admin: "Administrador", manager: "Gerente", seller: "Vendedor" };
const OFFLINE = "Não foi possível falar com a aplicação. Confira a conexão e tente de novo.";
const INCOMPLETE = "Abra o link completo que você recebeu. Se recarregou esta página, abra o link de novo.";

const $ = (id) => document.getElementById(id);
const form = $("invitation");
let code = "";
let opening = 0;

function show(id) {
  for (const section of ["status", "closed", "invitation", "done"]) $(section).hidden = section !== id;
}

function close(message) {
  code = "";
  form.reset();
  $("closed-text").textContent = message;
  show("closed");
  $("closed-title").focus();
}

async function send(path, body) {
  let response;
  try {
    response = await fetch(path, {
      method: "POST",
      cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    return { status: 0, message: OFFLINE };
  }
  const data = await response.json().catch(() => null);
  const message = typeof data?.detail === "string" ? data.detail : "Confira os campos e tente de novo.";
  return { status: response.status, data, message };
}

function showPassword() {
  for (const id of ["password", "repeat"]) $(id).type = $("show").checked ? "text" : "password";
}

function chooseKind() {
  const first = form.elements.kind.value === "primeiro_acesso";
  for (const [row, input] of [["name-row", "name"], ["repeat-row", "repeat"]]) {
    $(row).hidden = !first;
    $(input).disabled = !first; // um campo escondido e obrigatório travaria o envio
  }
  $("password").value = "";
  $("repeat").value = "";
  $("password").autocomplete = first ? "new-password" : "current-password";
  $("password-label").textContent = first ? "Crie uma senha" : "Sua senha atual";
  $("password-help").hidden = !first;
  $("error").textContent = "";
}

async function open() {
  const current = ++opening;
  code = window.location.hash.slice(1);
  // Tira o código do endereço antes de qualquer outra coisa.
  if (code) window.history.replaceState(null, "", window.location.pathname);
  form.reset();
  showPassword();
  chooseKind();
  if (!code) return close(INCOMPLETE);
  show("status");
  const { status, data, message } = await send("/convites/consulta", { codigo: code });
  if (current !== opening) return;
  if (status !== 200) return close(message);
  $("company").textContent = data.empresa;
  $("role").textContent = ROLES[data.perfil] ?? data.perfil;
  $("units").textContent = data.unidades.join(", ");
  $("units-row").hidden = data.unidades.length === 0;
  $("expires").textContent = new Date(data.valido_ate).toLocaleString("pt-BR", { dateStyle: "long", timeStyle: "short" });
  $("email").value = data.email;
  show("invitation");
}

async function accept(event) {
  event.preventDefault();
  const kind = form.elements.kind.value;
  $("error").textContent = "";
  if (kind === "primeiro_acesso" && $("password").value !== $("repeat").value) {
    $("error").textContent = "As duas senhas não são iguais.";
    $("repeat").focus();
    return;
  }
  const answer = { tipo: kind, codigo: code, senha: $("password").value };
  if (kind === "primeiro_acesso") answer.nome = $("name").value;
  const current = opening;
  $("accept").disabled = true;
  $("accept").textContent = "Confirmando…";
  const { status, message } = await send("/convites/aceite", answer);
  $("accept").disabled = false;
  $("accept").textContent = "Aceitar convite";
  if (current !== opening) return;
  if (status === 200) {
    code = "";
    form.reset();
    $("done-company").textContent = $("company").textContent;
    show("done");
    $("done-title").focus();
  } else if (status === 404 || status === 410) {
    close(message);
  } else {
    $("error").textContent = message;
  }
}

form.addEventListener("submit", accept);
for (const option of form.elements.kind) option.addEventListener("change", chooseKind);
$("show").addEventListener("change", showPassword);
// Outro link aberto na mesma aba muda só o que vem depois do "#", e a página não recarrega sozinha.
window.addEventListener("hashchange", () => window.location.hash && open());

open();
