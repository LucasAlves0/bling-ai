// Junta quem entrou (auth), as vendas (sales) e a equipe (team). Sem uma pessoa autorizada, não há dados na página.

import { areaOf, installAuthView, opens } from "./auth-view.js";
import { createAuth } from "./auth.js";
import { createRequest, createStream, STALE } from "./http.js";
import { installMenus } from "./menu.js";
import { installRememberView } from "./remember-view.js";
import { createRemember } from "./remember.js";
import { installOfferRulesView } from "./offer-rules-view.js";
import { createOfferResults } from "./offer-results.js";
import { installOfferResultsView } from "./offer-results-view.js";
import { createOfferChecks } from "./offer-checks.js";
import { installOfferChecksView } from "./offer-checks-view.js";
import { createBrowserNotices } from "./browser-notices.js";
import { createOffers } from "./offers.js";
import { installOffersView } from "./offers-view.js";
import { createOfferRules } from "./offer-rules.js";
import { createLearning } from "./learning.js";
import { installLearningView } from "./learning-view.js";
import { createKnowledge } from "./knowledge.js";
import { installKnowledgeView } from "./knowledge-view.js";
import { createLibrary } from "./library.js";
import { installLibraryView } from "./library-view.js";
import { installOperationsView } from "./operations-view.js";
import { createOperations } from "./operations.js";
import { createFiles, createUpload } from "./files.js";
import { installFilesView } from "./files-view.js";
import { installPanelView } from "./panel-view.js";
import { createPanel } from "./panel.js";
import { installProductsView } from "./products-view.js";
import { createProducts } from "./products.js";
import { installSalesView } from "./sales-view.js";
import { createSales } from "./sales.js";
import { installTalksView } from "./talks-view.js";
import { createTalks } from "./talks.js";
import { installTeamView } from "./team-view.js";
import { createTeam } from "./team.js";
import { installSidebar } from "./sidebar.js";
import { installThemeControl } from "./theme-control.js";
import { $ } from "./ui.js";

const CHANNEL = "bling-ai-sessao";
const EMAIL_LINKS = { "/confirmar-email": "verify", "/novo-email": "change" };
const fetch = window.fetch.bind(window);

let talker = null;
let remembering = null; // a conversa que estava aberta quando a pessoa foi guardar algo
let owner = null;
let manager = null;
let shopper = null;
let reader = null;
let watcher = null;
let curator = null;
let checker = null;
let receiver = null;
let reviewer = null;
let overseer = null;
let wantsOffers = window.location.hash === "#sugestoes"; // quem abriu por um aviso do navegador
let watching = false;
let seated = null;
let bling = null;
let renderAuth = () => {};
let renderSales = () => {};
let rememberView = { render() {}, forget() {} };
let talksView = { render() {}, forget() {} };
let filesView = { render() {} };
let productsView = { render() {}, forget() {} };
let knowledgeView = { render() {}, forget() {} };
let libraryView = { render() {}, forget() {} };
let operationsView = { render() {}, forget() {} };
let offerRulesView = { render() {}, forget() {} };
let learningView = { render() {}, forget() {} };
let offersView = { render() {}, forget() {} };
let offerResultsView = { render() {}, forget() {} };
let offerChecksView = { render() {}, forget() {}, allow() {} };
let panelView = { render() {}, forget() {}, allow() {} };
let teamView = { render() {}, allow() {}, forget() {} };

// Uma consulta recusada pela sessão faz a página perguntar de novo quem está aqui, e em que empresa.
const session = { fetch, context: () => auth.context(), onSession: () => void auth.check() };
const request = createRequest(session);

const auth = createAuth({
  // As recusas da própria entrada já têm quem as trate. Só a de uma aba parada é a mesma para todos.
  request: createRequest({ ...session, onSession: ({ reason }) => reason === STALE && void auth.check() }),
  onChange: follow,
  locks: window.navigator.locks,
  channel: window.BroadcastChannel ? new window.BroadcastChannel(CHANNEL) : undefined,
});
const sales = createSales({
  request,
  onChange(state) {
    renderSales(state);
    followBling(state.connection.status);
  },
});

const talks = createTalks({
  request,
  stream: createStream(session),
  onChange(state) {
    void files.follow(state.talk?.temporary ? null : (state.talk?.id ?? null));
    talksView.render(state);
    filesView.render(files.state);
  },
});

