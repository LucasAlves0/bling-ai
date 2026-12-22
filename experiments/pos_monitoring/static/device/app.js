import { el } from "/shared/dom.js";
import { createReceiver } from "./receiver.js";

const $ = (id) => document.getElementById(id);

const ENDED = {
  expirado: "O pareamento venceu. Peça um novo código.",
  revogado: "O pareamento foi revogado no painel.",
  substituido: "Este vendedor foi pareado em outro dispositivo.",
  encerrado: "O pareamento foi encerrado.",
};
const PERMISSION = {
  granted: "Notificações permitidas.",
  denied: "Notificações bloqueadas. Libere-as no ícone ao lado do endereço da página.",
  default: "O Chrome ainda não tem permissão para mostrar notificações.",
  indisponivel: "Este navegador não oferece notificações neste endereço.",
};
const OUTCOME = {
  recebido: "recebido",
  exibido: "exibido pelo Chrome",
  solicitado: "enviado ao sistema, sem confirmação de exibição",
  negado: "não exibido: sem permissão",
  indisponivel: "não exibido: sem suporte",
  falho: "o Chrome não conseguiu exibir",
};

const receiver = createReceiver({
  fetch: window.fetch.bind(window),
  EventSource: window.EventSource,
  Notification: window.Notification,
  onChange: render,
  focusPage: () => window.focus(),
});

function channelText({ session, channel, ended }) {
  if (session === "checking") return "Verificando…";
  if (session === "offline") return "Aplicação fora do ar";
  if (session === "unpaired") return "Não pareado";
  if (ended === "outra_aba") return "Avisos abertos em outra aba";
  return { on: "Recebendo avisos", connecting: "Reconectando…", off: "Desconectado" }[channel];
}

function renderNotice({ id, message, outcome, rating }) {
  const answer = (label, correct) =>
    el("button", { type: "button", className: "secondary", textContent: label, onclick: () => receiver.rate(id, correct) });
  return el("li", {},
    el("p", { textContent: message }),
    el("p", { className: "muted", textContent: OUTCOME[outcome] }),
    rating === null
      ? el("div", { className: "row" }, answer("Era a minha venda", true), answer("Não era a minha venda", false))
      : el("p", { className: "muted", textContent: rating ? "Você confirmou que era a sua venda." : "Você informou que não era a sua venda." }));
}

function render(state) {
  const paired = state.session === "paired";
  $("status").textContent = channelText(state);
  $("status").dataset.status = paired ? state.channel : "off";
  $("pairing").hidden = state.session !== "unpaired";
  $("ended").textContent = ENDED[state.ended] ?? "";
  $("error").textContent = state.error ?? "";
  $("session").hidden = !paired;
  $("name").textContent = state.name ?? "";
  $("permission").textContent = PERMISSION[state.permission] ?? "";
  $("ask-permission").hidden = state.permission !== "default";
  $("pause").textContent = state.paused ? "Voltar a receber avisos" : "Desativar avisos";
  $("take-over").hidden = state.ended !== "outra_aba";
  $("retry").hidden = state.session !== "offline";
  $("empty").hidden = state.notices.length > 0;
  $("notices").replaceChildren(...state.notices.map(renderNotice));
}

$("pairing").addEventListener("submit", (event) => {
  event.preventDefault();
  void receiver.pair($("code").value);
  $("code").value = "";
});
$("ask-permission").addEventListener("click", receiver.askPermission);
$("pause").addEventListener("click", () => receiver.setPaused(!receiver.state.paused));
$("leave").addEventListener("click", receiver.leave);
$("retry").addEventListener("click", receiver.start);
$("take-over").addEventListener("click", receiver.start);

render(receiver.state);
void receiver.start();
