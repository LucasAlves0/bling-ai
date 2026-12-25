// Os resultados das sugestões: o que cada número diz, e o que ele não pode dizer.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, test } from "node:test";

import { JSDOM } from "jsdom";

import { createOfferResults } from "../../app/static/offer-results.js";
import { ANSWERS, ENDINGS, installOfferResultsView } from "../../app/static/offer-results-view.js";

const read = (path) => readFile(new URL(`../../${path}`, import.meta.url), "utf8");
const dom = new JSDOM(await read("app/static/index.html"));
const { document } = dom.window;
Object.assign(globalThis, { document });
after(() => dom.window.close());
const text = () => document.getElementById("offer-results-report").textContent;
const none = (keys) => Object.fromEntries(Object.keys(keys).map((key) => [key, 0]));
const totals = (more = {}) => ({
  emitidas: 5, entregues: 4, recebidas_pelo_navegador: 0, vistas: 3, sem_resposta: 1, respondidas_sem_ver: 0, incluidas_depois: 1, comparaveis: 2,
  respostas: { ...none(ANSWERS), ja_ofereci: 2 }, vendas: { ...none(ENDINGS), incluida_depois: 1, nao_incluida: 1, cancelada: 1 }, ...more,
});
const found = (more = {}) => ({ dias: 30, oportunidades: 9, em_silencio: 0, incompleto: false, totais: totals(), regras: [], historico: [], ...more });

function show(answer) {
  const asked = [];
  const results = createOfferResults({
    request: async (path) => {
      asked.push(path);
      const value = await answer;
      if (value instanceof Error) throw value;
      return value;
    },
    onChange: (state) => view.render(state),
  });
  const view = installOfferResultsView(results);
  view.forget();
  return { results, view, asked };
}

test("cada número diz sobre quantas, e nenhum diz que a sugestão causou a venda", async () => {
  const { results } = show(found());
  await results.start();
  assert.match(text(), /ficou em 1 de 2 vendas finalizadas/);
  assert.match(text(), /Não prova que a sugestão foi a causa/);
  assert.doesNotMatch(text(), /%/); // poucas para um percentual
  assert.match(text(), /9 vendas em que uma regra servia.*5 sugestões criadas.*4 entregues na página.*3 vistas/);
  assert.match(text(), /respondeu, entre as vistas \(3\).*2 já ofereci.*1 sem resposta/);
  assert.match(text(), /terminaram, entre as vistas \(3\).*1 cancelada ou excluída/);
  assert.doesNotMatch(text(), /navegador/); // zero não ocupa espaço
});

test("o percentual só aparece com vendas bastantes", async () => {
  const { results } = show(found({ totais: totals({ incluidas_depois: 5, comparaveis: 20 }) }));
  await results.start();
  assert.match(text(), /5 de 20 \(25%\)/);
});

test("sem venda para comparar, não aparece 0 de 0", async () => {
  const empty = totals({ vistas: 0, sem_resposta: 0, incluidas_depois: 0, comparaveis: 0, respostas: none(ANSWERS), vendas: none(ENDINGS) });
  await show(found({ totais: empty })).results.start();
  assert.match(text(), /Ainda não há venda finalizada.*5 sugestões criadas/);
  assert.doesNotMatch(text(), /0 de 0|entre as vistas/);
});

test("o gerente não vê o total de oportunidades, e o silêncio não vira sugestão", async () => {
  await show(found({ oportunidades: null, em_silencio: 7 })).results.start();
  assert.doesNotMatch(text(), /uma regra servia/);
  assert.match(text(), /7 decididas em silêncio, fora destas contas/);
  await show(found({ em_silencio: 7, totais: totals({ emitidas: 0 }) })).results.start();
  assert.match(text(), /Nenhuma sugestão foi mostrada.*em silêncio não contam/);
});

test("uma incompatibilidade pede revisão, e o histórico conta o que se sabe", async () => {
  const regras = [{ regra: "r", titulo: "Bomba com anel", totais: totals({ respostas: { ...none(ANSWERS), incompativel: 1 } }) }];
  const entry = { id: "1", criada_em: "2026-12-24T12:00:00Z", venda: null, unidade: "Norte", pessoa: "Fábio", regra: "Bomba com anel", levou: "Bomba", sugerido: "<b>Anel</b>", entregue: true, vista: true, respostas: ["ja_ofereci", "incompativel"], desfecho: "momento_desconhecido" };
  await show(found({ regras, historico: [entry, { ...entry, respostas: [], vista: false }] })).results.start();
  assert.match(text(), /Reveja a regra: ela não muda sozinha/);
  assert.match(text(), /sem número.*<b>Anel<\/b>.*Já ofereci, depois Incompatível.*sem saber quando ela entrou.*Não vista/);
});

test("uma falha é dita, e a resposta de antes da limpeza não aparece", async () => {
  await show(new Error("Fora do ar.")).results.start();
  assert.equal(document.getElementById("offer-results-error").textContent, "Fora do ar.");
  let answer;
  const { results, view } = show(new Promise((resolve) => { answer = resolve; }));
  const waiting = results.start();
  results.reset();
  view.forget();
  answer(found());
  await waiting;
  assert.equal(text(), "");
});

test("cada fim e cada resposta do servidor tem uma frase", async () => {
  const values = (source, from, to) => [...source.slice(source.indexOf(from), source.indexOf(to)).matchAll(/= "(\w+)"/g)].map(([, name]) => name).sort();
  assert.deepEqual(values(await read("app/offers/results.py"), "class Ending", "COMPARABLE"), Object.keys(ENDINGS).sort());
  assert.deepEqual(values(await read("app/routers/offers.py"), "class Response", "ANSWERS ="), Object.keys(ANSWERS).sort());
});
