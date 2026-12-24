// Aplica o tema antes de a página ser desenhada. Por isso é um script comum, no <head>, e não um módulo.
// É o único arquivo que guarda algo no navegador: uma de três palavras, que não dizem nada sobre a pessoa.
(() => {
  const KEY = "teseu-tema";
  const CHOICES = ["light", "dark", "auto"];
  const root = window.document.documentElement;
  const valid = (value) => (CHOICES.includes(value) ? value : "light");

  // O navegador pode recusar o armazenamento, como em janelas anônimas. O tema então vale até recarregar.
  function read() {
    try {
      return window.localStorage.getItem(KEY);
    } catch {
      return null;
    }
  }

  function apply(value) {
    root.dataset.theme = valid(value);
    window.dispatchEvent(new window.Event("teseu-tema"));
  }

  window.teseuTheme = {
    get choice() {
      return root.dataset.theme;
    },
    choose(value) {
      apply(value);
      try {
        window.localStorage.setItem(KEY, valid(value));
      } catch {
        // Sem armazenamento, a escolha vale só nesta página.
      }
    },
  };
  // A escolha feita em outra aba vale aqui também.
  window.addEventListener("storage", ({ key }) => key === KEY && apply(read()));
  apply(read());
})();
