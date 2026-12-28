// Desenha a Central de Operações: a situação dos avisos, as contagens, os filtros e as vendas acompanhadas.

import { NO_SELLER, STOPPED, idleMinutes, isStopped, select } from "./operations.js";
import { formatInstant, formatMoney } from "./sales.js";
import { $, el } from "./ui.js";

const STAGES = {
  aberta: ["Aberta", "on"], finalizada: ["Finalizada", ""], cancelada: ["Cancelada", "bad"],
  excluida: ["Excluída no Bling", "bad"], desconhecida: ["Situação sem regra", "wait"],
};
const COUNTS = { todas: "Todas", aberta: "Abertas", [STOPPED]: "Paradas", finalizada: "Finalizadas", cancelada: "Canceladas", excluida: "Excluídas", desconhecida: "Sem regra" };
const SELLERS = { sem_vendedor: "Sem vendedor", nao_informado: "Vendedor não informado" };
const FEED = {
  desligados: "Os avisos do Bling estão desligados. As vendas só aparecem por conferência, com atraso.",
  confirmar: "A empresa conectou de novo ao Bling. Os avisos só voltam quando o proprietário cadastrar o endereço outra vez.",
};
const ORIGIN = { aviso: "por um aviso do Bling", conferencia: "pela conferência no Bling" };

