# Sistema visual do Teseu

Teseu é o nome que as pessoas veem. O repositório, o banco, o cookie, as variáveis de ambiente e o endereço local continuam se chamando `bling-ai`, e o Bling continua sendo o nome da integração.

O guia completo, com o destino de entregas futuras, fica com o proprietário do projeto. Aqui está o que vale para o que existe. Os critérios para conferir uma tela estão em [ACCEPTANCE.md](ACCEPTANCE.md).

## Identidade

O símbolo é o **Fio de Ariadne**: duas curvas que se cruzam. Ele tem quatro densidades, porque muitos fios em um espaço pequeno viram um borrão.

| Desenho | Fios | Onde |
| --- | --- | --- |
| [`fio-inicio`](brand/fio-inicio.svg) | 16 | Acima da saudação, de 212 a 272 px |
| [`fio-login`](brand/fio-login.svg) | 11 | Na entrada, ao lado do nome |
| [`fio-menu`](brand/fio-menu.svg) | 7 | No topo das páginas |
| [`fio-chat`](brand/fio-chat.svg) | 5 | Junto de uma resposta |
| [`icone`](brand/icone.svg) | 5 | Aba do navegador e atalho no celular |

- Escreva "Teseu" em DM Sans 700, com o T maiúsculo. Ao lado do nome, o desenho é decorativo e fica fora do leitor de tela.
- Mantenha a proporção e um respiro. Sem gradiente, sombra, moldura, animação ou nome repetido na mesma tela.
- [`teseu-claro`](brand/teseu-claro.svg) e [`teseu-escuro`](brand/teseu-escuro.svg) são a assinatura em curvas, para lugares sem a fonte. O nome do arquivo diz o fundo em que cada uma vai.

## Onde cada coisa fica

| Arquivo em `app/static/` | Conteúdo |
| --- | --- |
| `tokens.css` | Os valores: cores dos dois temas, tipografia, raios, medidas e tempo. É a única folha que escreve uma cor |
| `components.css` | As peças: botões, campos, senha, menus, janelas, tabelas, listas, estados e tema |
| `layout.css` | A disposição de cada tela |
| `theme.js`, `theme-control.js` | Aplicar e escolher o tema |
| `menu.js` | Fechar menus por teclado, por um clique fora e ao escolher um item |
| `icons.svg` | Os desenhos usados, em um arquivo só. O traço segue a cor do texto |
| `fonts/` | DM Sans 400 e 700, com a licença |

## Valores

As cores têm nome de função, e não de tom: quem escreve uma tela pede `--muted`, e o tema decide qual é.

| Nome | Claro | Escuro | Uso |
| --- | --- | --- | --- |
| `accent` / `on-accent` | #008266 / #FFFFFF | #49D4AB / #111918 | Botão principal e o texto dele |
| `accent-text` | #056C57 | #6FDBBC | Links, seleção e foco |
| `bg` / `paper` | #FFFFFF | #191A1C / #222326 | Página e superfície elevada |
| `nav` / `hover` | #F7F8F9 / #F0F2F4 | #141517 / #2C2E31 | Lateral e realce |
| `ink` / `text` / `muted` | #191C20 / #32363C / #656B74 | #F4F5F6 / #E3E4E7 / #B1B5BF | Título, corpo e apoio |
| `field` | #858B93 | #858B93 | Contorno de campos e botões secundários |
| `edge` / `border` | #E6E8EB / #DFE2E6 | #303236 / #3D3F44 | Linhas que só separam |
| `alert` | #B93434 | #FF9292 | Erro e ação que tira algo de alguém |

- **Tipografia:** DM Sans, com a fonte do sistema como reserva. Texto de 16 px com linha 1,45; respostas com 1,6.
- **Formas:** raio de 16 px em blocos, 12 em campos e botões, 22 no campo de pergunta. Contornos em vez de sombras: sombra só no que flutua.
- **Medidas:** 47 px de altura em formulários e 44 px de área de toque.

## Peças

- **Botão:** o comum é o principal, e cada tela tem um. `secondary` tem contorno, `quiet` não tem, `danger` tira algo de alguém e pede confirmação, `link` fica no meio de um texto.
- **Senha:** `.password` com `.reveal`. O olho é um campo de marcar, com nome e estado para o teclado e o leitor de tela.
- **Estado:** sempre um texto. `.loading`, `.warning`, `.notice` e `.empty` só o reforçam. Um campo com erro leva `aria-invalid`.
- **Menu:** `<details class="menu-holder">` com um `.menu` dentro. O foco volta ao botão ao fechar.
- **Janela:** `<dialog>` com título associado. O navegador prende o foco nela.
- **Desenho novo:** acrescente o traçado em `icons.svg` e use `icon("nome")`, ou o `<use>` no HTML. Um teste acusa o que falta e o que sobra.

## Temas

Claro, escuro e igual ao sistema. **Sem uma escolha, a página é clara**, mesmo em um computador no modo escuro.

`theme.js` é um script comum, no `<head>`: roda antes do corpo da página, e por isso não há clarão. Um módulo rodaria tarde demais, e a política de conteúdo não aceita código escrito no HTML. No modo automático, quem acompanha o sistema é o CSS.

É o único arquivo que grava algo no navegador: uma de três palavras, na chave `teseu-tema`.

## Acessibilidade

O alvo é a WCAG 2.2, nível AA. `tests/ui/design.test.mjs` calcula o contraste de cada par de cores nos dois temas, a partir do próprio `tokens.css`. Uma paleta não prova que uma tela é acessível: o resto está em [ACCEPTANCE.md](ACCEPTANCE.md).

## Fontes e licenças

DM Sans usa a [SIL Open Font License 1.1](../../app/static/fonts/OFL.txt), que acompanha os arquivos e precisa continuar com eles. As fontes saem daqui, nunca de um serviço externo: a política de conteúdo só aceita `font-src 'self'`. A marca e os desenhos são do projeto.

## Diferenças em relação ao guia

| Guia | Aqui | Motivo |
| --- | --- | --- |
| Contorno de campo #D9DCDF | #858B93 | O tom do guia tem contraste de 1,38 e não mostra onde fica o campo. O próprio guia recomenda este |
| Texto auxiliar em dois tons, `muted` e `soft` | Só `muted` | A diferença não era percebida, e um nome a menos evita o uso errado |
| Link na cor de destaque | `accent-text`, mais escuro | Mantém 4,5 também sobre a lateral e as seleções |
| "Tenho um convite", na entrada | Só a explicação | O convite abre pelo link do e-mail. Um botão não teria para onde ir |
