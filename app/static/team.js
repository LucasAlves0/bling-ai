// A gestão da equipe, sem acesso à página. O team-view.js desenha o que está em `state`.
//
// Cada mudança leva a versão do que estava na tela. Repetir um pedido sem resposta é seguro: se o primeiro deu
// certo, o servidor recusa o segundo e nada acontece duas vezes.

const SECONDS = 20;
const VERIFY_SECONDS = 75; // o servidor insiste por até 60
const UNSURE = "Não sabemos se a mudança foi feita, porque a resposta não chegou. Confira a situação atual antes de repetir.";

const FILTER = { busca: "", perfil: "", situacao: "active", unidade: "" };
const TRAIL = { de: "", ate: "", acao: "", resultado: "" };
const EMPTY = {
  section: "people", // people | invitations | units | links | computers | integrations | rules | assistant | trail
  people: null, // a resposta do servidor: pessoas, página e o que esta pessoa concede
  filter: FILTER,
  page: 1,
  invitations: null,
  units: null,
  links: null, // as lojas e pessoas ligadas ao Bling, e a conexão em que foram vistas
  computers: null,
  integrations: null, // a situação de cada conector
  rules: null, // a regra em vigor, o rascunho, as antigas e as situações da conta
  simulation: null,
  assistant: null, // os modelos conhecidos, os aprovados e se está ligado
  trail: null, // { registros, continua }
  trailFilter: TRAIL,
  dialog: null, // { kind: "access" | "invite" | "rename" | "authorize" | "confirm", … }
  loading: false,
  failed: null, // a lista não pôde ser lida
  busy: null, // a mudança em andamento
  notice: null,
  error: null,
};

// O começo do dia escolhido, no relógio de quem escolheu. `days` avança: o fim do período é o começo do dia seguinte.
export function startOfDay(day, days = 0) {
  if (!day) return "";
  const [year, month, date] = day.split("-").map(Number);
  return new Date(year, month - 1, date + days).toISOString();
}

const filled = (values) => Object.fromEntries(Object.entries(values).filter(([, value]) => value));