function lasting(minutes) {
  if (minutes < 1) return "agora há pouco";
  if (minutes < 60) return `há ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  return hours < 48 ? `há ${hours} h${minutes % 60 && hours < 10 ? ` ${minutes % 60} min` : ""}` : `há ${Math.floor(hours / 24)} dias`;
}

function sellerText({ estado, nome, codigo }) {
  if (estado === "identificado") return nome;
  return SELLERS[estado] ?? `Vendedor ${codigo} do Bling, sem pessoa ligada`;
}

function unitText({ unidade }) {
  return unidade?.nome ?? "Sem unidade ligada";
}

const quantity = (value) => (value === null ? "?" : Number(value).toLocaleString("pt-BR", { maximumFractionDigits: 4 }));

function item({ codigo, descricao, quantidade, valor }) {
  return el("li", { textContent: `${quantity(quantidade)} × ${descricao ?? "Item sem descrição"}${codigo ? ` (${codigo})` : ""} · ${formatMoney(valor)}` });
}

function source({ fonte }) {
  const notes = [];
  if (!fonte.conectada) notes.push("A empresa não está conectada ao Bling: nada novo chega até ela conectar.");
  else if (FEED[fonte.avisos]) notes.push(FEED[fonte.avisos]);
  if (fonte.esperando_desde) notes.push(`Há avisos esperando resposta desde ${formatInstant(fonte.esperando_desde)}. A lista pode estar atrasada.`);
  if (fonte.sem_regra_de_abertas) notes.push("Ninguém definiu quais situações são de pedidos em aberto. Até lá, nenhuma venda aparece como aberta.");
  return notes.map((textContent) => el("p", { className: "warning", textContent }));
}

export function installOperationsView(operations) {
  const form = $("operations-form");
  const limit = $("operations-limit");
  const chosen = { unidade: "", vendedor: "", etapa: "", texto: "" };
  const opened = new Set(); // os detalhes abertos continuam abertos quando a lista muda
  let listed = "";
  let drawn = "";
  let settled = null;

  function saleRow(sale, now, minutes, asked) {
    const [label, tone] = STAGES[sale.etapa];
    const idle = idleMinutes(sale, now);
    const stopped = isStopped(sale, now, minutes);
    const tag = (textContent, tone) => {
      const node = el("span", { className: "status-tag", textContent });
      if (tone) node.dataset.tone = tone;
      return node;
    };
    const more = el("details", { open: opened.has(sale.id) },
      el("summary", { textContent: "Itens e conferência" }),
      sale.itens.length ? el("ul", {}, ...sale.itens.map(item)) : el("p", { textContent: "Itens ainda não lidos." }),
      el("p", { textContent: `Última mudança em ${formatInstant(sale.movimento_em)}, ${ORIGIN[sale.movimento_por]}.` }),
      el("p", { textContent: sale.conferida_em ? `Lida no Bling em ${formatInstant(sale.conferida_em)}.` : "Ainda não lida no Bling." }),
      sale.etapa === "excluida" ? null : el("button", { type: "button", className: "secondary", textContent: "Conferir de novo no Bling", onclick: () => void operations.check(sale.id) }),
      el("p", { role: "status", textContent: asked ?? "" }));
    more.addEventListener("toggle", () => (more.open ? opened.add(sale.id) : opened.delete(sale.id)));
    more.dataset.sale = sale.id;
    return el("li", {}, el("div", {},
      el("p", { className: "sale-title" },
        el("strong", { textContent: sale.numero ? `Pedido ${sale.numero}` : "Pedido sem número lido" }),
        tag(label, tone),
        stopped ? tag(`Parada ${lasting(idle)}`, "wait") : null),
      el("p", { textContent: [unitText(sale), sellerText(sale.vendedor), sale.situacao && `no Bling: ${sale.situacao}`].filter(Boolean).join(" · ") }),
      sale.duvida ? el("p", { className: "warning", textContent: sale.duvida }) : null,
      more),
    el("div", { className: "sale-amount" },
      el("strong", { textContent: formatMoney(sale.total) }),
      stopped ? null : el("p", { textContent: `Mudou ${lasting(idle)}` })));
  }

  function options(id, first, found, without) {
    const names = [...found].sort((one, other) => one[1].localeCompare(other[1], "pt-BR"));
    $(id).replaceChildren(
      el("option", { value: "", textContent: first }),
      ...names.map(([value, textContent]) => el("option", { value, textContent })),
      ...(without ? [el("option", { value: NO_SELLER, textContent: without })] : []),
    );
  }

  // Quem estava escolhido some da lista quando não há mais vendas dele: o filtro volta para "todas".
  function listChoices({ vendas }) {
    const units = new Map(vendas.filter((sale) => sale.unidade).map(({ unidade }) => [unidade.id, unidade.nome]));
    const people = new Map(vendas.filter((sale) => sale.vendedor.id).map(({ vendedor }) => [vendedor.id, vendedor.nome]));
    const loose = [vendas.some((sale) => !sale.unidade), vendas.some((sale) => !sale.vendedor.id)];
    const next = JSON.stringify([[...units].sort(), [...people].sort(), loose]);
    if (next === listed) return;
    listed = next;
    options("operations-unit", "Todas", units, loose[0] && "Sem unidade ligada");
    options("operations-seller", "Todos", people, loose[1] && "Sem vendedor identificado");
    for (const [id, name] of [["operations-unit", "unidade"], ["operations-seller", "vendedor"]]) {
      $(id).value = chosen[name];
      if ($(id).selectedIndex < 0) $(id).value = chosen[name] = "";
    }
  }

  function draw() {
    const { view, asked } = operations.state;
    if (!view) return;
    const now = operations.now();
    const { counts, shown } = select(view, chosen, now);
    const { agora, cursor, fonte, ...rest } = view;
    const { ultimo_aviso_em, ultima_consulta_em, ...feed } = fonte;
    const next = JSON.stringify([rest, feed, asked, chosen, Math.floor(now / 60000)]); // perguntar de novo não redesenha
    if (next === drawn) return;
    drawn = next;
    listChoices(view);
    const focused = document.activeElement?.closest?.("[data-sale]")?.dataset.sale;
    const button = document.activeElement?.tagName === "BUTTON";
    const stage = document.activeElement?.dataset?.stage;
    $("operations-counts").replaceChildren(...Object.entries(COUNTS).filter(([name]) => counts[name] || ["todas", "aberta", STOPPED].includes(name) || name === chosen.etapa).map(([name, label]) => {
      const value = name === "todas" ? "" : name;
      const node = el("button", { type: "button", className: "secondary", textContent: `${label}: ${counts[name] ?? 0}`, onclick: () => { chosen.etapa = value; draw(); } });
      node.dataset.stage = name;
      node.setAttribute("aria-pressed", String(chosen.etapa === value));
      return node;
    }));
    $("operations-source").replaceChildren(...source(view));
    $("operations-list").replaceChildren(
      ...(view.incompleta ? [el("p", { className: "warning", textContent: `Há vendas demais para uma tela. Aparecem as ${view.vendas.length} mais recentes, e as contagens são só delas.` })] : []),
      shown.length
        ? el("ul", { className: "rows" }, ...shown.map((sale) => saleRow(sale, now, view.inativa_apos_minutos, asked[sale.id])))
        : el("p", { textContent: view.vendas.length ? "Nenhuma venda com estes filtros." : "Nenhuma venda registrada nas últimas 24 horas. Uma venda só aparece depois de salva no Bling." }),
    );
    // A lista foi refeita: quem usa o teclado continua onde estava.
    if (stage) $("operations-counts").querySelector(`[data-stage="${stage}"]`)?.focus();
    if (focused) $("operations-list").querySelector(`[data-sale="${focused}"] ${button ? "button" : "summary"}`)?.focus();
  }

  form.addEventListener("submit", (event) => event.preventDefault());
  form.addEventListener("input", () => {
    const { unidade, vendedor, texto } = form.elements;
    Object.assign(chosen, { unidade: unidade.value, vendedor: vendedor.value, texto: texto.value });
    draw();
  });
  $("operations-refresh").addEventListener("click", () => void operations.refresh());
  limit.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (await operations.changeLimit(Number(limit.elements.minutos.value))) $("operations-saved").textContent = "Prazo salvo.";
  });
  setInterval(draw, 30000); // "há 5 min" envelhece sem perguntar nada ao servidor

  return {
    forget() {
      Object.assign(chosen, { unidade: "", vendedor: "", etapa: "", texto: "" });
      form.reset();
      opened.clear();
      listed = drawn = "";
      settled = null;
      for (const id of ["operations-counts", "operations-source", "operations-list", "operations-unit", "operations-seller"]) $(id).replaceChildren();
      for (const id of ["operations-saved", "operations-when", "operations-lost"]) $(id).textContent = "";
    },
    render({ view, loading, error, lost }) {
      $("operations-loading").textContent = loading && !view ? "Carregando…" : "";
      $("operations-error").textContent = error ?? "";
      $("operations-refresh").disabled = loading;
      $("operations-lost").textContent = lost && view
        ? `O Teseu não responde desde ${formatInstant(lost)}. Esta é a última lista confirmada; a página continua tentando.`
        : "";
      form.hidden = limit.hidden = !view;
      if (!view) return;
      limit.hidden = !view.pode_configurar;
      if (settled !== view.inativa_apos_minutos) {
        settled = view.inativa_apos_minutos;
        limit.elements.minutos.value = settled;
      }
      const { ultimo_aviso_em: warned, ultima_consulta_em: read } = view.fonte;
      $("operations-when").textContent = `Lista confirmada em ${formatInstant(view.agora)}. Último aviso do Bling: ${warned ? formatInstant(warned) : "nenhum"}. Última leitura no Bling: ${read ? formatInstant(read) : "nenhuma"}.`;
      draw();
    },
  };
}
