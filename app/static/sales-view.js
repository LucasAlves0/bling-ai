// Desenha a conexão com o Bling, a pergunta, os pedidos e o total.

import { formatDate, formatInstant, formatMoney, formatPeriod, statusLabel } from "./sales.js";
import { $, el } from "./ui.js";

// Cada lugar em que uma consulta aparece, e o começo dos `id` dele no HTML.
const PREFIX = { results: "", listing: "listing-" };

const LIMIT = 1000; // o mesmo do servidor
const NEAR_LIMIT = 100;

const CONNECTION = {
  checking: { text: "Verificando a conexão…" },
  idle: { text: "Bling não conectado", button: "Conectar ao Bling" },
  running: { text: "Conectando ao Bling", help: "A conexão está em andamento. Esta página se atualiza sozinha." },
  connected: { text: "Bling conectado" },
  failed: { text: "A conexão falhou", button: "Tentar de novo" },
  reconnect: { text: "Conexão com o Bling perdida", button: "Reconectar ao Bling", help: "A autorização expirou ou foi revogada. Reconecte para continuar." },
  offline: { text: "Aplicação fora do ar", button: "Verificar de novo" },
};

const LOADING = {
  question: "Interpretando a pergunta e consultando o Bling…",
  orders: "Consultando os pedidos no Bling…",
  page: "Buscando a página…",
  comparison: "Somando os dois períodos. Pode levar alguns segundos…",
  total: "Percorrendo todas as páginas do período. Pode levar alguns segundos…",
};

const AUTHORIZE = "Abra o Bling, entre na conta da empresa e autorize a consulta. O Bling abre em outra aba, e esta página se atualiza sozinha.";

function renderConnection({ status, message, link }) {
  const view = CONNECTION[status] ?? CONNECTION.idle;
  $("connection").dataset.status = status;
  $("connection-text").textContent = view.text;
  const help = message ?? (link ? AUTHORIZE : view.help) ?? "";
  $("connection-help").textContent = help;
  $("connection-help").hidden = !help || $("connection").hidden;
  $("connect").textContent = view.button ?? "";
  $("connect").hidden = !view.button;
  $("cancel-connection").hidden = status !== "running";
  const open = $("open-bling");
  const appeared = open.hidden && Boolean(link);
  open.hidden = !link;
  if (link) open.href = link;
  else open.removeAttribute("href");
  // O botão que a pessoa apertou sumiu: sem isto, quem usa o teclado voltaria ao começo da página.
  if (appeared && document.activeElement === document.body) open.focus();
}

function renderTotal(sales, place, { canTotal }, total, busy) {
  const criteria = total.criterios;
  const again = !total.completo && canTotal
    ? el("button", { type: "button", className: "secondary", disabled: busy, textContent: "Calcular de novo", onclick: () => act(place, () => sales.calculateTotal(place), "total") })
    : null;
  return el("section", { className: total.completo ? "panel total" : "panel total incomplete" },
    el("h3", { id: `${PREFIX[place]}total-title`, tabIndex: -1, textContent: total.completo ? "Total do período" : "Total incompleto" }),
    total.completo ? null : el("p", { className: "warning", textContent: `Ainda não foi possível calcular o total do período. ${total.motivo_incompleto} Os números abaixo são parciais e não valem como total do período.` }),
    el("p", { className: "amount", textContent: formatMoney(total.valor) }),
    el("p", { textContent: `${total.quantidade} ${total.quantidade === 1 ? "pedido" : "pedidos"} de ${total.pedidos_consultados} consultados` }),
    total.situacoes_desconhecidas ? el("p", { className: "warning", textContent: `${total.situacoes_desconhecidas === 1 ? "Um pedido ficou" : `${total.situacoes_desconhecidas} pedidos ficaram`} fora porque a situação não aparece na lista da conta.` }) : null,
    total.regra?.substituida ? el("p", { className: "warning", textContent: "Outra regra foi publicada durante o cálculo. Calcule de novo para usá-la." }) : null,
    facts([
      ["Período", formatPeriod(total)],
      ["Valor médio por pedido", averageText(total)],
      ["Situações incluídas", criteria.situacoes.join(", ")],
      ["Data usada", criteria.data],
      ["Valor usado", criteria.valor],
      ["Lojas", criteria.lojas],
      ["Regra", ruleName(total)],
      ["Consultado no Bling em", formatInstant(total.calculado_em)],
    ]),
    again);
}

const ruleName = ({ regra }) => (regra?.versao ? `Versão ${regra.versao}` : "Inicial do Teseu");
const averageText = ({ completo, ticket_medio: average }) => (!completo ? "Só com o total completo" : average === null ? "Sem pedidos" : formatMoney(average));

