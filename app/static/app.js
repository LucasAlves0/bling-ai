import { createSession, formatDate, formatMoney, formatPeriod, statusLabel } from "./session.js";

const $ = (id) => document.getElementById(id);

// Os textos do Bling entram sempre como texto, nunca como HTML.
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children.filter((child) => child !== null));
  return node;
}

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
  page: "Buscando a página…",
  total: "Percorrendo todas as páginas do período. Pode levar alguns segundos…",
};

const session = createSession({ fetch: window.fetch.bind(window), onChange: render });

function renderConnection({ status, message }) {
  const view = CONNECTION[status] ?? CONNECTION.idle;
  $("connection").dataset.status = status;
  $("connection-text").textContent = view.text;
  const help = message ?? view.help ?? "";
  $("connection-help").textContent = help;
  $("connection-help").hidden = !help;
  $("connect").textContent = view.button ?? "";
  $("connect").hidden = !view.button;
}

function renderTotal(total) {
  const criteria = total.criterios;
  return el("section", { className: total.completo ? "total" : "total incomplete" },
    el("h2", { textContent: total.completo ? "Total do período" : "Total incompleto" }),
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

function renderPage(page, catalog, busy) {
  const count = page.quantidade === 1 ? "1 pedido" : `${page.quantidade} pedidos`;
  const heading = el("div", { className: "page-heading" },
    el("h2", { id: "page-title", tabIndex: -1, textContent: `Pedidos de ${formatPeriod(page)}` }),
    el("p", { textContent: `Página ${page.pagina} · ${count} nesta página` }),
    el("button", { type: "button", className: "secondary", disabled: busy, textContent: "Calcular total do período", onclick: session.calculateTotal }));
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
            ariaLabel: `Ver detalhe do pedido ${order.numero ?? ""}`, onclick: () => session.openDetail(order.id),
          }),
        },
      ]))
    : el("p", { className: "empty", textContent: page.pagina === 1 ? "Nenhum pedido registrado neste período." : "Esta página não tem pedidos." });
  const navigation = el("nav", { ariaLabel: "Páginas de pedidos" },
    el("button", { type: "button", className: "secondary", disabled: busy || page.pagina <= 1, textContent: "Página anterior", onclick: () => turnPage(session.previousPage) }),
    el("button", { type: "button", className: "secondary", disabled: busy || !page.proxima_pagina, textContent: "Próxima página", onclick: () => turnPage(session.nextPage) }),
    page.tem_mais === null && page.proxima_pagina
      ? el("span", { textContent: "O Bling não informou se há mais pedidos." }) : null);
  return el("section", {}, heading, orders, navigation);
}

async function turnPage(action) {
  await action();
  $("page-title")?.focus();
}

function renderResults({ results, catalog, connection }) {
  const { loading, answer, page, total, error } = results;
  $("ask").disabled = Boolean(loading) || connection.status !== "connected";
  $("ask-hint").hidden = connection.status === "connected";
  $("progress").textContent = loading ? LOADING[loading] : "";
  $("answer").textContent = answer ?? "";
  $("error").textContent = error ?? "";
  $("results").replaceChildren(
    ...(total ? [renderTotal(total)] : []),
    ...(page ? [renderPage(page, catalog, Boolean(loading))] : []));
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

function render(state) {
  renderConnection(state.connection);
  renderResults(state);
  renderDetail(state);
}

function lastDays(days) {
  const format = (date) => date.toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit", year: "numeric" });
  const end = new Date();
  const start = new Date(end);
  start.setDate(end.getDate() - days + 1);
  return `${format(start)} e ${format(end)}`;
}

$("connect").addEventListener("click", () =>
  session.state.connection.status === "offline" ? session.start() : session.connect());
$("question-form").addEventListener("submit", (event) => {
  event.preventDefault();
  if (!$("ask").disabled) session.ask($("question").value);
});
for (const [id, start] of [["example-orders", "Quais pedidos foram registrados"], ["example-total", "Qual o total de vendas"]]) {
  $(id).addEventListener("click", () => {
    $("question").value = `${start} entre ${lastDays(7)}?`;
    $("question").focus();
  });
}
$("detail").addEventListener("close", () => session.state.detail.open && session.closeDetail());
$("detail-close").addEventListener("click", session.closeDetail);

render(session.state);
session.start();
