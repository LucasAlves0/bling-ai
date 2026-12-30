// Desenha a administração: a equipe, as unidades, os vínculos, as integrações e o registro do que foi feito.

import { installAssistantView } from "./assistant-view.js";
import { installRulesView } from "./rules-view.js";
import { $, ROLES, el, icon, initials, moment, release, spaced, busy as wait } from "./ui.js";

const SECTIONS = ["people", "invitations", "units", "links", "computers", "integrations", "rules", "assistant", "trail"];
const NEEDS_UNIT = new Set(["manager", "seller"]);
const PROTECTED = new Set(["owner", "admin", "manager"]); // perfis que exigem a verificação em duas etapas
const EXTRAS = { custos: new Set(["admin", "manager"]), curadoria: new Set(["admin", "manager", "seller"]) };
const EXTRA_NAMES = { custos: "ver custos e margens", curadoria: "fazer a curadoria de conteúdos" };

const INVITATIONS = {
  pending: "Aguardando a pessoa",
  expired: "Venceu. Reenvie para gerar outro link",
  withdrawn: "Não vale mais, porque algo mudou na empresa. Reenvie ou cancele",
};
const DELIVERIES = {
  waiting: "e-mail na fila de envio",
  sent: "e-mail enviado",
  failed: "o e-mail não pôde ser enviado",
  unknown: "não sabemos se o e-mail foi enviado",
};
export const ACTIONS = {
  "company.created": "Empresa criada",
  "company.restored": "Dados restaurados de um backup",
  "activation.issued": "Ativação do proprietário emitida",
  "activation.reissued": "Ativação do proprietário reenviada",
  "activation.cancelled": "Ativação do proprietário cancelada",
  "activation.accepted": "Ativação do proprietário aceita",
  "unit.created": "Unidade criada",
  "unit.renamed": "Unidade renomeada",
  "unit.deactivated": "Unidade desativada",
  "invitation.issued": "Convite emitido",
  "invitation.cancelled": "Convite cancelado",
  "invitation.reissued": "Convite reenviado",
  "invitation.accepted": "Convite aceito",
  "membership.created": "Entrada na empresa",
  "membership.reactivated": "Volta à empresa",
  "membership.changed": "Acesso alterado",
  "membership.deactivated": "Acesso encerrado",
  "membership.units_changed": "Unidades da pessoa alteradas",
  "membership.permissions_changed": "Permissões adicionais alteradas",
  "membership.sessions_closed": "Sessões da pessoa encerradas",
  "account.activated": "Primeira senha definida no servidor",
  "connection.established": "Empresa conectada ao Bling",
  "connection.revoked": "Empresa desconectada do Bling",
  "store_link.confirmed": "Loja do Bling ligada a uma unidade",
  "store_link.removed": "Loja do Bling desligada",
  "deposit_link.confirmed": "Depósito do Bling ligado a uma unidade",
  "deposit_link.removed": "Depósito do Bling desligado",
  "event_source.registered": "Avisos de venda do Bling cadastrados",
  "event_source.removed": "Avisos de venda do Bling retirados",
  "pos_settings.changed": "Prazo das vendas paradas alterado",
  "offer_rule.saved": "Rascunho de regra de sugestão gravado",
  "offer_rule.published": "Regra de sugestão publicada",
  "offer_rule.paused": "Regra de sugestão pausada",
  "offer_rule.resumed": "Regra de sugestão retomada",
  "offer_rule.archived": "Regra de sugestão arquivada",
  "offer_settings.changed": "Avaliação das vendas ligada ou desligada",
  "web_settings.changed": "Pesquisa na internet ligada, desligada ou com outros limites",
  "assistant_settings.changed": "Assistente ligado, desligado ou com outros modelos",
  "alert_rule.saved": "Regra de alerta gravada",
  "alert_rule.activated": "Regra de alerta ativada",
  "alert_rule.paused": "Regra de alerta parada",
  "alert_rule.archived": "Regra de alerta arquivada",
  "learning.requested": "Análise das vendas passadas pedida",
  "learning.reviewed": "Par de produtos aceito, corrigido ou rejeitado",
  "learning.published": "Regras aprendidas publicadas",
  "learning.reverted": "Regras aprendidas retiradas de vigor",
  "contribution.submitted": "Contribuição para a base técnica enviada",
  "contribution.corrected": "Contribuição para a base técnica corrigida",
  "contribution.withdrawn": "Contribuição para a base técnica retirada",
  "contribution.reviewed": "Contribuição para a base técnica aceita, devolvida ou recusada",
  "contribution.exported": "Contribuições aceitas exportadas",
  "library.added": "Documento posto na biblioteca da loja",
  "library.replaced": "Documento da biblioteca trocado por outra versão",
  "library.withdrawn": "Documento da biblioteca retirado, com os trechos apagados",
  "alert_settings.changed": "Alertas da loja ligados ou desligados",
  "person_link.confirmed": "Vendedor ou operador ligado a uma pessoa",
  "person_link.removed": "Vendedor ou operador desligado",
  "computer.authorized": "Computador autorizado",
  "business_rules.saved": "Rascunho das regras gravado",
  "business_rules.published": "Regras de negócio publicadas",
  "business_rules.discarded": "Rascunho das regras descartado",
  "computer.removed": "Computador retirado",
};
const CONNECTORS = { bling_mcp: "Bling: pedidos e totais", bling_rest: "Bling: avisos do caixa" };
const ACCESS = {
  none: { text: "Não conectado", tone: "off", help: "Conecte para consultar pedidos." },
  valid: { text: "Conectado", tone: "on" },
  expired: { text: "Conectado", tone: "on", help: "O acesso venceu e será renovado na próxima consulta." },
  renewing: { text: "Renovando o acesso", tone: "wait", help: "Costuma levar poucos segundos." },
  reconnect: { text: "Precisa conectar de novo", tone: "bad", help: "O acesso venceu ou foi retirado no Bling." },
  disconnected: { text: "Desconectado", tone: "off" },
  unavailable: { text: "Acesso guardado, mas ilegível", tone: "bad", help: "Este servidor não consegue abrir o acesso. Quem cuida dele precisa conferir a chave." },
};
const CONNECTING = { text: "Conectando", tone: "wait", help: "Falta autorizar no Bling. O andamento aparece no topo da página." };
const REVOCATIONS = {
  done: "O Bling confirmou que o acesso foi desligado do lado dele também.",
  pending: "O Bling não confirmou que desligou o acesso do lado dele. Entre no Bling e remova o Teseu dos aplicativos autorizados.",
};
const IN_USE = new Set(["valid", "expired", "renewing"]);
const KINDS = { seller: "Vendedor", operator: "Operador" };
const OUTDATED = "Confirme de novo: a empresa conectou ao Bling depois deste vínculo, e a conta pode ser outra.";
const OUTCOMES = { succeeded: "Feito", denied: "Recusado por falta de permissão", failed: "Não foi concluído" };