function renderComparison({ atual, base, ...result }) {
  const side = (label, total) => [
    { text: label }, { text: formatPeriod(total) }, { text: String(total.quantidade), numeric: true },
    { text: formatMoney(total.valor), numeric: true }, { text: averageText(total), numeric: true },
  ];
  const signed = (text, value) => (Number(value) > 0 ? `+${text}` : text);
  const partial = [atual, base].filter((total) => !total.completo);
  const notes = [result.motivo, result.aviso, atual.regra?.substituida ? "Outra regra foi publicada durante o cálculo. Compare de novo para usá-la." : null];
  return el("section", { className: partial.length ? "panel total incomplete" : "panel total" },
    el("h3", { id: "listing-comparison-title", tabIndex: -1, textContent: partial.length ? "Comparação incompleta" : "Comparação de períodos" }),
    ...partial.map((total) => el("p", { className: "warning", textContent: `${formatPeriod(total)}: ${total.motivo_incompleto} Os números deste período são parciais.` })),
    result.diferenca_valor === null ? null : el("p", { className: "amount", textContent: signed(formatMoney(result.diferenca_valor), result.diferenca_valor) }),
    result.variacao_percentual === null ? null : el("p", { textContent: `${signed(Number(result.variacao_percentual).toLocaleString("pt-BR"), result.variacao_percentual)}% sobre o período de comparação` }),
    ...notes.filter(Boolean).map((textContent) => el("p", { textContent })),
    table("Totais comparados", [{ text: "" }, { text: "Período" }, { text: "Pedidos", numeric: true }, { text: "Valor", numeric: true }, { text: "Médio", numeric: true }],
      [side("Atual", atual), side("Comparação", base)]),
    facts([
      ["Situações incluídas", atual.criterios.situacoes.join(", ")],
      ["Lojas", atual.criterios.lojas],
      ["Regra", ruleName(atual)],
      ["Consultado no Bling em", formatInstant(base.calculado_em)],
    ]));
}

function facts(entries) {
  return el("dl", {}, ...entries.map(([term, value]) =>
    el("div", {}, el("dt", { textContent: term }), el("dd", { textContent: value }))));
}

// Em uma tela estreita, só a tabela rola para o lado, e quem usa o teclado também precisa alcançá-la.
function table(name, headers, rows) {
  const cell = (tag, { text, numeric, node }) =>
    el(tag, { className: numeric ? "numeric" : "", ...(node ? {} : { textContent: text }) }, node ?? null);
  const head = (header) => Object.assign(cell("th", header), { scope: "col" });
  return el("div", { className: "table", role: "region", ariaLabel: name, tabIndex: 0 }, el("table", {},
    el("thead", {}, el("tr", {}, ...headers.map(head))),
    el("tbody", {}, ...rows.map((row) => el("tr", {}, ...row.map((data) => cell("td", data)))))));
}

function renderPage(sales, place, { catalog, canTotal }, page, busy) {
  const count = page.quantidade === 1 ? "1 pedido" : `${page.quantidade} pedidos`;
  const heading = el("div", { className: "heading" },
    el("h3", { id: `${PREFIX[place]}page-title`, tabIndex: -1, textContent: `Pedidos de ${formatPeriod(page)}` }),
    el("p", { textContent: `Página ${page.pagina} · ${count} nesta página${page.situacoes?.length ? ` · Só ${page.situacoes.map((id) => statusLabel(catalog, { id })).join(", ")}` : ""}` }),
    canTotal
      ? el("button", { type: "button", className: "secondary", disabled: busy, textContent: "Calcular total do período", onclick: () => act(place, () => sales.calculateTotal(place), "total") })
      : null);
  const orders = page.pedidos.length
    ? table(
      "Pedidos",
      [{ text: "Número" }, { text: "Data" }, { text: "Situação" }, { text: "Total", numeric: true }, { node: el("span", { className: "visually-hidden", textContent: "Ação" }) }],
      page.pedidos.map((order) => [
        { text: String(order.numero ?? "Sem número") },
        { text: formatDate(order.data) },
        { text: statusLabel(catalog, order.situacao) },
        { text: formatMoney(order.total), numeric: true },
        {
          node: el("button", {
            type: "button", className: "link", textContent: "Ver detalhe",
            ariaLabel: `Ver detalhe do pedido ${order.numero ?? ""}`, onclick: () => sales.openDetail(order.id),
          }),
        },
      ]))
    : el("p", { className: "empty", textContent: page.aviso ? page.aviso : page.pagina === 1 ? "Não encontrei pedidos nesse período. Confira as datas ou tente um intervalo maior." : "Esta página não tem pedidos." });
  const navigation = el("nav", { className: "pages", ariaLabel: "Páginas de pedidos" },
    el("button", { type: "button", className: "secondary", disabled: busy || page.pagina <= 1, textContent: "Página anterior", onclick: () => act(place, () => sales.previousPage(place), "page") }),
    el("button", { type: "button", className: "secondary", disabled: busy || !page.proxima_pagina, textContent: "Próxima página", onclick: () => act(place, () => sales.nextPage(place), "page") }),
    page.tem_mais === null && page.proxima_pagina
      ? el("span", { textContent: "O Bling não informou se há mais pedidos." }) : null);
  return el("section", { className: "card" }, heading, orders, navigation);
}

