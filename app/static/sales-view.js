// Desenha a conexão com o Bling, a pergunta, os pedidos e o total.

import { formatDate, formatMoney, formatPeriod, statusLabel } from "./sales.js";
import { $, el } from "./ui.js";

const LIMIT = 1000; // o mesmo do servidor
const NEAR_LIMIT = 100;

const CONNECTION = {
  checking: { text: "Verificando a conexão…" },
  idle: { text: "Bling não conectado", button: "Conectar ao Bling" },
  running: { text: "Conectando ao Bling", help: "Se o Bling abrir em outra aba, conclua o login e o consentimento lá. Esta página se atualiza sozinha." },
  connected: { text: "Bling conectado" },
  failed: { text: "A conexão falhou", button: "Tentar de novo" },
  reconnect: { text: "Conexão com o Bling perdida", button: "Reconectar ao Bling", help: "A autorização expirou ou foi revogada. Reconecte para continuar." },
  offline: { text: "Aplicação fora do ar", button: "Verificar de novo" },
};

const LOADING = {
  question: "Interpretando a pergunta e consultando o Bling…",
  orders: "Consultando os pedidos no Bling…",
  page: "Buscando a página…",
  total: "Percorrendo todas as páginas do período. Pode levar alguns segundos…",
};

function renderConnection({ status, message }) {
  const view = CONNECTION[status] ?? CONNECTION.idle;
  $("connection").dataset.status = status;
  $("connection-text").textContent = view.text;
  const help = message ?? view.help ?? "";
  $("connection-help").textContent = help;
  $("connection-help").hidden = !help || $("connection").hidden;
  $("connect").textContent = view.button ?? "";
  $("connect").hidden = !view.button;
}

function renderTotal(total) {
  const criteria = total.criterios;
  return el("section", { className: total.completo ? "panel total" : "panel total incomplete" },
    el("h3", { textContent: total.completo ? "Total do período" : "Total incompleto" }),
    total.completo ? null : el("p", { className: "warning", textContent: `${total.motivo_incompleto} Os números abaixo são parciais e não valem como total do período.` }),
    el("p", { className: "amount", textContent: formatMoney(total.valor) }),
    el("p", { textContent: `${total.quantidade} ${total.quantidade === 1 ? "pedido atendido" : "pedidos atendidos"} de ${total.pedidos_consultados} consultados` }),
    facts([
      ["Período", formatPeriod(total)],
      ["Situações incluídas", criteria.situacoes.join(", ")],
      ["Data usada", criteria.data],
      ["Valor usado", criteria.valor],
      ["Lojas", criteria.lojas],
    ]));
}

function facts(entries) {
  return el("dl", {}, ...entries.map(([term, value]) =>
    el("div", {}, el("dt", { textContent: term }), el("dd", { textContent: value }))));
}

function table(headers, rows) {
  const cell = (tag, { text, numeric, node }) =>
    el(tag, { className: numeric ? "numeric" : "", ...(node ? {} : { textContent: text }) }, node ?? null);
  return el("div", { className: "table" }, el("table", {},
    el("thead", {}, el("tr", {}, ...headers.map((header) => cell("th", header)))),
    el("tbody", {}, ...rows.map((row) => el("tr", {}, ...row.map((data) => cell("td", data)))))));
}

