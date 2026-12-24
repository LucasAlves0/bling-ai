// Junta quem entrou (auth) e as vendas (sales). Sem uma pessoa autorizada, não há vendas na página.

import { installAuthView } from "./auth-view.js";
import { createAuth } from "./auth.js";
import { createRequest } from "./http.js";
import { installSalesView } from "./sales-view.js";
import { createSales } from "./sales.js";
import { $ } from "./ui.js";

const CHANNEL = "bling-ai-sessao";
const EMAIL_LINK = "/confirmar-email";
const fetch = window.fetch.bind(window);

let owner = null;
let renderAuth = () => {};
let renderSales = () => {};

const auth = createAuth({
  request: createRequest({ fetch }),
  onChange: follow,
  locks: window.navigator.locks,
  channel: window.BroadcastChannel ? new window.BroadcastChannel(CHANNEL) : undefined,
});
const sales = createSales({
  // Uma consulta recusada pela sessão faz a página perguntar de novo quem está aqui.
  request: createRequest({ fetch, onSession: () => void auth.check() }),
  onChange: (state) => renderSales(state),
});

// O link do e-mail traz um código depois do "#". Ele sai do endereço antes de qualquer outra coisa.
function takeLink() {
  const { pathname, hash } = window.location;
  if (pathname !== EMAIL_LINK) return "";
  window.history.replaceState(null, "", "/");
  return hash.slice(1);
}

// As vendas pertencem a uma pessoa, em uma empresa, com um perfil. Mudou um deles, a tela é limpa antes de qualquer pedido.
function follow(state) {
  // As capacidades entram na comparação: quem perdeu uma delas não continua vendo o que ela mostrou.
  const { step, person, company, can } = state;
  const next = step === "ready" && can.includes("pedidos") ? [person.email, company.id, company.perfil, ...can].join(" ") : null;
  const changed = next !== owner;
  if (changed) {
    owner = next;
    sales.allow(can);
    sales.reset(); // antes de desenhar: com o detalhe de um pedido aberto, a tela nova não receberia o foco
    $("question").value = "";
  }
  renderAuth(state);
  if (changed && owner) void sales.start();
}

renderSales = installSalesView(sales);
renderAuth = installAuthView(auth);
renderSales(sales.state);
renderAuth(auth.state);
void auth.start(takeLink());
