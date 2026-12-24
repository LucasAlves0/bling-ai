// O nome e as preferências da própria pessoa. Sem acesso à página.
//
// `state.preferences` guarda só o que o servidor confirmou. O que ainda está sendo salvo fica em `state.trying`.

const SECONDS = 15;

export function createProfile({ request, state, update, change, look, explain }) {
  // Sem resposta, a gravação pode ter acontecido. A página pergunta como ficou, e nunca envia de novo sozinha.
  function save(busy, path, body, { confirmed, notice, apply }) {
    let saved = false;
    return change(busy, async () => {
      try {
        apply(await request(path, { method: "POST", body, seconds: SECONDS }));
      } catch (failure) {
        if (failure.temporary || [401, 403, 409].includes(failure.status)) await look();
        if (state.step !== "ready") return false; // a tela de entrada já explica o motivo
        if (!failure.temporary || state.unconfirmed || !confirmed()) {
          update({ error: explain(failure), wait: failure.wait });
          return false;
        }
      }
      saved = true;
      update({ notice });
      return true;
    }).then(() => saved);
  }

  // `seen` é o nome que a tela mostrava: o servidor recusa se outro acesso o tiver mudado depois.
  const rename = (nome, seen) => save("saving_name", "/sessao/nome", { nome, nome_atual: seen }, {
    apply: (answer) => update({ person: { ...state.person, name: answer.nome } }),
    confirmed: () => state.person.name === nome,
    notice: "Nome salvo.",
  });

  const store = (chosen) => save("saving_preferences", "/sessao/preferencias", chosen, {
    apply: (answer) => update({ preferences: answer }),
    confirmed: () => Object.entries(chosen).every(([name, value]) => state.preferences[name] === value),
    notice: "Preferências salvas.",
  });

  // A escolha vale na hora. Uma segunda, feita enquanto a primeira é salva, vai em seguida. Se o servidor não
  // confirmar, volta o último valor que ele guardou.
  async function prefer(choice) {
    if (state.busy && state.busy !== "saving_preferences") return;
    update({ trying: { ...state.trying, ...choice } });
    if (state.busy) return;
    while (state.trying) {
      const sent = state.trying;
      const saved = await store(sent);
      if (!saved || state.trying === sent) update({ trying: null });
    }
  }

  return { rename, prefer };
}