const files = createFiles({
  request,
  upload: createUpload(session),
  onChange(state) {
    talksView.render(talks.state);
    filesView.render(state);
  },
});

const remember = createRemember({
  request,
  onChange: (state) => rememberView.render(state),
});

// Os pedidos na tela eram da conexão que acabou.
function forgetSales() {
  sales.reset();
  void sales.start();
}

const team = createTeam({
  request,
  askProof: auth.askProof,
  onChange: (state) => teamView.render(state),
  onDisconnect: forgetSales,
});

const products = createProducts({
  request,
  onChange: (state) => productsView.render(state),
});

const knowledge = createKnowledge({
  request,
  onChange: (state) => knowledgeView.render(state),
});

const library = createLibrary({ request, upload: createUpload(session), onChange: (state) => libraryView.render(state) });

const operations = createOperations({
  request,
  timers: { set: (work, delay) => window.setTimeout(work, delay), clear: (timer) => window.clearTimeout(timer) },
  onChange: (state) => operationsView.render(state),
});

const offerRules = createOfferRules({
  request,
  onChange: (state) => {
    offerRulesView.render(state);
    // O servidor diz se há recomendações aprendidas. Sem elas, a seção não aparece e nada mais é pedido.
    const learned = Boolean(state.view?.aprendizado);
    $("learning").hidden = !learned && !learning.state.open; // tirar de vigor a última não some com a área aberta
    if (learned) void learning.start();
  },
  onSaved: () => void (learning.state.open && learning.refresh()), // quantas das aprendidas valem pode ter mudado
});

const learning = createLearning({
  request,
  onChange: (state) => learningView.render(state),
  onPublished: () => void offerRules.refresh(),
});

const offerChecks = createOfferChecks({
  request,
  onChange: (state) => offerChecksView.render(state),
});

const offerResults = createOfferResults({
  request,
  onChange: (state) => offerResultsView.render(state),
});

const panel = createPanel({
  request,
  askProof: auth.askProof,
  onDisconnect: forgetSales,
  onChange: (state) => panelView.render(state),
});

const offers = createOffers({
  request,
  notices: createBrowserNotices(window),
  timers: { set: (work, delay) => window.setTimeout(work, delay), clear: (timer) => window.clearTimeout(timer) },
  onChange: renderOffers,
});

const seesOffers = () => auth.state.step === "ready" && areaOf(auth.state) === "offers" && !auth.state.switching;
function renderOffers(state) {
  offersView.render(state, seesOffers());
}

// O link do e-mail traz um código depois do "#". Ele sai do endereço antes de qualquer outra coisa.
function takeLink() {
  const { pathname, hash } = window.location;
  const kind = EMAIL_LINKS[pathname];
  if (!kind) return [];
  window.history.replaceState(null, "", "/");
  return [hash.slice(1), kind];
}

// As vendas pertencem a uma pessoa, em uma empresa, com um perfil. Mudou um deles, a tela é limpa antes de qualquer pedido.
function follow(state) {
  // As capacidades entram na comparação: quem perdeu uma delas não continua vendo o que ela mostrou.
  const { step, person, company, can, scope } = state;
  const next = step === "ready" && can.includes("pedidos") ? [person.email, company.id, company.perfil, ...can, JSON.stringify(scope)].join(" ") : null;
  const changed = next !== owner;
  if (changed) {
    owner = next;
    sales.allow(can, scope);
    sales.reset(); // antes de desenhar: com o detalhe de um pedido aberto, a tela nova não receberia o foco
    $("question").value = "";
  }
  followTalks(state);
  const managing = followTeam(state);
  followProducts(state);
  followKnowledge(state);
  followOperations(state);
  followInbox(state);
  followOffers(state);
  followPanel(state);
  const here = step === "ready" ? `${person.email} ${company.id} ${state.context}` : null;
  if (here !== seated) {
    seated = here;
    if (here) void auth.own.present(); // diz ao servidor em qual computador esta sessão está
  }
  renderAuth(state);
  if (changed && owner) void sales.start();
  if (managing) void team.start();
}