export function createTeam({ request, askProof, onChange = () => {}, onDisconnect = () => {} }) {
  const state = { ...EMPTY, open: false };
  let turn = 0; // muda quando a pessoa ou a empresa muda: respostas do turno anterior são ignoradas
  let reading = 0;

  function update(changes) {
    Object.assign(state, changes);
    onChange(state);
  }

  const reads = {
    async people() {
      const { filter, page } = state;
      const [people, units] = await Promise.all([
        request("/equipe/pessoas/consulta", { method: "POST", body: { ...filled(filter), pagina: page }, seconds: SECONDS }),
        request("/equipe/unidades", { seconds: SECONDS }),
      ]);
      return { people, units };
    },
    // As unidades e o que esta pessoa concede servem ao formulário do convite.
    async invitations() {
      const [invitations, units, people] = await Promise.all([
        request("/equipe/convites", { seconds: SECONDS }),
        request("/equipe/unidades", { seconds: SECONDS }),
        state.people ?? request("/equipe/pessoas/consulta", { method: "POST", body: filled(FILTER), seconds: SECONDS }),
      ]);
      return { invitations, units, people };
    },
    units: async () => ({ units: await request("/equipe/unidades", { seconds: SECONDS }) }),
    links: async () => ({ links: await request("/equipe/vinculos", { seconds: SECONDS }) }),
    computers: async () => ({ computers: await request("/equipe/computadores", { seconds: SECONDS }) }),
    integrations: async () => ({ integrations: await request("/integracoes", { seconds: SECONDS }) }),
    // Sem o Bling, a regra ainda pode ser lida: as situações da conta só completam o formulário.
    async rules() {
      const [rules, catalog] = await Promise.all([
        request("/regras", { seconds: SECONDS }),
        request("/pedidos/vendas/situacoes", { seconds: VERIFY_SECONDS }).catch(() => null),
      ]);
      return { rules: { ...rules, situacoes: catalog?.situacoes ?? null }, simulation: null };
    },
    async assistant() {
      const [found, consumo, pesquisa] = await Promise.all([
        request("/assistente/configuracao", { seconds: SECONDS }),
        request("/assistente/consumo", { seconds: SECONDS }),
        request("/assistente/pesquisa", { seconds: SECONDS }),
      ]);
      return { assistant: { ...found, consumo, pesquisa } };
    },
    trail: async () => ({ trail: await readTrail() }),
  };

  function readTrail(antes = "") {
    const { de, ate, acao, resultado } = state.trailFilter;
    const wanted = filled({ de: startOfDay(de), ate: startOfDay(ate, 1), acao, resultado, antes });
    return request(`/equipe/auditoria?${new URLSearchParams(wanted)}`, { seconds: SECONDS });
  }

  // Só a última leitura pedida é desenhada: trocar de filtro depressa não mostra o resultado do anterior.
  async function load() {
    const mine = ++reading;
    const current = turn;
    update({ loading: true, failed: null });
    let changes;
    try {
      changes = await reads[state.section]();
    } catch (failure) {
      changes = { failed: failure.message };
    }
    if (mine === reading && current === turn) update({ ...changes, loading: false });
  }

  async function act(busy, path, body, message) {
    if (state.busy) return;
    const current = turn;
    update({ busy, error: null, notice: null });
    let answer;
    try {
      answer = await request(path, { method: "POST", body, seconds: SECONDS });
    } catch (failure) {
      if (current !== turn) return;
      update({ busy: null });
      if (askProof(failure, () => act(busy, path, body, message))) return;
      if (failure.temporary) update({ error: UNSURE });
      else {
        // O que estava na tela já não é o que está gravado: o formulário não serve mais.
        const old = failure.reason === "nao_se_aplica";
        update({ error: failure.message, ...(old && { dialog: null }) });
        if (!old) return;
      }
      return load();
    }
    if (current !== turn) return;
    update({ busy: null, dialog: null, notice: message(answer) });
    return load();
  }

  // Não muda nada: se falhar, a frase do servidor basta, e a situação lida em seguida mostra a falha anotada.
  async function verify() {
    if (state.busy) return;
    const current = turn;
    update({ busy: "verifying", error: null, notice: null });
    try {
      const integrations = await request("/integracoes/bling/verificacao", { method: "POST", seconds: VERIFY_SECONDS });
      if (current === turn) update({ busy: null, integrations, notice: "O Bling respondeu agora." });
    } catch (failure) {
      if (current !== turn) return;
      update({ busy: null, error: failure.message });
      await load();
    }
  }

  async function simulateRules(period) {
    if (state.busy) return;
    const current = turn;
    update({ busy: "simulating", error: null, notice: null, simulation: null });
    try {
      const found = await request("/regras/rascunho/simulacao", { method: "POST", body: period, seconds: VERIFY_SECONDS });
      if (current === turn) update({ busy: null, simulation: { ...found, periodo: period } });
    } catch (failure) {
      if (current === turn) update({ busy: null, error: failure.message });
    }
  }

  function show(section) {
    update({ section, notice: null, error: null, dialog: null });
    return load();
  }

  function reset() {
    turn += 1;
    update({ ...EMPTY, open: false });
  }

  function start() {
    update({ open: true });
    return load();
  }

  const open = (dialog) => update({ dialog, error: null, notice: null });
  const close = () => state.busy || update({ dialog: null, error: null });
  const done = (text) => () => text;
  const draft = () => ({ id: state.rules.rascunho.id, versao: state.rules.rascunho.versao });
  // A geração é a da conexão que está na tela: se a empresa conectou de novo, o servidor recusa.
  const seen = (wanted) => ({ ...wanted, geracao: state.links.conexao.geracao });

  return {
    state,
    load,
    show,
    start,
    reset,
    open,
    close,
    search(filter) {
      update({ filter: { ...FILTER, situacao: "", ...filter }, page: 1, notice: null, error: null });
      return load();
    },
    goTo(page) {
      update({ page });
      return load();
    },
    filterTrail(trailFilter) {
      update({ trailFilter });
      return load();
    },
    async moreTrail() {
      if (state.loading) return;
      const mine = ++reading;
      const current = turn;
      const seen = state.trail;
      update({ loading: true, failed: null });
      try {
        const next = await readTrail(seen.registros.at(-1).id);
        if (mine !== reading || current !== turn) return;
        update({ trail: { registros: [...seen.registros, ...next.registros], continua: next.continua }, loading: false });
      } catch (failure) {
        if (mine === reading && current === turn) update({ failed: failure.message, loading: false });
      }
    },
    verify,
    simulateRules,
    saveRules: (regra) => act("saving", "/regras/rascunho", { versao: state.rules.rascunho?.versao ?? null, regra }, done("Rascunho gravado. Simule e publique quando estiver pronto.")),
    discardRules: () => act("confirming", "/regras/rascunho/descarte", draft(), done("Rascunho descartado.")),
    publishRules: () => act("confirming", "/regras/rascunho/publicacao", { ...draft(), ativa: state.rules.ativa.id }, done("Regra publicada. Ela vale para as próximas consultas.")),
    restoreRules: ({ id, numero }) => act("confirming", `/regras/${id}/restauracao`, { versao: state.rules.rascunho?.versao ?? null }, done(`Versão ${numero} copiada para o rascunho.`)),
    saveAssistant: (wanted) => act("saving", "/assistente/configuracao", wanted, done("Configuração do assistente gravada.")),
    saveWeb: (wanted) => act("saving", "/assistente/pesquisa", wanted, done("Pesquisa na internet gravada.")),
    turnAssistantOff: () => act("confirming", "/assistente/desligamento", undefined, done("Assistente desligado.")),
    disconnect: () => act("confirming", "/auth/bling/disconnect", undefined, () => {
      onDisconnect(); // os pedidos na tela eram da conexão que acabou
      return "A empresa foi desconectada do Bling.";
    }),
    changeAccess: ({ id, nome, versao }, wanted) =>
      act("saving", `/equipe/pessoas/${id}/acesso`, { versao, ...wanted }, done(`Acesso de ${nome} atualizado.`)),
    dismiss: ({ id, nome, versao }) =>
      act("confirming", `/equipe/pessoas/${id}/desligamento`, { versao }, done(`${nome} não tem mais acesso a esta empresa.`)),
    endSessions: ({ id, nome }) =>
      act("confirming", `/equipe/pessoas/${id}/sessoes/encerramento`, undefined, ({ encerradas }) =>
        encerradas ? `Sessões de ${nome} encerradas nesta empresa: ${encerradas}.` : `${nome} não tinha sessões abertas nesta empresa.`),
    invite: (wanted) => act("saving", "/equipe/convites", wanted, done(`Convite para ${wanted.email} registrado. O link vai só para esse e-mail.`)),
    resend: ({ id, email }) => act("resending", `/equipe/convites/${id}/reenvio`, undefined, done(`Outro link será enviado a ${email}. O anterior deixou de valer.`)),
    withdraw: ({ id, email }) => act("confirming", `/equipe/convites/${id}/cancelamento`, undefined, done(`Convite para ${email} cancelado.`)),
    addUnit: (nome) => act("adding", "/equipe/unidades", { nome }, done(`Unidade ${nome} criada.`)),
    renameUnit: ({ id, versao }, nome) => act("saving", `/equipe/unidades/${id}/nome`, { nome, versao }, done(`Unidade renomeada para ${nome}.`)),
    closeUnit: ({ id, nome, versao }) => act("confirming", `/equipe/unidades/${id}/desativacao`, { versao }, done(`Unidade ${nome} desativada.`)),
    linkStore: (codigo, unidade) =>
      act("linking", "/equipe/vinculos/lojas", seen({ codigo, id_unidade: unidade.id }), done(`Loja ${codigo} ligada a ${unidade.nome}.`)),
    linkDeposit: (codigo, unidade) =>
      act("linking", "/equipe/vinculos/depositos", seen({ codigo, id_unidade: unidade.id }), done(`Depósito ${codigo} ligado a ${unidade.nome}.`)),
    linkPerson: (tipo, codigo, person) =>
      act("linking", "/equipe/vinculos/pessoas", seen({ tipo, codigo, id_pessoa: person.id }), done(`Código ${codigo} ligado a ${person.nome}.`)),
    unlink: (kind, { id, codigo }) =>
      act("confirming", `/equipe/vinculos/${kind}/${id}/remocao`, undefined, done(`Código ${codigo} desligado.`)),
    authorize: ({ id, nome }, unidade) =>
      act("saving", `/equipe/computadores/${id}/autorizacao`, { id_unidade: unidade }, done(`${nome} autorizado.`)),
    removeComputer: ({ id, nome }) =>
      act("confirming", `/equipe/computadores/${id}/remocao`, undefined, done(`${nome} não está mais autorizado.`)),
  };
}
