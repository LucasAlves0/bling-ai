// O segundo fator da própria conta: apresentar, cadastrar, trocar e remover. Sem acesso à página.
//
// A chave e os códigos de emergência ficam só em `state`, e só enquanto a tela deles está aberta.

const SECONDS = 15;
const PASSWORD_SECONDS = 60; // dois cálculos de senha, com a fila
const NOTHING = { securing: false, enrollment: null, codes: null, sessions: null, pendingEmail: null };

export function createFactor({ request, update, change, look, lookAgain, explain, askProof }) {
  // Uma recusa que pede a senha abre a confirmação e, depois dela, repete o que a pessoa pediu.
  function refused(failure, again) {
    if (askProof(failure, again)) return false;
    update({ error: explain(failure), wait: failure.wait });
    return failure.temporary;
  }

  // `lost`: com um código de emergência, o servidor suspende o aplicativo antigo e pede outro cadastro.
  function present(codigo, lost = false) {
    return change("presenting", async () => {
      const body = { codigo, ...(lost && { perdi_o_aparelho: true }) };
      try {
        await request("/sessao/fator", { method: "POST", body, seconds: SECONDS });
      } catch (failure) {
        const told = refused(failure);
        // Sem resposta, o código pode ter sido aceito; com 401, a sessão terminou.
        if (failure.temporary || failure.status === 401) await look();
        return told;
      }
      await lookAgain();
      return true;
    });
  }

  function start() {
    return change("starting_factor", async () => {
      try {
        update({ enrollment: await request("/sessao/fator/cadastro", { method: "POST", seconds: SECONDS }) });
      } catch (failure) {
        if (failure.status === 401) await look();
        return refused(failure, start);
      }
      return false; // nada mudou para as outras abas
    });
  }

  function activate(codigo) {
    return change("activating", async () => {
      let done;
      try {
        done = await request("/sessao/fator/ativacao", { method: "POST", body: { codigo }, seconds: SECONDS });
      } catch (failure) {
        // A chave venceu, ou não há resposta: recomeçar é mais seguro do que supor.
        if (failure.reason === "nao_se_aplica" || failure.temporary) update({ enrollment: null });
        const told = refused(failure);
        if (failure.temporary || failure.status === 401) await look();
        return told;
      }
      update({ enrollment: null, codes: done.codigos });
      await lookAgain();
      return true;
    });
  }

  function renewCodes() {
    return change("renewing_codes", async () => {
      try {
        const { codigos } = await request("/sessao/fator/codigos", { method: "POST", seconds: SECONDS });
        update({ codes: codigos });
      } catch (failure) {
        if (failure.status === 401) await look();
        return refused(failure, renewCodes);
      }
      await look();
      return true;
    });
  }

  // Os códigos só saem da tela depois de o servidor saber que foram guardados.
  function codesSaved() {
    return change("saving_codes", async () => {
      try {
        await request("/sessao/fator/codigos/guardados", { method: "POST", seconds: SECONDS });
      } catch (failure) {
        return refused(failure);
      }
      update(NOTHING);
      await look();
      return true;
    });
  }

  function remove() {
    return change("removing_factor", async () => {
      try {
        await request("/sessao/fator/remocao", { method: "POST", seconds: SECONDS });
      } catch (failure) {
        if (failure.temporary || failure.status === 401) await look();
        return refused(failure, remove);
      }
      update({ notice: "Verificação em duas etapas desativada." });
      await lookAgain();
      return true;
    });
  }

  // O servidor confere a senha atual e o código antes de trocar. Se só o código falhar, a sessão espera por ele.
  function changePassword(senha, nova_senha, codigo) {
    return change("changing_password", async () => {
      let done;
      try {
        const body = { senha, nova_senha, ...(codigo && { codigo }) };
        done = await request("/sessao/senha", { method: "POST", body, seconds: PASSWORD_SECONDS });
      } catch (failure) {
        if (failure.temporary || failure.status === 401) await look();
        return refused(failure);
      }
      update({
        securing: false,
        notice: done.trocada
          ? "Senha trocada. Suas outras sessões foram encerradas."
          : "A senha não foi trocada, porque o código não conferiu. Confirme o segundo fator e tente de novo.",
      });
      await lookAgain();
      return true;
    });
  }

  // Abre uma parte das configurações, ou as fecha com false. As partes estão em auth.js.
  const secure = (securing) => update({ ...NOTHING, securing, error: null, notice: null, wait: 0 });
  const cancelEnrollment = () => update({ enrollment: null, error: null });

  return { present, start, activate, renewCodes, codesSaved, remove, changePassword, secure, cancelEnrollment };
}