// As conversas são da pessoa, em uma empresa. O perfil e as unidades também contam: eles decidem o que uma resposta mostra.
function followTalks(state) {
  const { step, person, company, can, units } = state;
  const next = step === "ready" && can.includes("conversas") ? [person.email, company.id, company.perfil, ...can, ...units].join(" ") : null;
  if (next !== talker) {
    talker = next;
    talks.reset();
    files.reset();
    talksView.forget();
    remember.reset();
    rememberView.forget();
    $("settings-memory").hidden = !next;
    $("settings-memory-option").hidden = $("settings-memory-option").disabled = !next;
  }
  // A memória só é lida quando a pessoa a abre, em Configurações.
  if (next && state.securing === "memory") {
    if (!remember.state.open) void remember.open(remembering);
    remembering = null;
  } else remember.close();
  if (next && areaOf(state) === "talks") void talks.open();
}

// A conexão andou por qualquer caminho, até em outra aba: a tela de integrações mostra a situação nova.
function followBling(status) {
  if (status === bling) return;
  bling = status;
  if (status !== "checking" && team.state.open && team.state.section === "integrations") void team.load();
}

// O estoque depende das unidades da pessoa: se elas mudarem, o que está na tela não vale mais.
function followProducts(state) {
  const { step, person, company, can, units, obstacle } = state;
  const next = step === "ready" && can.includes("estoque") ? [person.email, company.id, company.perfil, ...units].join(" ") : null;
  if (next !== shopper) {
    shopper = next;
    products.reset();
    productsView.forget();
  }
  $("products-note").textContent = obstacle ?? "";
  $("products-note").hidden = !obstacle;
  if (next && areaOf(state) === "products") void products.start();
}

// O que está publicado é igual para todos. As contribuições são da pessoa, e a fila é da empresa.
function followKnowledge(state) {
  const { step, person, company, can } = state;
  const next = step === "ready" && opens("knowledge", can) ? [person.email, company.id, company.perfil, ...can].join(" ") : null;
  if (next !== reader) {
    reader = next;
    knowledge.reset();
    knowledgeView.forget();
    library.reset();
    libraryView.forget();
  }
  if (next && areaOf(state) === "knowledge") void knowledge.start().then(() => knowledge.state.view?.ligada && library.start());
}

// O que cada pessoa vê das vendas do caixa depende do perfil, das unidades e da empresa.
function followOperations(state) {
  const { step, person, company, can, units } = state;
  const next = step === "ready" && can.includes("operacoes") ? [person.email, company.id, company.perfil, ...units].join(" ") : null;
  if (next !== watcher) {
    watcher = next;
    operations.reset();
    operationsView.forget();
  }
  const here = next !== null && areaOf(state) === "operations";
  if (here) void operations.start();
  watching = here;
  operations.watch(here && document.visibilityState === "visible");
}

// A caixa é da pessoa, neste computador e nesta geração da sessão: permitir avisos espera a pessoa, e o que ela decide
// depois de uma troca não vale na sessão nova. É perguntada em qualquer área, para o aviso aparecer no meio de uma venda.
function followInbox(state) {
  const { step, person, company, can, computer } = state;
  const next = step === "ready" && can.includes("sugestoes") ? [person.email, company.id, state.context, computer?.situacao].join(" ") : null;
  if (next !== receiver) {
    receiver = next;
    offers.reset();
    offersView.forget();
  }
  if (next && wantsOffers) {
    wantsOffers = false;
    window.history.replaceState(null, "", "/");
    window.queueMicrotask(() => auth.openArea("offers"));
  }
  const tab = document.visibilityState === "visible";
  offers.follow({ present: next !== null, tab, area: next !== null && seesOffers() });
  renderOffers(offers.state);
}

