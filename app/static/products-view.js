// Desenha a procura de produtos, o preço e o estoque de cada unidade.

import { formatInstant } from "./sales.js";
import { $, el } from "./ui.js";

// Cada situação é dita por extenso: um traço ou um zero esconderia a diferença entre elas.
const WITHOUT_AMOUNT = {
  desconhecido: "Saldo não informado pelo Bling",
  parcial: "Falta o saldo de algum depósito",
  sem_deposito: "Nenhum depósito ligado",
  indisponivel: "Estoque indisponível agora",
};
const amount = (value) => Number(value).toLocaleString("pt-BR", { maximumFractionDigits: 4 });

function available({ estado, disponivel }) {
  if (disponivel === null) return WITHOUT_AMOUNT[estado];
  return { zero: "Sem estoque disponível (0)", negativo: `Saldo negativo: ${amount(disponivel)}` }[estado] ?? `${amount(disponivel)} disponíveis`;
}

function priceText(price) {
  if (!price) return "Preço não informado";
  return `${Number(price.valor).toLocaleString("pt-BR", { style: "currency", currency: price.moeda })} · ${price.origem}`;
}

function deposit(item) {
  const others = [["físico", item.fisico], ["reservado", item.reservado]].filter(([, value]) => value !== null);
  const more = others.map(([name, value]) => ` · ${name}: ${amount(value)}`).join("");
  return el("li", { textContent: `${item.nome ?? "Depósito"} (${item.codigo}): ${available(item)}${more}` });
}

function product(item) {
  const { estoque } = item;
  const units = estoque.unidades.map(({ unidade, depositos, ...stock }) =>
    el("li", {}, el("strong", { textContent: `${unidade?.nome ?? "Sem unidade"}: ` }), available(stock), el("ul", {}, ...depositos.map(deposit))));
  return el("li", {}, el("div", {},
    el("strong", { textContent: item.descricao }),
    el("p", { textContent: `Código ${item.codigo ?? "não informado"} · ID ${item.id}${item.ativo === false ? " · Inativo no Bling" : ""}` }),
    el("p", { textContent: priceText(item.preco) }),
    el("p", { className: estoque.estado === "disponivel" ? "" : "warning", textContent: available(estoque) }),
    units.length ? el("details", {}, el("summary", { textContent: "Ver por unidade e depósito" }), el("ul", {}, ...units)) : null));
}

function results(products, page, busy) {
  const move = (textContent, onclick) => el("button", { type: "button", className: "secondary", textContent, onclick, disabled: busy });
  return [
    el("h3", { id: "products-results-title", tabIndex: -1, textContent: page.produtos.length ? `Produtos · página ${page.pagina}` : "Nenhum produto encontrado" }),
    page.simulada ? el("p", { className: "warning", textContent: "Dados simulados, só para demonstração." }) : null,
    page.defasado ? el("p", { className: "warning", textContent: `Estes saldos são antigos: o Bling os informou em ${formatInstant(page.estoque_em)}.` }) : null,
    ...page.avisos.map((textContent) => el("p", { textContent })),
    page.produtos.length ? el("p", { className: "hint", textContent: `Estoque: ${page.escopo}${page.estoque_em ? ` · informado em ${formatInstant(page.estoque_em)}` : ""}. A soma conta cada depósito uma vez.` }) : null,
    el("ul", { className: "rows" }, ...page.produtos.map(product)),
    el("div", { className: "actions" },
      page.pagina > 1 ? move("Página anterior", () => products.previous()) : null,
      page.tem_mais ? move("Próxima página", () => products.next()) : null),
  ].filter(Boolean);
}

export function installProductsView(products) {
  const form = $("products-form");
  let drawn = null;
  let units = null;

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const { busca, por, unidade } = form.elements;
    if (products.state.loading || !busca.value.trim()) return;
    await products.search({ busca: busca.value.trim(), por: por.value, unidade: unidade.value });
    $("products-results-title")?.focus();
  });

  return {
    forget() {
      form.reset();
    },
    render({ status, page, loading, error }) {
      $("products-loading").textContent = loading ? "Consultando…" : "";
      $("products-error").textContent = error ?? "";
      $("products-unavailable").hidden = !status || status.disponivel;
      $("products-unavailable").textContent = status?.motivo ?? "";
      form.hidden = !status?.disponivel;
      form.querySelector("button").disabled = loading;
      if (status !== units) {
        units = status;
        const options = (status?.unidades ?? []).map(({ id, nome }) => el("option", { value: id, textContent: nome }));
        $("products-unit").replaceChildren(el("option", { value: "", textContent: "Todas ao meu alcance" }), ...options);
      }
      const next = page && [page, loading];
      if (next?.[0] === drawn?.[0] && next?.[1] === drawn?.[1]) return;
      drawn = next;
      $("products-list").replaceChildren(...(page ? results(products, page, loading) : []));
    },
  };
}
