// Os alertas da loja e, para o proprietário, as regras que os criam. Nada aqui sai do Teseu.

import { $, el, missing, moment } from "./ui.js";

export const KINDS = { nova_venda: "Venda nova", cancelamento: "Venda cancelada", valor_alto: "Venda de valor alto", pedido_parado: "Pedido parado" };
const ROLES = { proprietario: "Proprietário", administrador: "Administrador", gerente: "Gerente, nas unidades dele" };
const money = new Intl.NumberFormat("pt-BR", { style: "currency", currency: "BRL" });

function button(textContent, about, act, className = "secondary") {
  const made = el("button", { type: "button", className, textContent });
  if (about) made.setAttribute("aria-label", `${textContent}: ${about}`);
  made.addEventListener("click", act);
  return made;
}

function tag(textContent, tone) {
  const made = el("span", { className: "status-tag", textContent });
  made.dataset.tone = tone;
  return made;
}

function alertRow(one) {
  const about = [KINDS[one.tipo], one.numero ? `Pedido ${one.numero}` : "Pedido sem número", one.total === null ? null : money.format(Number(one.total)), one.unidade ?? "Sem unidade ligada", moment(one.aconteceu_em)];
  return el("li", {}, el("div", {},
    el("strong", { textContent: one.titulo }), one.alta ? tag("Prioridade alta", "bad") : null, one.visto ? null : tag("Novo", "on"),
    el("p", { textContent: about.filter(Boolean).join(" · ") }),
    one.outros ? el("p", { className: "hint", textContent: `E mais ${one.outros} no intervalo da regra.` }) : null));
}

function describe(version) {
  const limits = {
    valor_alto: () => `a partir de ${money.format(Number(version.valor_minimo))}`,
    pedido_parado: () => `sem mudança há ${version.minutos} minutos`,
  }[version.tipo]?.();
  return [
    [KINDS[version.tipo], limits].filter(Boolean).join(" "), version.unidade_nome ?? "todas as unidades", `para ${version.para.map((role) => ROLES[role]).join("; ")}`,
    version.intervalo_minutos ? `no máximo um a cada ${version.intervalo_minutos} minutos por unidade` : "sem intervalo entre alertas",
    version.termina_em ? `até ${moment(version.termina_em)}` : null,
  ].filter(Boolean).join(" · ");
}

function options(select, found, chosen) {
  select.append(...Object.entries(found).map(([value, textContent]) => el("option", { value, textContent })));
  if (chosen !== undefined) select.value = chosen;
  return select;
}

// O campo de data do navegador fala no horário do aparelho; o servidor guarda o instante.
const local = (iso) => iso ? new Date(new Date(iso).getTime() - new Date(iso).getTimezoneOffset() * 60_000).toISOString().slice(0, 16) : "";

const field = (label, control) => el("label", { className: "field" }, label, control);

// Uma versão nova. A que está em vigor continua até esta ser simulada e ativada.
function ruleForm(panel, units, rule, close) {
  const now = rule?.atual;
  const kind = options(el("select", { name: "tipo", disabled: Boolean(rule) }), KINDS, now?.tipo ?? "nova_venda");
  const amount = field("Valor mínimo, em reais", el("input", { name: "valor_minimo", type: "number", min: "0.01", step: "0.01", value: now?.valor_minimo ?? "" }));
  const minutes = field("Minutos sem mudança", el("input", { name: "minutos", type: "number", min: "5", max: "1440", value: now?.minutos ?? 30 }));
  const unit = options(el("select", { name: "unidade" }), { "": "Todas", ...Object.fromEntries(units.map(({ id, nome }) => [id, nome])) }, now?.unidade ?? "");
  const roles = Object.entries(ROLES).map(([value, label]) => el("label", { className: "choice" },
    el("input", { type: "checkbox", name: "para", value, checked: now ? now.para.includes(value) : value === "proprietario" }), ` ${label}`));
  const error = el("p", { className: "message warning", role: "alert" });
  const show = () => {
    amount.hidden = kind.value !== "valor_alto";
    minutes.hidden = kind.value !== "pedido_parado";
  };
  kind.addEventListener("change", show);
  show();
  const cancel = button("Cancelar", "", close);
  const form = el("form", { method: "post", ariaLabel: rule ? `Nova versão de ${now.titulo}` : "Regra nova" },
    field("Nome", el("input", { name: "titulo", maxLength: 80, required: true, autocomplete: "off", value: now?.titulo ?? "" })),
    field("Quando avisar", kind), amount, minutes, field("Unidade", unit),
    el("fieldset", {}, el("legend", { textContent: "Quem vê" }), ...roles),
    field("Prioridade", options(el("select", { name: "prioridade" }), { normal: "Normal", alta: "Alta" }, now?.prioridade ?? "normal")),
    field("Intervalo entre alertas da mesma unidade, em minutos", el("input", { name: "intervalo_minutos", type: "number", min: "0", max: "1440", required: true, value: now?.intervalo_minutos ?? 15 })),
    field("Vale até, no horário deste aparelho (opcional)", el("input", { name: "termina_em", type: "datetime-local", value: local(now?.termina_em) })),
    error, el("div", { className: "actions" }, el("button", { type: "submit", textContent: "Gravar versão" }), cancel));
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const { elements } = form;
    const para = [...form.querySelectorAll('[name="para"]:checked')].map((box) => box.value);
    const lacking = !para.length ? "Escolha quem vê o alerta." : kind.value === "valor_alto" && !elements.valor_minimo.value ? "Diga o valor mínimo." : "";
    error.textContent = lacking;
    if (lacking) return;
    const made = await panel.send("/painel/alertas/regras", {
      regra: rule?.regra ?? null, tipo: kind.value, titulo: elements.titulo.value, unidade: unit.value || null,
      valor_minimo: kind.value === "valor_alto" ? elements.valor_minimo.value : null, minutos: kind.value === "pedido_parado" ? Number(elements.minutos.value) : null,
      para, prioridade: elements.prioridade.value, intervalo_minutos: Number(elements.intervalo_minutos.value), termina_em: elements.termina_em.value ? new Date(elements.termina_em.value).toISOString() : null,
    }, { again: false });
    if (made) await panel.refresh();
    else error.textContent = panel.state.notice ?? "A regra não foi gravada.";
  });
  return form;
}

