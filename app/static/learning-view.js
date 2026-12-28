// Desenha as recomendações aprendidas: análises, pares com os números deles, decisões, publicações e o ensaio.

import { ready } from "./learning.js";
import { $, el, moment } from "./ui.js";

// Por que uma análise não teve resultado. O motivo vem do servidor; a frase, daqui.
export const REFUSALS = {
  sem_fonte: "este servidor não tem vendas passadas para analisar",
  historico_incompleto: "a fonte não garante ter todas as vendas do período",
  historico_mudou: "o mesmo pedido veio de dois jeitos",
  historico_incerto: "pedidos demais com dados duvidosos",
  historico_grande_demais: "há vendas demais para uma análise só",
  poucas_vendas: "há poucas vendas para concluir algo",
  leitura_falhou: "a leitura das vendas falhou",
  regra_mudou: "as regras de negócio mudaram durante a análise, ou não se aplicam a esta conta",
  conexao_mudou: "a conexão com o Bling mudou",
  unidade_mudou: "as lojas da unidade mudaram durante a análise",
  acesso_encerrado: "quem pediu deixou de poder ver o resultado",
};
export const LEFT_OUT = {
  nao_conta: "não contam como venda",
  devolvido: "devolvidos por inteiro",
  itens_demais: "com itens demais",
  situacao_desconhecida: "em uma situação desconhecida",
  item_sem_produto: "com um item sem produto",
  dados_estranhos: "com dados estranhos",
  sem_loja: "sem a loja",
};
const STATES = { waiting: ["Na fila", "wait"], running: ["Em andamento", "wait"], done: ["Pronta", "on"], refused: ["Sem resultado", "bad"] };
const COMPATIBILITY = { unknown: "compatibilidade não confirmada", confirmed: "compatibilidade confirmada", incompatible: "incompatível" };
const VERDICTS = {
  amostra_insuficiente: "Amostra insuficiente: não dá para concluir.",
  inconclusivo: "Inconclusivo: a diferença pode ser acaso.",
  mais_compras: "Na loja inventada, o grupo que recebeu a oferta comprou mais.",
  menos_compras: "Na loja inventada, o grupo que recebeu a oferta comprou menos.",
};

const count = (value) => value.toLocaleString("pt-BR");
const share = (value) => (value === null ? "não se aplica" : value.toLocaleString("pt-BR", { style: "percent", maximumFractionDigits: 1 }));
const times = (value) => (value === null ? "não se aplica" : `${value.toLocaleString("pt-BR", { maximumFractionDigits: 2 })}×`);
// Só o dia: sem o fuso, uma data vira a véspera.
const day = (value) => value.split("-").reverse().join("/");
const product = ({ descricao, codigo, id }) => `${descricao} (${codigo ? `código ${codigo}` : `ID ${id}`})`;
const who = (name) => name ?? "alguém que saiu";
const place = (run) => run.unidade?.nome ?? "Empresa toda";

function tag(textContent, tone) {
  const node = el("span", { className: "status-tag", textContent });
  node.dataset.tone = tone;
  return node;
}

function table(label, heads, rows) {
  return el("div", { className: "table", role: "region", ariaLabel: label, tabIndex: 0 }, el("table", {},
    el("thead", {}, el("tr", {}, ...heads.map((textContent) => el("th", { scope: "col", textContent })))),
    el("tbody", {}, ...rows.map(([name, ...cells]) => el("tr", {}, el("th", { scope: "row", textContent: name }), ...cells.map((textContent) => el("td", { textContent })))))));
}

const numbers = (name, one) => [name, count(one.cestas), count(one.com_x), count(one.com_y), count(one.juntos), share(one.confianca), share(one.popularidade), times(one.lift)];

