// O tema (theme.js e theme-control.js) na página real do convite, sem rede.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, beforeEach, test } from "node:test";

import { JSDOM } from "jsdom";

const html = await readFile(new URL("../../app/static/invitation.html", import.meta.url), "utf8");
const dom = new JSDOM(html, { url: "http://bling-ai.localhost:8000/convite" });
const { window } = dom;
const { document } = window;
after(() => window.close());
Object.assign(globalThis, { window, document });

const KEY = "teseu-tema";
const root = document.documentElement;
const option = (value) => document.querySelector(`#theme [value="${value}"]`);
const checked = () => document.querySelector("#theme input:checked").value;
const changedElsewhere = (key) => window.dispatchEvent(new window.StorageEvent("storage", { key }));

await import("../../app/static/theme.js");
const first = { theme: root.dataset.theme, stored: window.localStorage.length };
const { installThemeControl } = await import("../../app/static/theme-control.js");
installThemeControl();

beforeEach(() => window.teseuTheme.choose("light"));

test("o primeiro acesso é claro, e nada é guardado sem uma escolha", () => {
  assert.deepEqual(first, { theme: "light", stored: 0 });
  assert.deepEqual([document.getElementById("theme").hidden, checked()], [false, "light"]);
});

test("a escolha vale na hora e é a única coisa guardada", () => {
  for (const value of ["dark", "auto", "light"]) {
    option(value).click();
    assert.deepEqual([root.dataset.theme, checked(), window.localStorage.getItem(KEY)], [value, value, value]);
  }
  assert.equal(window.localStorage.length, 1);
});

test("a escolha feita em outra aba aparece aqui, e um valor estranho vira claro", () => {
  window.localStorage.setItem(KEY, "dark");
  changedElsewhere("outra-chave");
  assert.equal(root.dataset.theme, "light");
  changedElsewhere(KEY);
  assert.deepEqual([root.dataset.theme, checked()], ["dark", "dark"]);
  window.localStorage.setItem(KEY, '"><script>');
  changedElsewhere(KEY);
  assert.deepEqual([root.dataset.theme, checked()], ["light", "light"]);
});

test("sem armazenamento no navegador, o tema ainda muda nesta página", () => {
  const { Storage } = window;
  const { getItem, setItem } = Storage.prototype;
  Storage.prototype.setItem = Storage.prototype.getItem = () => { throw new Error("bloqueado"); };
  try {
    option("dark").click();
    assert.equal(root.dataset.theme, "dark");
    changedElsewhere(KEY);
    assert.equal(root.dataset.theme, "light");
  } finally {
    Object.assign(Storage.prototype, { getItem, setItem });
  }
});

test("sem o theme.js, a página fica clara e não oferece uma escolha sem efeito", () => {
  const theme = window.teseuTheme;
  window.teseuTheme = undefined;
  installThemeControl();
  assert.equal(document.getElementById("theme").hidden, true);
  window.teseuTheme = theme;
  installThemeControl();
  assert.equal(document.getElementById("theme").hidden, false);
});