// As regras são da empresa: quem deixou de cuidar delas, ou mudou de empresa, não continua vendo.
function followOffers(state) {
  const { step, person, company, can } = state;
  const next = step === "ready" && can.includes("curadoria") ? `${person.email} ${company.id}` : null;
  if (next !== curator) {
    curator = next;
    learning.reset(); // antes: é a releitura das regras que esconde a área
    learningView.forget();
    offerRules.reset();
    offerRulesView.forget();
  }
  $("offers-rules").hidden = !next;
  const here = step === "ready" && ["curadoria", "auditoria"].some((one) => can.includes(one)) ? [person.email, company.id, ...can].join(" ") : null;
  $("offer-checks").hidden = !here;
  if (here !== checker) {
    checker = here;
    offerChecksView.allow(can);
    offerChecks.reset();
    offerChecksView.forget();
  }
  const seen = step === "ready" && can.includes("resultados") ? [person.email, company.id, ...can, ...state.units].join(" ") : null;
  $("offer-results").hidden = !seen;
  if (seen !== reviewer) {
    reviewer = seen;
    offerResults.reset();
    offerResultsView.forget();
  }
  if (areaOf(state) !== "offers") return;
  if (seen) void offerResults.start();
  if (next) void offerRules.start();
  if (here) void offerChecks.start(can.includes("auditoria"));
}

// O painel soma o que a pessoa alcança: mudou o perfil, a empresa ou uma unidade, os números são outros.
function followPanel(state) {
  const { step, person, company, can, units } = state;
  const next = step === "ready" && opens("panel", can) ? [person.email, company.id, company.perfil, ...can, ...units].join(" ") : null;
  if (next !== overseer) {
    overseer = next;
    panel.reset();
    panelView.forget();
    panelView.allow(can);
  }
  if (next && areaOf(state) === "panel") void panelView.start();
}

// A lista de pessoas segue a mesma regra das vendas. Ela só é pedida quando a área é aberta.
function followTeam(state) {
  const { step, person, company, can } = state;
  const next = step === "ready" && can.includes("pessoas") ? [person.email, company.id, company.perfil, ...can].join(" ") : null;
  if (next !== manager) {
    manager = next;
    teamView.allow(can);
    team.reset();
    teamView.forget();
  }
  return next && !team.state.open && areaOf(state) === "team";
}

document.addEventListener("visibilitychange", () => {
  operations.watch(watching && document.visibilityState === "visible");
  followInbox(auth.state);
  // Outra aba pode ter trocado de empresa sem este navegador avisar esta. Antes de a pessoa agir, pergunta.
  if (document.visibilityState === "visible" && auth.state.step === "ready") void auth.check();
});

installThemeControl();
installMenus();
installSidebar();
const enterSends = () => auth.state.preferences?.enter_envia ?? true;
renderSales = installSalesView(sales, { openChat: () => auth.openArea("chat"), enterSends, talksOpen: () => talker !== null });
$("new-question").addEventListener("click", () => {
  if (talker === null) return;
  auth.openArea("talks");
  talks.start();
  $("talk-question").focus();
});
renderAuth = installAuthView(auth);
filesView = installFilesView(files, talks);
talksView = installTalksView(talks, {
  enterSends,
  files,
  remember(conversation) {
    remembering = conversation;
    auth.factor.secure("memory");
  },
});
rememberView = installRememberView(remember);
productsView = installProductsView(products);
operationsView = installOperationsView(operations);
libraryView = installLibraryView(library);
knowledgeView = installKnowledgeView(knowledge, {
  stock: {
    allowed: () => opens("products", auth.state.can),
    // O código do fabricante pode não ser o SKU da loja: a pessoa vê o que foi procurado e pode trocar.
    open(code) {
      auth.openArea("products");
      Object.assign($("products-form").elements.busca, { value: code });
      Object.assign($("products-form").elements.por, { value: "codigo" });
      if (products.state.status?.disponivel) void products.search({ busca: code, por: "codigo" });
      $("products-form").elements.busca.focus();
    },
  },
});
offersView = installOffersView(offers, { open: () => auth.openArea("offers") });
offerRulesView = installOfferRulesView(offerRules);
learningView = installLearningView(learning);
offerResultsView = installOfferResultsView(offerResults);
offerChecksView = installOfferChecksView(offerChecks);
panelView = installPanelView(panel);
teamView = installTeamView(team, { connect: () => void sales.connect() });
renderSales(sales.state);
talksView.render(talks.state);
productsView.render(products.state);
operationsView.render(operations.state);
offerRulesView.render(offerRules.state);
offerChecksView.render(offerChecks.state);
window.setInterval(offers.tick, 15000);
window.navigator.serviceWorker?.addEventListener("message", ({ data }) => {
  if (data?.abrir === "sugestoes" && auth.state.step === "ready") auth.openArea("offers");
});
renderAuth(auth.state);
void auth.start(...takeLink());