function summary({ resumo, criterios, regra }) {
  const out = Object.entries(resumo.fora).map(([why, many]) => `${count(many)} ${LEFT_OUT[why] ?? why}`);
  return [
    `${count(resumo.pedidos)} pedidos lidos. Os pares foram procurados em ${count(resumo.cestas)} vendas, até ${day(resumo.descoberta_ate)}, e conferidos nas ${count(resumo.cestas_depois)} seguintes.`,
    out.length ? `Fora da conta: ${out.join("; ")}.` : null,
    `Mínimos de piloto, ainda não decididos pela loja: ${criterios.cestas_minimas} vendas, ${criterios.juntos_minimo} vezes juntos em ${criterios.semanas_minimas} semanas diferentes, ${share(criterios.confianca_minima)} de confiança e ${times(criterios.lift_minimo)} o acaso.`,
    `O que conta como venda: regras de negócio, ${regra ? `versão ${regra}` : "as iniciais do Teseu"}.`,
  ].filter(Boolean).map((textContent) => el("p", { textContent }));
}

function decisionText({ aceito, titulo, compatibilidade, evidencia, motivo, por, em }) {
  const what = aceito ? `Aceito como “${titulo}”, ${COMPATIBILITY[compatibilidade]}${evidencia ? `: ${evidencia}` : ""}` : `Rejeitado: ${motivo}`;
  return `${what} — ${who(por)}, ${moment(em)}`;
}

