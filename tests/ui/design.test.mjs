// O sistema visual: contraste dos dois temas, cores só em tokens.css e desenhos que existem.
import assert from "node:assert/strict";
import { readFile, readdir } from "node:fs/promises";
import { test } from "node:test";

const STATIC = new URL("../../app/static/", import.meta.url);
const read = (name) => readFile(new URL(name, STATIC), "utf8");
const names = await readdir(STATIC);
const files = Object.fromEntries(await Promise.all(
  names.filter((name) => /\.(css|html|js|svg)$/.test(name)).map(async (name) => [name, await read(name)])));

// Cada nome vira [claro, escuro]. Uma cor só vale para os dois.
const colors = new Map();
for (const [, name, value] of files["tokens.css"].matchAll(/--([\w-]+): ((?:light-dark\()?#[^;]+);/g)) {
  const found = value.match(/#[0-9a-f]{6}\b/gi);
  if (found) colors.set(name, [found[0], found[1] ?? found[0]]);
}

function luminance(hex) {
  const [r, g, b] = [1, 3, 5].map((start) => Number.parseInt(hex.slice(start, start + 2), 16) / 255)
    .map((part) => (part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(one, other) {
  const [light, dark] = [luminance(one), luminance(other)].sort((a, b) => b - a);
  return (light + 0.05) / (dark + 0.05);
}

// WCAG 2.2: 4,5 para textos (1.4.3) e 3 para o que identifica um controle (1.4.11).
const PAIRS = [
  [4.5, ["ink", "text", "muted", "accent-text", "alert"], ["bg", "paper", "nav", "hover"]],
  [4.5, ["ink", "text", "accent-text"], ["tint", "indicate"]],
  [4.5, ["on-accent"], ["accent", "accent-press"]],
  [3, ["field", "accent", "accent-text", "alert"], ["bg", "paper", "nav"]],
];

test("textos e controles têm contraste suficiente nos dois temas", () => {
  for (const [least, fronts, backs] of PAIRS) {
    for (const front of fronts) {
      for (const back of backs) {
        for (const [index, theme] of ["claro", "escuro"].entries()) {
          const ratio = contrast(colors.get(front)[index], colors.get(back)[index]);
          assert.ok(ratio >= least, `${front} sobre ${back}, no ${theme}: ${ratio.toFixed(2)}`);
        }
      }
    }
  }
});

test("as cores da marca são as aprovadas", () => {
  assert.deepEqual(colors.get("accent"), ["#008266", "#49d4ab"]);
  assert.match(files["icon.svg"], /#008266/);
});

test("fora de tokens.css, nenhuma folha inventa uma cor", () => {
  const code = `${files["components.css"]}${files["layout.css"].replace(/#enrollment-qr[^}]*}/g, "")}`.replace(/\/\*[\s\S]*?\*\//g, "");
  assert.doesNotMatch(code, /#[0-9a-f]{3,8}\b(?![^{]*\{)|rgba?\(|hsla?\(/i);
  const used = [...code.matchAll(/var\(--([\w-]+)\)/g)].map(([, name]) => name);
  for (const name of new Set(used)) assert.match(files["tokens.css"], new RegExp(`--${name}:`), name);
});

test("todo desenho usado existe, e nenhum arquivo sem uso é publicado", () => {
  const drawn = new Set([...files["icons.svg"].matchAll(/<symbol id="([\w-]+)"/g)].map(([, id]) => id));
  const pages = names.filter((name) => /\.(html|js)$/.test(name)).map((name) => files[name]).join("\n");
  const used = new Set([
    ...[...pages.matchAll(/icons\.svg#([\w-]+)/g)].map(([, id]) => id),
    ...[...pages.matchAll(/\bicon\("([\w-]+)"\)/g)].map(([, id]) => id),
  ]);
  assert.deepEqual([...used].filter((id) => !drawn.has(id)), []);
  assert.deepEqual([...drawn].filter((id) => !used.has(id)), []);
});

test("nenhuma página usa estilo ou script embutido, que a política de conteúdo recusaria", () => {
  for (const name of names.filter((file) => file.endsWith(".html"))) {
    assert.doesNotMatch(files[name], /<style|\sstyle=|\son\w+=|<script(?![^>]*\ssrc=)/, name);
    for (const sheet of ["tokens", "components", "layout"]) assert.ok(files[name].includes(`/static/${sheet}.css`), name);
    // Antes das folhas não importa; antes do corpo, sim: é o que evita o clarão.
    assert.match(files[name], /<script src="\/static\/theme\.js"><\/script>\s*(<script[^>]*><\/script>\s*)?<\/head>/, name);
  }
});

test("a rolagem da tabela contém também o texto que só o leitor de tela lê", async () => {
  // Um elemento com posição absoluta sai da área de rolagem se ela não for a referência dele.
  const css = await readFile(new URL("../../app/static/components.css", import.meta.url), "utf8");
  assert.match(css, /\.table \{ position: relative;[^}]*overflow-x: auto/);
});

test("o estilo de uma peça da aplicação não alcança as páginas abertas por link", async () => {
  // As páginas dividem as folhas de estilo. O botão "Enviar o link" já virou um círculo por ter o `id` do botão do chat.
  const css = (await Promise.all(["components.css", "layout.css"].map(read))).join("\n");
  // Dentro de ".composer" o estilo só vale no chat, que essas páginas não têm.
  const loose = css.replaceAll(/\.composer #[a-z][\w-]*/g, "");
  const styled = new Set([...loose.matchAll(/(?:^|[\s,(>~+])#([a-z][\w-]*)/gm)].map(([, id]) => id));
  assert.ok(styled.has("account"), "a busca precisa encontrar os estilos por id");
  for (const page of ["invitation.html", "password.html", "not-found.html"]) {
    const ids = [...(await read(page)).matchAll(/ id="([^"]+)"/g)].map(([, id]) => id);
    assert.deepEqual(ids.filter((id) => styled.has(id)), [], page);
  }
});

test("o estilo das listas de números não alcança os filtros de Operações", async () => {
  // Os dois usam a classe "counts". Uma regra solta já empilhou os filtros, e nenhum teste de texto notaria.
  const css = await readFile(new URL("../../app/static/components.css", import.meta.url), "utf8");
  assert.doesNotMatch(css, /^\.counts\b/m);
  assert.match(css, /^ul\.counts \{ display: grid/m);
});