// O botão usado some ou é refeito com o resultado. O foco vai ao que a pessoa pediu ou, em uma falha, ao botão que
// repete.
async function act(place, action, wanted = null) {
  await action();
  land(place, wanted);
}

function land(place, wanted = null) {
  const id = (name) => $(`${PREFIX[place]}${name}`);
  const targets = [id("again").hidden ? null : id("again"), wanted && id(`${wanted}-title`), id("total-title"), id("page-title")];
  (targets.find(Boolean) ?? $(place === "listing" ? "sales-title" : "question")).focus();
}

// Quem não vê a tela precisa saber que a consulta terminou, sem ouvir a tabela inteira.
function summary({ loading, error, answer, page, total, comparison }) {
  if (loading || error || answer) return ""; // cada um já é anunciado no próprio lugar
  const parts = [];
  if (page) parts.push(page.pedidos.length ? `Página ${page.pagina}, com ${page.quantidade} ${page.quantidade === 1 ? "pedido" : "pedidos"}.` : "Não encontrei pedidos.");
  if (total) parts.push(total.completo ? `Total do período: ${formatMoney(total.valor)}.` : "O total do período está incompleto.");
  if (comparison) parts.push(comparison.diferenca_valor === null ? "A comparação está incompleta." : `Diferença entre os períodos: ${formatMoney(comparison.diferenca_valor)}.`);
  return parts.join(" ");
}

function renderPlace(sales, place, state) {
  const prefix = PREFIX[place];
  const { loading, page, total, comparison, error, again } = state[place];
  const busy = Boolean(state.results.loading || state.listing.loading);
  $(`${prefix}progress`).textContent = loading ? LOADING[loading] : "";
  $(`${prefix}error`).textContent = error ?? "";
  $(`${prefix}again`).hidden = !error || !again;
  $(`${prefix}done`).textContent = summary(state[place]);
  $(`${prefix}results`).replaceChildren(
    ...(comparison ? [renderComparison(comparison)] : []),
    ...(total ? [renderTotal(sales, place, state, total, busy)] : []),
    ...(page ? [renderPage(sales, place, state, page, busy)] : []));
}

// As situações vêm do catálogo da conta. Uma que o Bling não listou não tem como ser escolhida (DT-09).
function renderStatuses({ catalog }) {
  const select = $("period-status");
  const names = [...catalog.names.values()];
  const wanted = [["", "Todas"], ["incluidas", "As que entram no total"], ["abertas", "Pedidos em aberto"], ...[...catalog.names].map(([id, name]) => [String(id), names.indexOf(name) === names.lastIndexOf(name) ? name : `${name} (ID ${id})`])];
  if ([...select.options].map(({ value, text }) => value + text).join() === wanted.map(([id, name]) => id + name).join()) return;
  const chosen = select.value;
  select.replaceChildren(...wanted.map(([value, textContent]) => el("option", { value, textContent })));
  select.value = wanted.some(([value]) => value === chosen) ? chosen : "";
}

// A escolha só existe se o servidor oferecer unidades. Sem isso, a página diz o que está mostrando.
function renderScope({ scope: { whole, units, unit } }) {
  const select = $("scope-unit");
  $("scope").hidden = units.length === 0;
  $("scope-note").hidden = units.length > 0;
  $("scope-note").textContent = units.length ? "" : "Mostra os pedidos de todas as lojas da empresa. O Bling ainda não os separa por unidade.";
  const wanted = [...(whole ? [{ id: "", nome: "Empresa toda" }] : []), ...units];
  // Sem refazer a lista à toa: quem a percorre com o teclado perderia o lugar.
  if ([...select.options].map(({ value, text }) => value + text).join() !== wanted.map(({ id, nome }) => id + nome).join()) {
    select.replaceChildren(...wanted.map(({ id, nome }) => el("option", { value: id, textContent: nome })));
  }
  select.value = unit ?? "";
}

