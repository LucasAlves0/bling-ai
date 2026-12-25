// A configuração do assistente: quais modelos a empresa aprovou, em que ordem, e se ele está ligado.

import { $, el } from "./ui.js";

export function installAssistantView(team, { button, ask }) {
  let models = []; // na ordem da tela: ela é a do modo automático
  let version = 0;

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
          one.instalado ? null : el("p", { className: "warning", textContent: "Falta a chave deste provedor no servidor. Aprovado ou não, ele ainda não responde." })),
        el("div", { className: "actions" }, step("Subir", -1, index === 0), step("Descer", 1, index === models.length - 1)));
    }));
  }

  function draw({ assistant }) {
    version = assistant.versao;
    models = assistant.modelos.map((one) => ({ ...one }));
    $("assistant-state").textContent = assistant.ligado ? "O assistente está ligado para a equipe." : "O assistente está desligado. Ninguém consegue perguntar.";
    $("assistant-off").hidden = !assistant.ligado;
    $("assistant-on").checked = assistant.ligado;
    $("assistant-fallback").checked = assistant.reserva;
    $("assistant-form-error").textContent = "";
    drawModels();
  }

  $("assistant-form").addEventListener("submit", (event) => {
    event.preventDefault();
    if (team.state.busy) return;
    const wanted = { versao: version, ligado: $("assistant-on").checked, reserva: $("assistant-fallback").checked, modelos: models.filter((one) => one.aprovado).map((one) => one.id) };
    const missing = wanted.ligado && !wanted.modelos.length;
    $("assistant-form-error").textContent = missing ? "Aprove ao menos um modelo antes de ligar o assistente." : "";
    if (!missing) void team.saveAssistant(wanted);
  });
  $("assistant-off").addEventListener("click", () => ask("Desligar o assistente agora?", [
    "As respostas que estão sendo escritas param, e ninguém da empresa consegue perguntar até você ligar de novo.",
    "As conversas guardadas não são apagadas.",
  ], "Desligar", team.turnAssistantOff));

  return { draw, forget() { models = []; $("assistant-form").reset(); } };
}
