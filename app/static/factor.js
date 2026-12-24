// O segundo fator da própria conta: apresentar, cadastrar, trocar e remover. Sem acesso à página.
//
// A chave e os códigos de emergência ficam só em `state`, e só enquanto a tela deles está aberta.

const SECONDS = 15;
const NOTHING = { securing: false, enrollment: null, codes: null };

export function createFactor({ request, update, change, look, lookAgain, explain, askProof }) {
  // Uma recusa que pede a senha abre a confirmação e, depois dela, repete o que a pessoa pediu.
  function refused(failure, again) {
    if (askProof(failure, again)) return false;
    update({ error: explain(failure), wait: failure.wait });
    return failure.temporary;
  }

  function present(codigo) {
    return change("presenting", async () => {
      try {
        await request("/sessao/fator", { method: "POST", body: { codigo }, seconds: SECONDS });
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

  const secure = (securing) => update({ ...NOTHING, securing, error: null, notice: null, wait: 0 });
  const cancelEnrollment = () => update({ enrollment: null, error: null });

  return { present, start, activate, renewCodes, codesSaved, remove, secure, cancelEnrollment };
}