const list = (names) => new Intl.ListFormat("pt-BR").format(names);

// O que vai acontecer se a pessoa salvar. Vazio: nada muda.
export function consequences(person, wanted, units) {
  const names = (ids) => units.filter(({ id }) => ids.includes(id)).map(({ nome }) => nome);
  const before = person.unidades.map(({ id }) => id);
  const found = [];
  if (wanted.perfil !== person.perfil) {
    found.push(`O perfil muda de ${ROLES[person.perfil]} para ${ROLES[wanted.perfil]}. As sessões abertas desta pessoa nesta empresa serão encerradas.`);
    if (PROTECTED.has(wanted.perfil) && !PROTECTED.has(person.perfil)) {
      found.push("O novo perfil exige a verificação em duas etapas. Quem ainda não a usa vai cadastrá-la ao entrar.");
    }
  }
  const joined = names(wanted.unidades.filter((id) => !before.includes(id)));
  const left = names(before.filter((id) => !wanted.unidades.includes(id)));
  if (joined.length) found.push(`Passa a atuar em: ${list(joined)}.`);
  if (left.length) found.push(`Deixa de atuar em: ${list(left)}.`);
  for (const [extra, name] of Object.entries(EXTRA_NAMES)) {
    if (wanted[extra] !== person[extra]) found.push(`${wanted[extra] ? "Passa a" : "Deixa de"} ${name}.`);
  }
  return found;
}

