// As sessões abertas e o e-mail da própria pessoa. Sem acesso à página.

import { STALE } from "./http.js";

const SECONDS = 15;

export function createOwn({ request, state, update, change, look, lookAgain, explain, askProof, secure }) {
  async function refused(failure, again) {
    if (failure.temporary || failure.status === 401) await look();
    if (askProof(failure, again)) return false;
    update({ error: explain(failure), wait: failure.wait });
    return false;
  }

  function loadSessions(busy = "loading_sessions", notice = null) {
    return change(busy, async () => {
      try {
        update({ sessions: await request("/sessao/abertas", { seconds: SECONDS }), notice });
      } catch (failure) {
        return refused(failure);
      }
      return false;
    });
  }

  function openSessions() {
    secure("sessions");
    void present();
    return loadSessions();
  }

  // Sem resposta, a lista nova diz se a sessão ainda está aberta. A página não repete o pedido sozinha.
  async function endSession(id) {
    let notice = null;
    let unknown = false;
    await change("ending_session", async () => {
      try {
        const { encerrada } = await request(`/sessao/abertas/${id}/encerramento`, { method: "POST", seconds: SECONDS });
        notice = encerrada ? "Sessão encerrada." : "Essa sessão já tinha terminado.";
      } catch (failure) {
        unknown = failure.temporary;
        return refused(failure);
      }
      return false; // o outro aparelho descobre sozinho, na próxima consulta dele
    });
    if (notice) await loadSessions("ending_session", notice);
    if (!unknown || state.step !== "ready") return;
    await loadSessions("ending_session");
    if (state.error || state.step !== "ready") return;
    const open = state.sessions?.some((item) => item.id === id);
    update(open ? { error: "Não foi possível encerrar, e a sessão continua aberta. Tente de novo." } : { notice: "A sessão não está mais aberta." });
  }

  // Só o acesso em uso recebe um apelido: é o único que a pessoa sabe onde está.
  function nameSession(apelido) {
    return change("naming_session", async () => {
      let saved;
      try {
        saved = await request("/sessao/apelido", { method: "POST", body: { apelido }, seconds: SECONDS });
      } catch (failure) {
        return refused(failure);
      }
      update({
        sessions: state.sessions?.map((item) => (item.esta ? { ...item, apelido: saved.apelido } : item)) ?? null,
        notice: saved.apelido ? "Apelido salvo." : "Apelido retirado.",
      });
      return false;
    });
  }

  // A página pergunta sozinha ao abrir, e a resposta prende o computador à sessão atual. Uma falha não interessa a quem
  // está usando outra coisa: a tela das sessões pergunta de novo.
  async function present() {
    const who = state.person?.email;
    const where = state.company?.id;
    try {
      const computer = await request("/sessao/computador", { method: "POST", seconds: SECONDS });
      if (state.step === "ready" && state.person?.email === who && state.company?.id === where) update({ computer });
    } catch {
      // Continua desconhecido.
    }
  }

  function changeComputer(busy, path, body, notice) {
    return change(busy, async () => {
      try {
        await request(path, { method: "POST", body, seconds: SECONDS });
      } catch (failure) {
        // Sem resposta, só o servidor sabe como ficou. Uma sessão nova se apresenta sozinha.
        if (failure.reason !== STALE) await present();
        return refused(failure);
      }
      await present();
      update({ notice });
      return false;
    });
  }

  const askComputer = (nome) =>
    changeComputer("asking_computer", "/sessao/computador/pedido", { nome }, "Pedido feito. Mostre o número a quem administra a empresa.");
  const leaveComputer = () =>
    changeComputer("leaving_computer", "/sessao/computador/remocao", undefined, "Este computador não está mais autorizado.");

  function openEmail() {
    secure("email");
    return change("loading_email", async () => {
      try {
        update({ pendingEmail: (await request("/sessao/novo-email", { seconds: SECONDS })).email });
      } catch (failure) {
        return refused(failure);
      }
      return false;
    });
  }

  // O endereço atual continua valendo. O servidor não diz se o novo já é de outra conta.
  function requestEmail(email) {
    return change("requesting_email", async () => {
      try {
        await request("/sessao/novo-email", { method: "POST", body: { email }, seconds: SECONDS });
      } catch (failure) {
        return refused(failure, () => requestEmail(email));
      }
      update({ pendingEmail: email });
      return false;
    });
  }

  function cancelEmail() {
    return change("cancelling_email", async () => {
      let answer;
      try {
        answer = await request("/sessao/novo-email/cancelamento", { method: "POST", seconds: SECONDS });
      } catch (failure) {
        return refused(failure);
      }
      const done = answer.resultado === "cancelado";
      update({ pendingEmail: null, notice: done ? "Troca cancelada. O seu e-mail continua o mesmo." : "Não havia mais troca para cancelar. Confira o e-mail da sua conta." });
      if (!done) await look(); // outro aparelho pode ter concluído a troca
      return false;
    });
  }

  // `link` devolve o código guardado, e `forget` o apaga. Só com um clique, como na confirmação do e-mail.
  function useEmail(link, forget) {
    return change("using_email", async () => {
      try {
        await request("/sessao/novo-email/confirmacao", { method: "POST", body: { codigo: link() }, seconds: SECONDS });
      } catch (failure) {
        if (failure.temporary || failure.status === 401) await look();
        // O link não serve mais: insistir não adianta, e o motivo precisa continuar na tela.
        if (["link_recusado", "nao_se_aplica"].includes(failure.reason)) update({ ...forget(), notice: failure.message });
        else update({ error: explain(failure) });
        return failure.temporary;
      }
      update({ ...forget(), securing: false });
      await lookAgain();
      update({ notice: "E-mail trocado. Use o novo para entrar. Suas outras sessões foram encerradas." });
      return true;
    });
  }

  return { openSessions, endSession, nameSession, present, askComputer, leaveComputer, openEmail, requestEmail, cancelEmail, useEmail };
}