function renderControls({ connection, results, listing, asked, canTotal, named }) {
  const connected = connection.status === "connected";
  const blocked = Boolean(results.loading || listing.loading) || !connected;
  $("chat").dataset.empty = String(!asked && !results.error);
  $("asked").textContent = asked ?? "";
  $("answer").textContent = results.answer ?? "";
  $("question-form").setAttribute("aria-busy", String(results.loading === "question"));
  for (const id of ["ask", "list-orders", "period-total", "compare"]) $(id).disabled = blocked;
  for (const button of $("period-shortcuts").querySelectorAll("button")) button.disabled = blocked;
  $("period-shortcuts").hidden = !named;
  $("comparison").hidden = !canTotal;
  $("example-total").hidden = !canTotal;
  $("period-total").hidden = !canTotal;
  $("ask-hint").hidden = connected;
}

function renderDetail({ detail, catalog }) {
  const dialog = $("detail");
  if (detail.open && !dialog.open) dialog.showModal();
  if (!detail.open && dialog.open) dialog.close();
  const { order } = detail;
  $("detail-title").textContent = order ? `Pedido ${order.numero ?? "sem número"}` : "Detalhe do pedido";
  $("detail-progress").textContent = detail.loading ? "Carregando o pedido…" : "";
  $("detail-done").textContent = order ? "Pedido carregado." : "";
  $("detail-error").textContent = detail.error ?? "";
  $("detail-again").hidden = !detail.temporary;
  if (!order) return $("detail-body").replaceChildren();

  const discount = order.desconto?.unidade === "PERCENTUAL"
    ? `${Number(order.desconto.valor).toLocaleString("pt-BR")}%` : formatMoney(order.desconto?.valor);
  $("detail-body").replaceChildren(
    facts([
      ["Situação", statusLabel(catalog, order.situacao)],
      ["Data do pedido", formatDate(order.data)],
      ["Data de saída", formatDate(order.dataSaida)],
      ["Data prevista", formatDate(order.dataPrevista)],
      ["Número na loja", order.numeroLoja || "Não informado"],
      ["Produtos", formatMoney(order.totalProdutos)],
      ["Desconto", discount],
      ["Frete", formatMoney(order.frete)],
      ["Outras despesas", formatMoney(order.outrasDespesas)],
      ["Total", formatMoney(order.total)],
    ]),
    order.itens.length
      ? table(
        "Itens do pedido",
        [{ text: "Item" }, { text: "Quantidade", numeric: true }, { text: "Valor unitário", numeric: true }, { text: "Desconto", numeric: true }],
        order.itens.map((item) => [
          { text: [item.codigo, item.descricao].filter(Boolean).join(" · ") || "Sem descrição" },
          { text: `${Number(item.quantidade ?? 0).toLocaleString("pt-BR")} ${item.unidade ?? ""}`.trim(), numeric: true },
          { text: formatMoney(item.valor), numeric: true },
          { text: `${Number(item.desconto ?? 0).toLocaleString("pt-BR")}%`, numeric: true },
        ]))
      : el("p", { className: "empty", textContent: "O pedido não tem itens." }));
}

function lastDays(days) {
  const end = new Date();
  const start = new Date(end);
  start.setDate(end.getDate() - days + 1);
  return [start, end];
}

function writtenPeriod() {
  const format = (date) => date.toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit", year: "numeric" });
  return lastDays(7).map(format).join(" e ");
}

// Um dia do calendário deste computador, no formato do campo. O toISOString usaria outro fuso.
const fieldDate = (date) => [date.getFullYear(), date.getMonth() + 1, date.getDate()].map((part) => String(part).padStart(2, "0")).join("-");

function installQuestion(sales, enterSends) {
  const field = $("question");
  const left = () => {
    const rest = LIMIT - field.value.length;
    $("question-left").hidden = rest > NEAR_LIMIT;
    $("question-left").textContent = rest > 0 ? `Restam ${rest} caracteres.` : "Limite de 1.000 caracteres atingido.";
  };
  field.addEventListener("input", left);
  field.addEventListener("keydown", (event) => {
    // Quem escreve com composição de caracteres usa o Enter para aceitar a sugestão, e não para enviar.
    if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229) return;
    if (!enterSends()) return; // a pessoa preferiu que o Enter pule uma linha
    event.preventDefault();
    $("question-form").requestSubmit();
  });
  $("question-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const sent = field.value;
    if ($("ask").disabled || !sent.trim()) return;
    const sending = sales.ask(sent);
    $("chat").scrollIntoView?.({ block: "start" });
    await sending;
    answered();
    // Quem enviou pelo botão ficou sem foco: ele é desativado durante a consulta.
    if (document.activeElement === document.body) land("results");
  });
  // A pergunta só sai do campo com a resposta. Em uma falha, ela continua ali para outra tentativa.
  function answered() {
    if (sales.state.results.answer === null || field.value.trim() !== sales.state.asked) return;
    field.value = "";
    left();
  }
  $("again").addEventListener("click", async () => {
    await act("results", () => sales.state.results.again?.());
    answered();
  });
  for (const [id, start] of [["example-orders", "Quais pedidos foram registrados"], ["example-total", "Qual o total de vendas"]]) {
    $(id).addEventListener("click", () => {
      field.value = `${start} entre ${writtenPeriod()}?`;
      left();
      field.focus();
    });
  }
}