function renderPage(sales, place, { catalog, canTotal }, page, busy) {
  const title = place === "results" ? "page-title" : "listing-title";
  const count = page.quantidade === 1 ? "1 pedido" : `${page.quantidade} pedidos`;
  const heading = el("div", { className: "heading" },
    el("h3", { id: title, tabIndex: -1, textContent: `Pedidos de ${formatPeriod(page)}` }),
    el("p", { textContent: `Página ${page.pagina} · ${count} nesta página` }),
    canTotal
      ? el("button", { type: "button", className: "secondary", disabled: busy, textContent: "Calcular total do período", onclick: () => sales.calculateTotal(place) })
      : null);
  const orders = page.pedidos.length
    ? table(
      [{ text: "Número" }, { text: "Data" }, { text: "Situação" }, { text: "Total", numeric: true }, { text: "" }],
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
    : el("p", { className: "empty", textContent: page.pagina === 1 ? "Nenhum pedido registrado neste período." : "Esta página não tem pedidos." });
  const navigation = el("nav", { className: "pages", ariaLabel: "Páginas de pedidos" },
    el("button", { type: "button", className: "secondary", disabled: busy || page.pagina <= 1, textContent: "Página anterior", onclick: () => turnPage(sales.previousPage, place, title) }),
    el("button", { type: "button", className: "secondary", disabled: busy || !page.proxima_pagina, textContent: "Próxima página", onclick: () => turnPage(sales.nextPage, place, title) }),
    page.tem_mais === null && page.proxima_pagina
      ? el("span", { textContent: "O Bling não informou se há mais pedidos." }) : null);
  return el("section", { className: "card" }, heading, orders, navigation);
}

async function turnPage(action, place, title) {
  await action(place);
  $(title)?.focus();
}

function renderPlace(sales, place, prefix, state) {
  const { loading, page, total, error } = state[place];
  const busy = Boolean(state.results.loading || state.listing.loading);
  $(`${prefix}progress`).textContent = loading ? LOADING[loading] : "";
  $(`${prefix}error`).textContent = error ?? "";
  $(`${prefix}results`).replaceChildren(
    ...(total ? [renderTotal(total)] : []),
    ...(page ? [renderPage(sales, place, state, page, busy)] : []));
}

function renderControls({ connection, results, listing, asked, canTotal }) {
  const connected = connection.status === "connected";
  const blocked = Boolean(results.loading || listing.loading) || !connected;
  $("chat").dataset.empty = String(!asked && !results.error);
  $("asked").textContent = asked ?? "";
  $("answer").textContent = results.answer ?? "";
  $("question-form").setAttribute("aria-busy", String(results.loading === "question"));
  for (const id of ["ask", "list-orders", "period-total"]) $(id).disabled = blocked;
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
  if (detail.loading) return $("detail-body").replaceChildren(el("p", { textContent: "Carregando o pedido…" }));
  if (detail.error) return $("detail-body").replaceChildren(el("p", { className: "warning", textContent: detail.error }));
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
    // A pergunta só sai do campo com a resposta. Em uma falha, ela continua ali para outra tentativa.
    if (sales.state.results.answer !== null && field.value === sent) {
      field.value = "";
      left();
    }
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
  const period = () => ({ data_inicial: start.value, data_final: end.value });
  $("period-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (!$("list-orders").disabled) void sales.listOrders(period());
  });
  $("period-total").addEventListener("click", () => {
    if ($("period-form").reportValidity()) void sales.calculateTotal("listing", period());
  });
}

export function installSalesView(sales, { openChat, enterSends }) {
  $("connect").addEventListener("click", () =>
    sales.state.connection.status === "offline" ? sales.start() : sales.connect());
  installQuestion(sales, enterSends);
  installPeriod(sales);
  $("new-question").addEventListener("click", () => {
    openChat();
    sales.clearChat();
    $("question").focus();
  });
  $("detail").addEventListener("close", () => sales.state.detail.open && sales.closeDetail());
  $("detail-close").addEventListener("click", sales.closeDetail);

  let drawn = [];
  return (state) => {
    renderConnection(state.connection);
    renderControls(state);
    // Refazer a tabela só quando ela muda: abrir um detalhe não pode apagar o botão que receberá o foco de volta.
    const next = [state.results, state.listing, state.catalog, state.canTotal];
    if (next.some((value, index) => value !== drawn[index])) {
      drawn = next;
      renderPlace(sales, "results", "", state);
      renderPlace(sales, "listing", "listing-", state);
    }
    renderDetail(state);
  };
}