function ruleRow(one, panel, edit) {
  const { atual, em_vigor } = one;
  const waiting = em_vigor?.id !== atual.id;
  const simulated = el("div", { role: "status" });
  const activate = button("Ativar", atual.titulo, () => void panel.send("/painel/alertas/regras/ativacao", { versao: atual.id }), "");
  activate.hidden = !waiting || !atual.simulada;
  const simulate = button("Simular", atual.titulo, async () => {
    const found = await panel.send("/painel/alertas/regras/simulacao", { versao: atual.id }, { again: false });
    if (!found) return;
    simulated.replaceChildren(el("p", { textContent: `Estimativa: ${found.encontradas} vendas dos últimos ${found.dias} dias se encaixam como estão hoje, e até ${found.no_dia_mais_cheio} em um dia. ${found.sem_confirmacao} sem confirmação ficaram de fora.` }),
      found.exemplos.length ? el("p", { className: "hint", textContent: `Por exemplo: ${found.exemplos.join(", ")}.` }) : null);
    activate.hidden = !waiting;
  });
  return el("li", {}, el("div", {},
    el("strong", { textContent: atual.titulo }), em_vigor ? tag("Em vigor", "on") : tag("Parada", "wait"),
    el("p", { textContent: describe(atual) }),
    em_vigor && waiting ? el("p", { className: "hint", textContent: `A versão ${em_vigor.numero} está em vigor. A ${atual.numero}, acima, espera ser simulada e ativada.` }) : null,
    simulated),
  el("div", { className: "actions" }, simulate, activate, button("Editar", atual.titulo, () => edit(one)),
    em_vigor ? button("Parar", atual.titulo, () => void panel.send(`/painel/alertas/regras/${one.regra}/pausa`)) : button("Arquivar", atual.titulo, () => void panel.send(`/painel/alertas/regras/${one.regra}/arquivamento`))));
}

function manage(found, panel) {
  const place = el("div", {});
  const edit = (rule) => {
    place.replaceChildren(ruleForm(panel, found.unidades, rule, () => place.replaceChildren()));
    place.querySelector("[name=titulo]").focus();
  };
  return [
    el("h3", { textContent: "Regras" }),
    el("p", { textContent: found.regras.ligados ? "Os alertas estão ligados para a empresa." : "Os alertas estão desligados. Nenhuma regra cria nada." }),
    el("div", { className: "actions" },
      button(found.regras.ligados ? "Desligar todos" : "Ligar os alertas", "", () => void panel.send("/painel/alertas/ligacao", { ligados: !found.regras.ligados }), found.regras.ligados ? "danger" : ""),
      button("Regra nova", "", () => edit(null))),
    place,
    found.regras.regras.length ? el("ul", { className: "rows" }, ...found.regras.regras.map((one) => ruleRow(one, panel, edit))) : el("p", { className: "empty", textContent: "Nenhuma regra ainda." }),
    missing(found.regras.bloqueados),
  ];
}

export function alerts(found, _filters, panel) {
  const unseen = found.alertas.filter((one) => !one.visto).map((one) => one.id);
  return [
    found.ligados ? null : el("p", { className: "message", textContent: "Os alertas estão desligados nesta empresa." }),
    found.retidos ? el("p", { className: "message warning", textContent: `Outros ${found.retidos} passaram do limite por hora e não são listados. Reveja as regras.` }) : null,
    unseen.length ? el("div", { className: "actions" }, button("Marcar como vistos", "", () => void panel.send("/painel/alertas/vistos", { ids: unseen }))) : null,
    found.alertas.length ? el("ul", { className: "rows", id: "panel-alerts" }, ...found.alertas.map(alertRow)) : el("p", { className: "empty", textContent: "Nenhum alerta que ainda valha." }),
    ...(found.regras ? manage(found, panel) : []),
  ];
}

// A lista se atualiza sozinha só com a tela à vista e sem ninguém usando o que está nela.
export function keepFresh(panel, seconds = 60) {
  window.setInterval(() => {
    const report = $("panel-report");
    const busy = report.querySelector("form") || report.contains(document.activeElement);
    if (!busy && !$("panel").hidden && document.visibilityState === "visible") void panel.follow();
  }, seconds * 1000);
}