export function installTeamView(team, { connect }) {
  const drawn = {};
  let opened = null; // o diálogo que está na tela
  let can = [];

  const button = (label, about, onclick, className = "secondary") => {
    const node = el("button", { type: "button", className, textContent: label, onclick });
    node.setAttribute("aria-label", `${label}: ${about}`);
    return node;
  };
  const line = (title, details, ...actions) =>
    el("li", {},
      el("div", {}, el("strong", { textContent: title }), ...details.filter(Boolean).map((text) => el("p", { textContent: text }))),
      actions.length ? el("div", { className: "actions" }, ...actions) : null);

  function ask(title, paragraphs, label, act) {
    team.open({ kind: "confirm", title, paragraphs, label, act });
  }

  // --- listas ---

  function personActions(person) {
    if (!person.pode_alterar) return [];
    if (!person.ativa) return [button("Convidar de novo", person.nome, () => team.open({ kind: "invite", person }), "")];
    return [
      button("Alterar acesso", person.nome, () => team.open({ kind: "access", person }), ""),
      button("Encerrar sessões", person.nome, () => ask(
        `Encerrar as sessões de ${person.nome}?`,
        ["A pessoa sai desta empresa em todos os aparelhos, e pode entrar de novo com a senha dela.", "As sessões dela em outras empresas não mudam."],
        "Encerrar sessões", () => team.endSessions(person)), ""),
      button("Remover acesso", person.nome, () => ask(
        `Remover o acesso de ${person.nome}?`,
        ["As sessões desta pessoa nesta empresa terminam agora, e ela perde as unidades e as permissões adicionais.",
          "Para voltar, ela vai precisar de um convite novo. A conta dela e o acesso a outras empresas não mudam."],
        "Remover acesso", () => team.dismiss(person)), "danger"),
    ];
  }

  function personLine(person) {
    const extras = Object.keys(EXTRA_NAMES).filter((extra) => person[extra]).map((extra) => EXTRA_NAMES[extra]);
    const actions = personActions(person);
    const more = el("summary", { className: "icon-button" }, icon("more"));
    more.setAttribute("aria-label", `Ações para ${person.nome}`);
    return el("li", { className: "person" },
      el("span", { className: person.ativa ? "avatar" : "avatar off", ariaHidden: "true", textContent: initials(person.nome) }),
      el("div", { className: "who" },
        el("strong", { textContent: person.nome }),
        el("p", { textContent: person.email ?? "Trocou de e-mail depois de sair" }),
        extras.length ? el("p", { textContent: `Também pode ${list(extras)}` }) : null),
      el("span", { textContent: ROLES[person.perfil] }),
      el("span", { textContent: NEEDS_UNIT.has(person.perfil) ? list(person.unidades.map(({ nome }) => nome)) : "Empresa toda", hidden: !person.ativa }),
      el("span", { className: person.ativa ? "on" : "warning", textContent: person.ativa ? "Com acesso" : "Sem acesso" }),
      actions.length ? el("details", { className: "menu-holder" }, more, el("div", { className: "menu" }, ...actions)) : null);
  }

  function drawPeople({ people, units, page }) {
    $("people-list").replaceChildren(...people.pessoas.map(personLine));
    $("people-empty").hidden = people.pessoas.length > 0;
    $("people-total").textContent = people.total === 1 ? "1 pessoa" : `${people.total} pessoas`;
    $("people-pages").hidden = people.paginas < 2;
    $("people-page").textContent = `Página ${people.pagina} de ${people.paginas}`;
    $("people-previous").disabled = page <= 1;
    $("people-next").disabled = page >= people.paginas;
    const chosen = $("people-unit").value;
    $("people-unit").replaceChildren(el("option", { value: "", textContent: "Todas" }), ...units.filter(({ ativa }) => ativa).map(({ id, nome }) => el("option", { value: id, textContent: nome })));
    $("people-unit").value = units.some(({ id, ativa }) => ativa && id === chosen) ? chosen : "";
  }

  function drawInvitations({ invitations }) {
    $("invitations-empty").hidden = invitations.length > 0;
    $("invitations-list").replaceChildren(...invitations.map((item) => line(item.email, [
      `${ROLES[item.perfil]}${item.unidades ? ` · ${item.unidades}` : ""}`,
      `${INVITATIONS[item.situacao] ?? "Encerrado"}${item.situacao === "pending" && item.envio ? ` · ${DELIVERIES[item.envio]}` : ""}`,
      item.situacao === "pending" ? `Vale até ${moment(item.valido_ate)}` : null,
    ],
      button("Reenviar", item.email, () => team.resend(item)),
      button("Cancelar convite", item.email, () => ask(
        `Cancelar o convite para ${item.email}?`, ["O link já enviado deixa de funcionar."], "Cancelar convite", () => team.withdraw(item))))));
  }

  function closeUnit(unit) {
    if (unit.so_aqui.length) {
      return team.open({
        kind: "confirm",
        title: `${unit.nome} ainda não pode ser desativada`,
        paragraphs: [`É a única unidade de ${list(unit.so_aqui)}.`, "Em Pessoas, escolha outra unidade para cada uma ou remova o acesso dela. Depois, volte aqui."],
      });
    }
    return ask(`Desativar a unidade ${unit.nome}?`, [
      unit.pessoas ? `Pessoas que atuam nela: ${unit.pessoas}. Todas continuam em outra unidade.` : "Ninguém atua nela hoje.",
      "Convites que só tinham esta unidade deixam de valer. O histórico é mantido, e o nome não pode ser usado de novo.",
    ], "Desativar", () => team.closeUnit(unit));
  }

  function drawUnits({ units }) {
    const mine = can.includes("unidades");
    $("units-empty").hidden = units.length > 0;
    $("unit-form").hidden = !mine;
    $("units-only-owner").hidden = mine;
    $("units-list").replaceChildren(...units.map((unit) => line(
      unit.nome,
      [unit.ativa ? `${unit.pessoas === 1 ? "1 pessoa" : `${unit.pessoas} pessoas`}` : "Desativada"],
      ...(mine && unit.ativa ? [
        button("Renomear", unit.nome, () => team.open({ kind: "rename", unit })),
        button("Desativar", unit.nome, () => closeUnit(unit)),
      ] : []))));
  }

  const options = (items, first) => [
    el("option", { value: "", textContent: first }),
    ...items.map(({ id, nome }) => el("option", { value: id, textContent: nome })),
  ];

  function linkActions(kind, link, about, again, mine) {
    if (!mine) return [];
    return [
      ...(link.vale || !team.state.links.conexao.ativa ? [] : [button("Confirmar de novo", about, again)]),
      button("Desligar", about, () => ask(
        `Desligar ${about}?`, ["O Teseu deixa de saber a que este código se refere. Você pode ligar de novo depois."],
        "Desligar", () => team.unlink(kind, link)), "danger"),
    ];
  }

  function drawLinks({ links }) {
    const { conexao, lojas, depositos, pessoas, unidades, candidatos, pode_ligar_lojas: mine } = links;
    $("links-state").hidden = conexao.ativa;
    $("links-state").textContent = conexao.ativa ? "" : "A empresa não está conectada ao Bling. Conecte antes de ligar ou confirmar um código.";
    $("store-link-form").hidden = $("deposit-link-form").hidden = !mine;
    $("links-only-owner").hidden = mine;
    for (const id of ["store-link-unit", "deposit-link-unit"]) $(id).replaceChildren(...options(unidades, "Escolha"));
    $("person-link-person").replaceChildren(...options(candidatos, "Escolha"));
    for (const form of ["store-link-form", "deposit-link-form", "person-link-form"]) $(form).querySelector("button").disabled = !conexao.ativa;
    const state = (link) => (link.vale ? `Confirmado em ${moment(link.confirmado_em)}` : conexao.ativa ? OUTDATED : "Sem efeito enquanto a empresa não estiver conectada.");
    $("stores-empty").hidden = lojas.length > 0;
    $("links-list").replaceChildren(...lojas.map((link) => line(`Loja ${link.codigo}: ${link.unidade.nome}`, [state(link)],
      ...linkActions("lojas", link, `a loja ${link.codigo}`, () => team.linkStore(link.codigo, link.unidade), mine))));
    $("deposits-empty").hidden = depositos.length > 0;
    $("links-deposits").replaceChildren(...depositos.map((link) => line(`Depósito ${link.codigo}: ${link.unidade.nome}`, [state(link)],
      ...linkActions("depositos", link, `o depósito ${link.codigo}`, () => team.linkDeposit(link.codigo, link.unidade), mine))));
    $("sellers-empty").hidden = pessoas.length > 0;
    $("links-people").replaceChildren(...pessoas.map((link) => line(`${KINDS[link.tipo]} ${link.codigo}: ${link.pessoa}`, [state(link)],
      ...linkActions("pessoas", link, `${KINDS[link.tipo].toLowerCase()} ${link.codigo}`,
        () => team.linkPerson(link.tipo, link.codigo, { id: link.id_pessoa, nome: link.pessoa }), link.pode_alterar))));
  }

  function drawComputers({ computers }) {
    $("computers-empty").hidden = computers.length > 0;
    $("computers-list").replaceChildren(...computers.map((item) => {
      const waiting = item.situacao === "pending";
      const about = `${item.nome}, de ${item.pessoa}`;
      return line(`${item.nome} · ${item.pessoa}`, waiting
        ? [`Pedido em aberto · Número ${spaced(item.conferencia)}`, `Vale até ${moment(item.vale_ate)}`]
        : [`Autorizado${item.unidade ? ` em ${item.unidade.nome}` : ""}`, `Visto em ${moment(item.visto_em)} · vale até ${moment(item.vale_ate)}`],
      ...(item.pode_alterar ? [
        waiting ? button("Autorizar", about, () => team.open({ kind: "authorize", computer: item }), "") : null,
        button(waiting ? "Recusar" : "Retirar", about, () => ask(
          `${waiting ? "Recusar" : "Retirar"} ${item.nome}?`, ["A pessoa continua com o acesso dela, e pode fazer outro pedido."],
          waiting ? "Recusar" : "Retirar", () => team.removeComputer(item)), "danger"),
      ].filter(Boolean) : []));
    }));
  }

  function connectorFacts(item) {
    const { contrato: contract } = item;
    const seconds = (item.duracao_ms / 1000).toLocaleString("pt-BR", { maximumFractionDigits: 1 });
    const using = IN_USE.has(item.acesso);
    const facts = [
      ["Última resposta do Bling", item.ultima_resposta ? moment(item.ultima_resposta) : "Nenhuma ainda nesta conexão"],
      item.conectada_em && ["Conectado em", moment(item.conectada_em)],
      item.terminou_em && ["Terminou em", moment(item.terminou_em)],
      using && ["Permissões do acesso", item.leitura === null ? "O Bling não informou"
        : item.escrita ? "Leitura e escrita. O Teseu só usa a leitura" : item.leitura ? "Só leitura" : "Sem leitura de pedidos"],
      using && ["Conta do Bling", item.conta_comprovada ? "Confirmada pelo Bling" : "O Bling não informa qual é"],
      contract.conferido_em && ["Consultas conferidas em", moment(contract.conferido_em)],
      contract.mudou_em && ["Última mudança feita pelo Bling", moment(contract.mudou_em)],
      item.duracao_ms !== null && ["Última consulta", `${seconds} s${item.tentativas > 1 ? `, em ${item.tentativas} tentativas` : ""}`],
      item.pausa_em && ["Limite de consultas atingido em", moment(item.pausa_em)],
    ];
    return el("dl", {}, ...facts.filter(Boolean).map(([name, value]) => el("div", {}, el("dt", { textContent: name }), el("dd", { textContent: value }))));
  }

  function askConnect(item) {
    if (!IN_USE.has(item.acesso)) return connect();
    ask("Conectar de novo ao Bling?", [
      "O acesso atual continua valendo até o novo ser autorizado.",
      "Depois, as lojas e as pessoas ligadas ao Bling precisam ser confirmadas de novo, porque a conta pode ser outra.",
    ], "Conectar de novo", () => {
      team.close();
      connect();
    });
  }

  const askDisconnect = () => ask("Desconectar a empresa do Bling?", [
    "Ninguém da empresa vai conseguir consultar pedidos e totais até alguém conectar de novo.",
    "As lojas e as pessoas ligadas ao Bling ficam guardadas, mas sem efeito até serem confirmadas de novo.",
  ], "Desconectar", team.disconnect);

  function drawConnector(item) {
    const name = CONNECTORS[item.id];
    const title = (view) => el("div", { className: "connector-title" },
      el("h3", { textContent: name }), el("span", { className: "status-tag", textContent: view.text }));
    if (!item.disponivel) {
      return el("li", { className: "connector" }, title({ text: "Ainda não disponível" }),
        el("p", { textContent: "Os avisos do caixa fazem parte de uma entrega futura e usarão uma autorização separada." }));
    }
    const running = item.tentativa === "running";
    const view = running ? CONNECTING : ACCESS[item.acesso];
    const { paradas: stopped } = item.contrato;
    const warnings = [
      item.problema,
      item.ultima_falha && `A última consulta falhou em ${moment(item.ultima_falha.quando)}. ${item.ultima_falha.frase}`,
      stopped.length && `O Bling mudou uma consulta. Parado até o Teseu ser ajustado: ${list(stopped)}. O resto continua funcionando.`,
    ].filter(Boolean);
    const node = el("li", { className: "connector" }, title(view),
      ...[view.help, item.acesso === "disconnected" && !running && REVOCATIONS[item.revogacao]].filter(Boolean).map((text) => el("p", { textContent: text })),
      ...warnings.map((text) => el("p", { className: "warning", textContent: text })),
      connectorFacts(item),
      el("div", { className: "actions" }, ...(running ? [] : [
        IN_USE.has(item.acesso) ? button("Verificar agora", name, team.verify) : null,
        button(item.acesso === "none" ? "Conectar" : "Conectar de novo", name, () => askConnect(item), IN_USE.has(item.acesso) ? "secondary" : ""),
        IN_USE.has(item.acesso) || item.acesso === "unavailable" ? button("Desconectar", name, askDisconnect, "danger") : null,
      ].filter(Boolean))));
    node.querySelector(".status-tag").dataset.tone = view.tone;
    return node;
  }

  const drawIntegrations = ({ integrations }) => $("integrations-list").replaceChildren(...integrations.conectores.map(drawConnector));

  function drawTrail({ trail }) {
    $("trail-empty").hidden = trail.registros.length > 0;
    $("trail-more").hidden = !trail.continua;
    $("trail-list").replaceChildren(...trail.registros.map((item) => line(
      `${ACTIONS[item.acao] ?? item.acao}${item.alvo ? `: ${item.alvo}` : ""}`,
      [`${moment(item.quando)} · ${item.pessoa ?? "Comando local"} · ${OUTCOMES[item.resultado]}`, `Código do registro: ${item.correlacao}`])));
  }

  const rulesView = installRulesView(team, { button, line, ask });
  const assistantView = installAssistantView(team, { button, ask });

  const DRAW = { people: drawPeople, invitations: drawInvitations, units: drawUnits, links: drawLinks, computers: drawComputers, integrations: drawIntegrations, rules: rulesView.draw, assistant: assistantView.draw, trail: drawTrail };

  // Só refaz a lista quando chegam dados novos: redesenhar sempre tiraria o foco de quem usa o teclado.
  function drawSection(state) {
    const data = state[state.section];
    for (const name of SECTIONS) {
      const current = name === state.section;
      $(`team-${name}`).hidden = !current;
      if (current) $(`show-${name}`).setAttribute("aria-current", "page");
      else $(`show-${name}`).removeAttribute("aria-current");
    }
    $("team-loading").textContent = state.loading ? "Carregando…" : state.busy === "verifying" ? "Perguntando ao Bling…" : "";
    $("team-failed").hidden = !state.failed;
    $("team-failed-text").textContent = state.failed ?? "";
    $(`${state.section}-results`).hidden = !data;
    if (!data) {
      drawn[state.section] = null;
      return;
    }
    const known = drawn[state.section];
    if (known && known.data === data && known.units === state.units && known.can === can) return;
    drawn[state.section] = { data, units: state.units, can };
    const inside = $(`team-${state.section}`).contains(document.activeElement);
    DRAW[state.section](state);
    // O botão que abriu a ação foi refeito com a lista. Sem isto, quem usa o teclado recomeçaria do topo da página.
    if (inside && document.activeElement === document.body) $("team-title").focus();
  }

  // --- formulários ---

  const checked = () => [...$("access-units").querySelectorAll("input:checked")].map(({ value }) => value);

  function wantedAccess() {
    const perfil = $("access-role").value;
    const extra = (name) => EXTRAS[name].has(perfil) && $(`access-${name}`).checked;
    // Proprietários e administradores alcançam a empresa toda: as unidades marcadas não valem nada para eles.
    return { perfil, unidades: NEEDS_UNIT.has(perfil) ? checked() : [], custos: extra("custos"), curadoria: extra("curadoria") };
  }

  function followAccess() {
    const { kind, person } = team.state.dialog;
    const { concede } = team.state.people;
    const wanted = wantedAccess();
    $("access-units-row").hidden = !NEEDS_UNIT.has(wanted.perfil);
    const editing = kind === "access";
    let some = false;
    for (const name of Object.keys(EXTRAS)) {
      // Quem não concede ainda pode retirar o que já estava ligado, no mesmo perfil.
      const kept = editing && person[name] && person.perfil === wanted.perfil;
      const available = editing && EXTRAS[name].has(wanted.perfil) && (concede[name] || kept);
      $(`access-${name}-row`).hidden = !available;
      if (!available) $(`access-${name}`).checked = false;
      some ||= available;
    }
    $("access-extras").hidden = !some;
    if (!editing) return;
    const changes = consequences(person, wantedAccess(), team.state.units);
    $("access-changes").replaceChildren(...changes.map((text) => el("li", { textContent: text })));
    $("access-same").hidden = changes.length > 0;
  }

  function openAccess({ kind, person }) {
    const inviting = kind === "invite";
    const { people, units } = team.state;
    $("access-form").reset();
    $("access-title").textContent = inviting ? "Convidar uma pessoa" : `Acesso de ${person.nome}`;
    $("access-email-row").hidden = !inviting;
    $("access-email").disabled = !inviting; // um campo escondido e obrigatório travaria o envio
    $("access-email").value = inviting ? (person?.email ?? "") : "";
    $("access-help").hidden = !inviting;
    $("access-summary").hidden = inviting;
    $("access-send").dataset.label = inviting ? "Enviar o convite" : "Salvar";
    $("access-role").replaceChildren(...people.concede.perfis.map((role) => el("option", { value: role, textContent: ROLES[role] })));
    $("access-role").value = person?.perfil ?? "seller";
    const current = inviting ? [] : person.unidades.map(({ id }) => id);
    const active = units.filter(({ ativa }) => ativa);
    $("access-units").replaceChildren(...active.map(({ id, nome }) =>
      el("label", { className: "choice" }, el("input", { type: "checkbox", value: id, checked: current.includes(id) }), ` ${nome}`)));
    $("access-no-units").hidden = active.length > 0;
    if (!inviting) for (const name of Object.keys(EXTRAS)) $(`access-${name}`).checked = person[name];
    followAccess();
  }

  function openConfirm({ title, paragraphs, label }) {
    $("team-confirm-title").textContent = title;
    $("team-confirm-text").replaceChildren(...paragraphs.map((text) => el("p", { textContent: text })));
    $("team-confirm-send").hidden = !label;
    $("team-confirm-send").dataset.label = label ?? "";
    $("team-confirm-cancel").textContent = label ? "Voltar" : "Entendi";
  }

  const DIALOGS = {
    access: { id: "access", fill: openAccess, first: "access-role" },
    invite: { id: "access", fill: openAccess, first: "access-email" },
    confirm: { id: "team-confirm", fill: openConfirm, first: "team-confirm-cancel" },
    authorize: {
      id: "authorize",
      first: "authorize-unit",
      fill({ computer }) {
        $("authorize-title").textContent = `Autorizar ${computer.nome}, de ${computer.pessoa}`;
        $("authorize-check").textContent = spaced(computer.conferencia);
        const only = computer.unidades.length === 1;
        $("authorize-unit").replaceChildren(...options(computer.unidades, "Escolha").slice(only ? 1 : 0));
      },
    },
    rename: {
      id: "rename",
      first: "rename-name",
      fill({ unit }) {
        $("rename-title").textContent = `Renomear ${unit.nome}`;
        $("rename-name").value = unit.nome;
      },
    },
  };

  function drawDialog({ dialog, busy, error }) {
    if (dialog !== opened) {
      const previous = opened && DIALOGS[opened.kind].id;
      opened = dialog;
      if (previous && $(previous).open) $(previous).close();
      if (dialog) {
        const { id, fill, first } = DIALOGS[dialog.kind];
        fill(dialog);
        $(id).showModal();
        $(first).focus();
      } else if (!document.activeElement || document.activeElement === document.body) $("team-title").focus();
    }
    const current = dialog && DIALOGS[dialog.kind].id;
    for (const id of ["access", "rename", "authorize", "team-confirm"]) {
      $(`${id}-error`).textContent = current === id && !busy ? (error ?? "") : "";
      const send = $(`${id}-send`);
      if (current === id && busy) wait(send, "Enviando…");
      else release(send);
    }
  }

  function render(state) {
    if (!state.open) {
      if (opened) drawDialog({ dialog: null });
      return;
    }
    drawSection(state);
    rulesView.drawSimulation(state);
    drawDialog(state);
    $("team-notice").textContent = state.notice ?? "";
    $("team-error").textContent = state.dialog ? "" : (state.error ?? "");
    $("team").setAttribute("aria-busy", String(Boolean(state.busy)));
  }

  const submit = (id, action) => $(id).addEventListener("submit", (event) => {
    event.preventDefault();
    if (!team.state.busy) void action(event.target);
  });

  for (const name of SECTIONS) {
    $(`show-${name}`).addEventListener("click", ({ currentTarget }) => {
      currentTarget.scrollIntoView?.({ block: "nearest", inline: "nearest" }); // no celular, a fileira de abas rola
      team.show(name);
    });
  }
  $("team-retry").addEventListener("click", team.load);
  $("invitations-refresh").addEventListener("click", team.load);
  submit("people-form", ({ elements }) => team.search({
    busca: elements.busca.value.trim(), perfil: elements.perfil.value, situacao: elements.situacao.value, unidade: elements.unidade.value,
  }));
  $("people-previous").addEventListener("click", () => team.goTo(team.state.page - 1));
  $("people-next").addEventListener("click", () => team.goTo(team.state.page + 1));
  for (const id of ["people-invite", "invitations-invite"]) {
    $(id).addEventListener("click", () => team.state.people && team.state.units && team.open({ kind: "invite" }));
  }
  submit("unit-form", async ({ elements }) => {
    const name = elements.nome.value.trim();
    if (!name) return;
    await team.addUnit(name);
    if (team.state.notice) elements.nome.value = "";
  });
  $("computers-refresh").addEventListener("click", team.load);
  $("integrations-refresh").addEventListener("click", team.load);
  // O que foi digitado só sai do formulário se tiver sido gravado.
  const link = (id, action) => submit(id, async (form) => {
    await action(form.elements);
    if (team.state.notice) form.reset();
  });
  const chosen = (unidade) => team.state.links.unidades.find(({ id }) => id === unidade.value);
  link("store-link-form", ({ codigo, unidade }) => team.linkStore(codigo.value.trim(), chosen(unidade)));
  link("deposit-link-form", ({ codigo, unidade }) => team.linkDeposit(codigo.value.trim(), chosen(unidade)));
  link("person-link-form", ({ tipo, codigo, pessoa }) =>
    team.linkPerson(tipo.value, codigo.value.trim(), team.state.links.candidatos.find(({ id }) => id === pessoa.value)));
  submit("authorize-form", () => team.authorize(team.state.dialog.computer, $("authorize-unit").value));
  submit("trail-form", ({ elements }) => team.filterTrail({
    de: elements.de.value, ate: elements.ate.value, acao: elements.acao.value, resultado: elements.resultado.value,
  }));
  $("trail-more").addEventListener("click", team.moreTrail);
  $("trail-action").append(...Object.entries(ACTIONS).map(([value, textContent]) => el("option", { value, textContent })));

  $("access-form").addEventListener("change", followAccess);
  submit("access-form", () => {
    const { kind, person } = team.state.dialog;
    const wanted = wantedAccess();
    if (kind === "access") return team.changeAccess(person, wanted);
    return team.invite({ email: $("access-email").value.trim(), perfil: wanted.perfil, unidades: wanted.unidades });
  });
  submit("rename-form", () => team.renameUnit(team.state.dialog.unit, $("rename-name").value.trim()));
  $("team-confirm-send").addEventListener("click", () => team.state.busy || team.state.dialog.act());
  for (const id of ["access", "rename", "authorize", "team-confirm"]) {
    $(`${id}-cancel`).addEventListener("click", team.close);
    $(id).addEventListener("cancel", (event) => team.state.busy && event.preventDefault());
    $(id).addEventListener("close", () => team.state.dialog && DIALOGS[team.state.dialog.kind].id === id && team.close());
  }

  return {
    render,
    allow(next) {
      can = next;
      $("show-integrations").hidden = !can.includes("bling");
      $("show-rules").hidden = !can.includes("faturamento");
      $("show-assistant").hidden = !can.includes("assistente");
    },
    forget() {
      rulesView.forget();
      assistantView.forget();
      for (const id of ["people-form", "unit-form", "trail-form", "access-form", "rename-form", "store-link-form", "deposit-link-form", "person-link-form"]) $(id).reset();
      for (const id of ["links-people", "links-deposits", "store-link-unit", "deposit-link-unit", "person-link-person", "authorize-unit"]) $(id).replaceChildren();
      for (const name of SECTIONS) {
        $(`${name}-list`).replaceChildren();
        drawn[name] = null;
      }
    },
  };
}