export function installLearningView(learning, { confirm = (text) => window.confirm(text) } = {}) {
  const form = $("learning-form");
  const { elements } = form;
  let deciding = null;
  let drawn = null;

  const button = (textContent, onclick, className = "secondary") => el("button", { type: "button", className, textContent, onclick, disabled: learning.state.loading });

  function currentCard({ em_vigor: current, ligado }) {
    if (!current) return [el("p", { className: "empty", textContent: "Nenhuma regra aprendida em vigor. Valem só as escritas à mão." })];
    return [
      el("p", {}, el("strong", { textContent: `Publicação ${current.numero}` }), tag(ligado ? "Em vigor" : "Ignorada: recurso desligado", ligado ? "on" : "wait")),
      el("p", { textContent: `${count(current.regras)} ${current.regras === 1 ? "regra" : "regras"}, por ${who(current.publicada_por)} em ${moment(current.publicada_em)}.` }),
      el("div", { className: "actions" }, button("Tirar de vigor", () => confirm("Tirar de vigor todas as regras aprendidas? As escritas à mão continuam valendo.") && void learning.revert(), "danger")),
    ];
  }

  function runRow(run, shown) {
    const failed = run.estado === "refused";
    return el("li", {}, el("div", {},
      el("p", {}, el("strong", { textContent: `${place(run)}, ${day(run.inicio)} a ${day(run.fim)}` }), tag(...STATES[run.estado])),
      run.simulada ? el("p", { className: "warning", textContent: "Vendas inventadas: os números não são da loja." }) : null,
      el("p", { textContent: `Fonte: ${run.fonte}. Pedida por ${who(run.pedida_por)} em ${moment(run.pedida_em)}.` }),
      failed ? el("p", { textContent: `Sem resultado: ${REFUSALS[run.motivo] ?? run.motivo}.` }) : null),
    el("div", { className: "actions" }, run.estado === "done" && run.id !== shown ? button("Ver pares", () => void learning.show(run)) : null));
  }

  function pairRow(pair, on) {
    const { produto_x: x, produto_y: y, decisao } = pair;
    return el("li", {}, el("div", {},
      el("p", {}, el("strong", { textContent: `Quem leva ${product(x)} costuma levar ${product(y)}` })),
      pair.regra_manual ? el("p", { className: "warning", textContent: "Já existe uma regra escrita à mão com este par. Ela não é trocada, e o par não pode ser publicado." }) : null,
      table(`Números de ${x.descricao} e ${y.descricao}`, ["Período", "Vendas", "Com o primeiro", "Com o segundo", "Com os dois", "Confiança", "O segundo em geral", "Vezes o acaso"],
        [numbers("Descoberta", pair.descoberta), numbers("Conferência", pair.depois)]),
      el("p", { className: "hint", textContent: `Juntos em ${pair.semanas} semanas diferentes. Margem: desconhecida.` }),
      el("p", { textContent: decisao ? decisionText(decisao) : "Ninguém decidiu sobre este par." })),
    el("div", { className: "actions" }, on ? button(decisao ? "Mudar decisão" : "Decidir", () => learning.decide(pair)) : null));
  }

  function detailsCard(details, { ligado, regra_atual: rule }) {
    const { analise: run, pares } = details;
    if (!run.resumo) return [];
    const go = ready(details).length;
    const waiting = pares.filter(({ decisao }) => decisao?.aceito).length - go;
    return [
      el("h4", { textContent: `Pares de ${place(run)}, ${day(run.inicio)} a ${day(run.fim)}` }),
      ...summary(run),
      run.regra === rule ? null : el("p", { className: "warning", textContent: "As regras de negócio mudaram depois desta análise. Peça outra para usar as de agora." }),
      run.conexao_atual ? null : el("p", { className: "warning", textContent: "A empresa conectou de novo ao Bling depois desta análise. Ela não pode ser publicada: peça outra." }),
      pares.length ? el("ul", { className: "rows" }, ...pares.map((pair) => pairRow(pair, ligado && run.conexao_atual)))
        : el("p", { className: "empty", textContent: "Nenhum par passou dos mínimos. Nada a sugerir com estas vendas." }),
      waiting ? el("p", { textContent: `${waiting} ${waiting === 1 ? "par aceito espera" : "pares aceitos esperam"} a confirmação da compatibilidade, e não ${waiting === 1 ? "vai" : "vão"} na publicação.` }) : null,
      go && ligado && run.conexao_atual ? el("div", { className: "actions" }, button(`Publicar ${go} ${go === 1 ? "regra" : "regras"}`, () =>
        confirm(`Publicar ${go} ${go === 1 ? "regra" : "regras"}? No lugar das aprendidas em vigor, se houver. As escritas à mão não mudam.`) && void learning.publish(), "")) : null,
    ].filter(Boolean);
  }

  const formerRow = (one, on) => el("li", {},
    el("p", { textContent: `Publicação ${one.numero}: ${count(one.regras)} ${one.regras === 1 ? "regra" : "regras"}, de ${moment(one.publicada_em)} a ${moment(one.terminou_em)}, por ${who(one.publicada_por)}.` }),
    el("div", { className: "actions" }, on ? button("Voltar a esta", () => confirm(`Voltar às regras da publicação ${one.numero}? Os produtos são conferidos de novo no Bling.`) && void learning.restore(one)) : null));

  function rehearsalCard(one) {
    const arm = (name, { blocos, oportunidades, vistas, mantidas, taxa }) => [name, count(blocos), count(oportunidades), count(vistas), count(mantidas), share(taxa)];
    return [
      el("p", { className: "warning", textContent: "Ensaio com uma loja inventada. Nenhum cliente participou, e nada aqui diz quanto a loja venderia a mais." }),
      table("Ensaio do experimento", ["Grupo", "Blocos sorteados", "Oportunidades", "Avisos vistos", "Compras mantidas", "Taxa"], [arm("Com oferta", one.oferta), arm("Controle", one.controle)]),
      el("p", { textContent: VERDICTS[one.resultado] }),
      one.diferenca === null ? null : el("p", { textContent: `Diferença de ${share(one.diferenca)}, entre ${share(one.minimo)} e ${share(one.maximo)}. A plantada foi ${share(one.efeito_plantado)}.` }),
      el("p", { textContent: "Margem: desconhecida." }),
    ];
  }

  function adapt() {
    const accepted = elements.decisao.value === "aceitar";
    $("learning-accepting").hidden = !accepted;
    $("learning-rejecting").hidden = accepted;
    elements.titulo.required = accepted;
    elements.motivo.required = !accepted;
  }

  function fill({ produto_x: x, produto_y: y, decisao }) {
    form.reset();
    $("learning-form-title").textContent = `${x.descricao} → ${y.descricao}`;
    elements.titulo.value = decisao?.titulo ?? `${x.descricao} com ${y.descricao}`.slice(0, 80);
    if (decisao) {
      elements.decisao.value = decisao.aceito ? "aceitar" : "rejeitar";
      elements.compatibilidade.value = decisao.compatibilidade === "confirmed" ? "confirmed" : "unknown";
      elements.evidencia.value = decisao.evidencia ?? "";
      elements.motivo.value = decisao.motivo ?? "";
      elements.estoque_minimo.value = decisao.estoque_minimo;
      elements.prioridade.value = decisao.prioridade;
    }
    adapt();
  }

  elements.decisao.addEventListener("change", adapt);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (learning.state.loading) return;
    const aceito = elements.decisao.value === "aceitar";
    const text = (name) => elements[name].value.trim() || null;
    const saved = await learning.save(aceito
      ? { aceito, titulo: text("titulo"), compatibilidade: elements.compatibilidade.value, evidencia: text("evidencia"), estoque_minimo: elements.estoque_minimo.value, prioridade: Number(elements.prioridade.value) }
      : { aceito, motivo: text("motivo") });
    if (saved) $("learning-title").focus();
  });
  $("learning-cancel").addEventListener("click", () => {
    learning.decide(null);
    $("learning-title").focus();
  });
  $("learning-ask").addEventListener("submit", (event) => {
    event.preventDefault();
    void learning.ask($("learning-unit").value || null);
  });
  $("learning-refresh").addEventListener("click", () => void learning.refresh());
  $("learning-rehearse").addEventListener("click", () => void learning.rehearse());

  return {
    forget() {
      form.reset();
      drawn = deciding = null;
      for (const id of ["learning-current", "learning-runs", "learning-details", "learning-former", "learning-rehearsal", "learning-unit"]) $(id).replaceChildren();
    },
    render({ view, details, deciding: chosen, rehearsal, loading, error }) {
      $("learning-loading").textContent = loading ? "Carregando…" : "";
      $("learning-error").textContent = error ?? "";
      for (const id of ["learning-save", "learning-send", "learning-refresh", "learning-rehearse"]) $(id).disabled = loading;
      form.hidden = !chosen;
      $("learning-ask").hidden = !view || view.motivo !== null;
      $("learning-why").hidden = !view?.motivo;
      $("learning-why").textContent = view?.motivo ?? "";
      $("learning-rehearse").hidden = !view?.ligado;
      if (chosen !== deciding) {
        deciding = chosen;
        if (chosen) {
          fill(chosen);
          elements.decisao.focus();
        }
      }
      const next = JSON.stringify([view, details, rehearsal, loading]);
      if (!view || next === drawn) return;
      drawn = next;
      const unit = $("learning-unit").value;
      $("learning-unit").replaceChildren(el("option", { value: "", textContent: "Empresa toda" }), ...view.unidades.map(({ id, nome }) => el("option", { value: id, textContent: nome })));
      $("learning-unit").value = unit;
      $("learning-current").replaceChildren(...currentCard(view).filter(Boolean));
      $("learning-runs").replaceChildren(view.analises.length
        ? el("ul", { className: "rows" }, ...view.analises.map((run) => runRow(run, details?.analise.id)))
        : el("p", { className: "empty", textContent: "Nenhuma análise ainda." }));
      $("learning-details").hidden = !details;
      $("learning-details").replaceChildren(...(details ? detailsCard(details, view) : []));
      const former = view.publicacoes.filter(({ terminou_em: over }) => over);
      $("learning-former").replaceChildren(...(former.length ? [el("details", {}, el("summary", { textContent: "Publicações anteriores" }), el("ul", { className: "rows" }, ...former.map((one) => formerRow(one, view.ligado))))] : []));
      $("learning-rehearsal").hidden = !rehearsal;
      $("learning-rehearsal").replaceChildren(...(rehearsal ? rehearsalCard(rehearsal).filter(Boolean) : []));
    },
  };
}
