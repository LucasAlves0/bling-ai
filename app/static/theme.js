// Aplica o tema antes de a página ser desenhada. Por isso é um script comum, no <head>, e não um módulo.
// É o único arquivo que guarda algo no navegador: uma de três palavras, que não dizem nada sobre a pessoa.
//
// São dois valores. O de quem ainda não entrou é do navegador e fica. O da conta vem do servidor e está aqui só
// para a página não piscar ao recarregar: ele sai quando a pessoa sai, e o próximo não o vê.
(() => {
  const KEY = "teseu-tema";
  const ACCOUNT = "teseu-tema-conta";
  const CHOICES = ["light", "dark", "auto"];
  const root = window.document.documentElement;
  const valid = (value) => (CHOICES.includes(value) ? value : "light");

  // O navegador pode recusar o armazenamento, como em janelas anônimas. O tema então vale até recarregar.
  function read(key) {
    try {
      return window.localStorage.getItem(key);
    } catch {
      return null;
    }
  }

  function write(key, value) {
    try {
      if (value === null) window.localStorage.removeItem(key);
      else window.localStorage.setItem(key, valid(value));
    } catch {
      // Sem armazenamento, a escolha vale só nesta página.
    }
  }

  function apply(value) {
    root.dataset.theme = valid(value);
    window.dispatchEvent(new window.Event("teseu-tema"));
  }

  const current = () => read(ACCOUNT) ?? read(KEY);

  window.teseuTheme = {
    get choice() {
      return root.dataset.theme;
    },
    // Há uma pessoa conectada, e o tema é o que ela guardou na conta.
    get account() {
      return read(ACCOUNT) !== null;
    },
    choose(value) {
      apply(value);
      write(KEY, value);
    },
    // O tema da conta. Com null, a pessoa saiu, e volta o deste navegador.
    follow(value) {
      const before = root.dataset.theme;
      if (value === null && read(ACCOUNT) === null) return;
      write(ACCOUNT, value);
      const next = valid(value ?? read(KEY));
      if (next !== before) apply(next);
    },
  };
  // A escolha feita em outra aba vale aqui também.
  window.addEventListener("storage", ({ key }) => [KEY, ACCOUNT].includes(key) && apply(current()));
  apply(current());
})();