function installPeriod(sales) {
  const [start, end] = [$("period-start"), $("period-end")];
  [start.value, end.value] = lastDays(7).map(fieldDate);
  const check = () => end.setCustomValidity(start.value && end.value && start.value > end.value ? "A data final precisa ser igual ou posterior à inicial." : "");
  for (const field of [start, end]) field.addEventListener("input", check);
  const [baseStart, baseEnd] = [$("base-start"), $("base-end")];
  // Uma sugestão visível, e não a definição de "período equivalente": essa é de quem compara.
  const suggestBase = () => {
    const [from, to] = [start, end].map(({ value }) => new Date(`${value}T12:00`));
    if (!(from <= to)) return;
    const days = Math.round((to - from) / 86_400_000) + 1;
    [baseStart.value, baseEnd.value] = [from, to].map((day) => {
      day.setDate(day.getDate() - days);
      return fieldDate(day);
    });
  };
  suggestBase();
  for (const field of [start, end]) field.addEventListener("change", suggestBase);
  // Um número é uma situação da conta; uma palavra, um grupo das regras da empresa.
  const status = () => {
    const { value } = $("period-status");
    if (!value) return {};
    return /^\d+$/.test(value) ? { situacoes: [value] } : { grupo: value };
  };
  const period = () => ({ data_inicial: start.value, data_final: end.value });
  $("period-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!$("list-orders").disabled) void act("listing", () => sales.listOrders({ ...period(), ...status() }), "page");
  });
  $("comparison-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const base = { data_inicial: baseStart.value, data_final: baseEnd.value };
    if (!$("compare").disabled && $("period-form").reportValidity()) void act("listing", () => sales.comparePeriods(period(), base), "comparison");
  });
  $("period-shortcuts").addEventListener("click", async ({ target }) => {
    const chosen = target.dataset.period && await sales.namedPeriod(target.dataset.period);
    if (!chosen) return;
    [start.value, end.value] = [chosen.data_inicial, chosen.data_final];
    check();
    suggestBase();
    await act("listing", () => sales.listOrders({ ...period(), ...status() }), "page");
  });
  $("period-total").addEventListener("click", () => {
    if ($("period-form").reportValidity()) void act("listing", () => sales.calculateTotal("listing", period()), "total");
  });
}

export function installSalesView(sales, { openChat, enterSends, talksOpen = () => false }) {
  $("connect").addEventListener("click", () =>
    sales.state.connection.status === "offline" ? sales.start() : sales.connect());
  $("cancel-connection").addEventListener("click", () => void sales.cancelConnection());
  $("scope-unit").addEventListener("change", ({ target }) => sales.chooseUnit(target.value));
  installQuestion(sales, enterSends);
  installPeriod(sales);
  $("new-question").addEventListener("click", () => {
    if (talksOpen()) return; // quem atende o botão é a área de conversas
    openChat();
    sales.clearChat();
    $("question").focus();
  });
  $("listing-again").addEventListener("click", () => void act("listing", () => sales.state.listing.again?.()));
  $("detail-again").addEventListener("click", () => {
    $("detail-close").focus(); // o botão some enquanto o pedido é buscado
    void sales.openDetail(sales.state.detail.id);
  });
  $("detail").addEventListener("close", () => sales.state.detail.open && sales.closeDetail());
  $("detail-close").addEventListener("click", sales.closeDetail);

  let drawn = [];
  return (state) => {
    renderConnection(state.connection);
    renderScope(state);
    renderStatuses(state);
    renderControls(state);
    // Refazer a tabela só quando ela muda: abrir um detalhe não pode apagar o botão que receberá o foco de volta.
    const next = [state.results, state.listing, state.catalog, state.canTotal];
    if (next.some((value, index) => value !== drawn[index])) {
      drawn = next;
      renderPlace(sales, "results", state);
      renderPlace(sales, "listing", state);
    }
    renderDetail(state);
  };
}
