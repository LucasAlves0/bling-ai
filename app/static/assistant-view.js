// A configuração do assistente: quais modelos a empresa aprovou, em que ordem, e se ele está ligado.

import { $, el } from "./ui.js";

const LIMITS = ["por_pergunta", "pessoa_por_dia", "empresa_por_dia", "empresa_por_mes", "perguntas_por_minuto"];
const dollars = (value) => `US$ ${Number(value).toLocaleString("pt-BR", { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
const count = (number, one, many) => `${number.toLocaleString("pt-BR")} ${number === 1 ? one : many}`;

const WEB = {
  off: "A pesquisa na internet está desligada.",
  manual: "A equipe pesquisa na internet quando pede.",
  automatic: "O Teseu pesquisa na internet quando a pessoa pede e quando não acha a resposta aqui.",
};
const searched = ({ pesquisas, sem_resposta, custo }) => [
  count(pesquisas, "pesquisa", "pesquisas"), sem_resposta ? `${sem_resposta} sem resposta` : null, Number(custo) ? dollars(custo) : null,
].filter(Boolean).join(", ");

// O que se estima e o que só está reservado nunca viram um número só sem dizer.
export function spent({ chamadas, recusadas, sem_contagem, contagem_invalida, acima_da_reserva, estimado, reservado, tokens_entrada, tokens_saida }) {
  if (!chamadas && !recusadas) return "Nenhum uso.";
  return [
    `${dollars(estimado)} estimados em ${count(chamadas, "chamada", "chamadas")}`,
    Number(reservado) ? `até ${dollars(reservado)} reservados, em andamento ou sem contagem` : null,
    sem_contagem ? `${count(sem_contagem, "chamada sem contagem", "chamadas sem contagem")}, valendo o máximo` : null,
    contagem_invalida ? `${count(contagem_invalida, "delas veio", "delas vieram")} com números que não fecham` : null,
    acima_da_reserva ? `${count(acima_da_reserva, "chamada passou", "chamadas passaram")} da reserva, contando inteiras` : null,
    recusadas ? `${count(recusadas, "recusada", "recusadas")} pelo provedor, sem custo` : null,
    `tokens contados: ${tokens_entrada.toLocaleString("pt-BR")} de entrada e ${tokens_saida.toLocaleString("pt-BR")} de saída`,
  ].filter(Boolean).join(" · ");
}

export function installAssistantView(team, { button, ask }) {
  let models = []; // na ordem da tela: ela é a do modo automático
  let version = 0;
  let webVersion = 0;
  const roleBoxes = () => [...$("web-form").querySelectorAll('[name="perfis"]')];

  function move(index, step) {
    const [one] = models.splice(index, 1);
    models.splice(index + step, 0, one);
    drawModels();
    const row = $("assistant-list").children[index + step];
    (row.querySelector(`[data-step="${step}"]:not(:disabled)`) ?? row.querySelector("input")).focus();
  }

  function drawModels() {
    $("assistant-list").replaceChildren(...models.map((one, index) => {
      const box = el("input", { type: "checkbox", checked: one.aprovado });
      box.addEventListener("change", () => { one.aprovado = box.checked; });
      const about = [one.simulado ? "Simulado, para testes" : `Provedor: ${one.provedor}`, one.le_imagens ? "lê imagens" : "não lê imagens"];
      const step = (label, by, disabled) => {
        const made = button(label, one.nome, () => move(index, by));
        made.disabled = disabled;
        made.dataset.step = by;
        return made;
      };
      return el("li", {},
        el("div", {},
          el("label", { className: "choice" }, box, ` ${one.nome}`),
          el("p", { textContent: about.join(" · ") }),
          one.instalado ? null : el("p", { className: "warning", textContent: "Este provedor ainda não está ligado nesta instalação. Aprovado ou não, ele não responde." })),
        el("div", { className: "actions" }, step("Subir", -1, index === 0), step("Descer", 1, index === models.length - 1)));
    }));
  }

  function drawUsage({ dia, mes, modelos, pessoas, limites }) {
    const total = (title, found, limit) => el("div", {}, el("strong", { textContent: title }), el("p", { textContent: spent(found) }),
      limit ? el("p", { className: "hint", textContent: `Limite da empresa: ${dollars(limit)}` }) : null);
    const list = (title, found) => (found.length ? [el("h4", { textContent: title }), el("ul", { className: "rows" },
      ...found.map((one) => el("li", {}, el("div", {}, el("strong", { textContent: one.nome ?? "Sem nome" }), el("p", { textContent: spent(one) })))))] : []);
    $("assistant-usage").replaceChildren(total("Últimas 24 horas", dia, limites?.empresa_por_dia), total("Últimos 30 dias", mes, limites?.empresa_por_mes),
      ...list("Por modelo, em 30 dias", modelos), ...list("Por pessoa, em 30 dias", pessoas));
  }

  // null se nada foi preenchido; undefined se falta algum.
  function wantedLimits() {
    const { elements } = $("assistant-form");
    const values = Object.fromEntries(LIMITS.map((name) => [name, elements[name].value.trim()]));
    const filled = LIMITS.filter((name) => values[name]).length;
    if (!filled) return null;
    return filled === LIMITS.length ? { ...values, perguntas_por_minuto: Number(values.perguntas_por_minuto) } : undefined;
  }

  function refusal({ ligado, modelos, limites }) {
    if (limites === undefined) return "Preencha todos os limites, ou nenhum.";
    if (ligado && !modelos.length) return "Aprove ao menos um modelo antes de ligar o assistente.";
    if (ligado && !limites) return "Defina os limites de uso antes de ligar o assistente.";
    const amounts = limites ? LIMITS.slice(0, 4).map((name) => Number(limites[name])) : [];
    return amounts.some((amount, index) => index && amount < amounts[index - 1]) ? "Cada limite precisa caber no seguinte: pergunta, pessoa por dia, empresa por dia, empresa por mês." : "";
  }

  function drawWeb({ versao, instalada, modo, perfis, pessoa_por_dia, empresa_por_dia, dia, mes }) {
    const { elements } = $("web-form");
    webVersion = versao;
    $("web-state").textContent = instalada ? WEB[modo] : "Falta configurar um buscador no servidor. Até lá, nada é pesquisado.";
    elements.modo.value = modo;
    for (const option of elements.modo.options) option.disabled = !instalada && option.value !== "off";
    for (const box of roleBoxes()) box.checked = perfis.includes(box.value);
    elements.pessoa_por_dia.value = pessoa_por_dia;
    elements.empresa_por_dia.value = empresa_por_dia;
    $("web-usage").textContent = `Últimas 24 horas: ${searched(dia)}. Últimos 30 dias: ${searched(mes)}. O que foi pesquisado não fica registrado aqui.`;
    $("web-form-error").textContent = "";
  }

  function draw({ assistant }) {
    version = assistant.versao;
    models = assistant.modelos.map((one) => ({ ...one }));
    $("assistant-state").textContent = assistant.ligado ? "O assistente está ligado para a equipe." : "O assistente está desligado. Ninguém consegue perguntar.";
    $("assistant-off").hidden = !assistant.ligado;
    $("assistant-on").checked = assistant.ligado;
    $("assistant-fallback").checked = assistant.reserva;
    $("assistant-form-error").textContent = "";
    for (const name of LIMITS) $("assistant-form").elements[name].value = assistant.limites ? Number(assistant.limites[name]) : "";
    drawModels();
    drawUsage(assistant.consumo);
    drawWeb(assistant.pesquisa);
  }

  $("assistant-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (team.state.busy) return;
    const wanted = { versao: version, ligado: $("assistant-on").checked, reserva: $("assistant-fallback").checked, modelos: models.filter((one) => one.aprovado).map((one) => one.id), limites: wantedLimits() };
    const missing = refusal(wanted);
    $("assistant-form-error").textContent = missing;
    if (!missing) void team.saveAssistant(wanted);
  });
  $("web-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (team.state.busy) return;
    const { elements } = $("web-form");
    const [person, company] = [Number(elements.pessoa_por_dia.value), Number(elements.empresa_por_dia.value)];
    const perfis = roleBoxes().filter((box) => box.checked).map((box) => box.value);
    const wrong = !perfis.length ? "Escolha ao menos um perfil. Para ninguém pesquisar, use “Nunca”."
      : !(person >= 1 && company >= person) ? "O limite de cada pessoa precisa caber no da empresa." : "";
    $("web-form-error").textContent = wrong;
    if (!wrong) void team.saveWeb({ versao: webVersion, modo: elements.modo.value, perfis, pessoa_por_dia: person, empresa_por_dia: company });
  });
  $("assistant-off").addEventListener("click", () => ask("Desligar o assistente agora?", [
    "As respostas que estão sendo escritas param, e ninguém da empresa consegue perguntar até você ligar de novo.",
    "As conversas guardadas não são apagadas.",
  ], "Desligar", team.turnAssistantOff));

  return { draw, forget() { models = []; $("assistant-form").reset(); $("web-form").reset(); $("assistant-usage").replaceChildren(); } };
}
