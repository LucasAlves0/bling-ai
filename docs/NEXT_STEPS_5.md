# Prontidão da entrega 5

Análise feita em 24/12/2026, depois do aceite da entrega 4. **Na data desta análise, nada da entrega 5 estava integrado.** Consulte o estado remoto e local e a autorização do proprietário antes de começar ou retomar. O escopo é o do [ROADMAP.md](ROADMAP.md#5-interface-moderna-e-perfil-pessoal).

## Falta antes de começar

1. **O guia de design do Teseu precisa entrar no repositório.** Ele foi definido fora daqui, e só há menções a ele. A 5.1 depende do nome, do logotipo, das cores nos dois temas, da tipografia e da licença das fontes.
2. **As decisões do fim desta página.** Nenhuma impede a 5.1.

## O que existe hoje

HTML, CSS e JavaScript sem framework e sem etapa de compilação. São três páginas:

| Página | Endereços | Conteúdo |
| --- | --- | --- |
| `index.html` | `/`, `/confirmar-email`, `/novo-email` | 17 painéis, um visível por vez, e 5 diálogos |
| `invitation.html` | `/convite` | Aceite, com e sem conta |
| `password.html` | `/redefinir-senha` | Pedido do link e senha nova |

| Parte | Regras, sem acesso à página | Desenho |
| --- | --- | --- |
| Entrada, empresa e saída | `auth.js` | `auth-view.js` |
| Segundo fator | `factor.js` | `factor-view.js` |
| Próprias sessões e e-mail | `own.js` | `own-view.js` |
| Pedidos, total e chat | `sales.js` | `sales-view.js` |
| Equipe | `team.js` | `team-view.js` |
| Convite e recuperação | `link.js`, em comum | `invitation.js`, `password.js` |
| Base | `http.js`, `ui.js`, `app.js` | `style.css` |

Essa separação é o que torna o redesign viável: mudam os arquivos da coluna da direita, e as regras ficam.

As cores já são variáveis no começo do `style.css`, com os dois temas em `light-dark()`. Hoje o tema segue o do sistema. Uma escolha manual só precisa mudar o `color-scheme` da página.

## O que o redesign precisa preservar

**Contratos do servidor**

| Contrato | Por que importa |
| --- | --- |
| `GET /sessao`: `etapa`, `pode`, `impedimento`, `unidades`, `empresas`, `fator` | A página desenha o que ele diz, sem deduzir pelo perfil |
| `motivo` e `espera` nas recusas | Decidem entre pedir a senha, esperar ou voltar à entrada |
| `versao` nas mudanças de equipe | Vem da tela e volta como veio; um 409 mostra os dados novos |
| Rotas em `app/route_rules.py` | Uma página ou rota nova sem classificação impede a API de iniciar |
| `activity=False` no que a página chama sozinha | Sem isso, uma aba esquecida nunca expira |

**Comportamentos**

- Os dados saem da tela ao sair e ao mudar de pessoa, empresa ou permissão, antes de qualquer pedido.
- A página só diz que a pessoa saiu depois que o servidor confirma.
- Uma mudança sem resposta não é sucesso e não se repete sozinha.
- O código de um link sai do endereço antes de tudo, e só um clique o usa.
- Textos do servidor e do Bling entram como texto, nunca como HTML.
- O foco vai para o título quando a tela muda. O QR code é sempre escuro sobre branco.
- Os nomes da trava e do canal entre abas continuam iguais: com nomes diferentes, uma aba antiga e uma nova não se enxergam.

## Impactos do redesign

| Mudança | Impacto | Cuidado |
| --- | --- | --- |
| Fontes próprias | A política de segurança da página bloqueia qualquer fonte: não há `font-src` | Guardar os arquivos no projeto e liberar só `font-src 'self'`. Nunca um serviço externo |
| Estilos em linha e bibliotecas de componentes | Bloqueados por `style-src 'self'` | Classes no `style.css`. Não afrouxar a política |
| Trocar o HTML | Os testes de página e o roteiro do Chrome acham os elementos pelo `id` | Manter os `id`. Mudar um deles é mudar o teste no mesmo commit |
| Nome Teseu | Aparece nas páginas, nos assuntos dos e-mails e no aplicativo autenticador (`ISSUER`) | Só cadastros novos mostrariam o nome novo no autenticador. Repositório, banco, cookie e endereço local não mudam |
| Barra lateral | Hoje há duas áreas, Pedidos e Equipe, em abas | Biblioteca e alertas não existem: ficam ocultos até as entregas 13 e 14 |
| Tema escolhido | Precisa valer antes de desenhar, senão a página pisca | O código que o aplica fica em um arquivo próprio: a política não aceita código no HTML |

## O que falta no servidor

| Item | Hoje | Consequência |
| --- | --- | --- |
| Editar o nome | A API só lê `users` | Migração, ação na trilha da conta e rota nova |
| Preferências | Não existem | Migração, se valerem em todos os aparelhos |
| Identificar o computador | A sessão não guarda aparelho nem endereço, de propósito | Decisão de privacidade antes da migração |
| Seletor de unidade | `GET /sessao` devolve só os nomes das unidades, e o Bling ainda não informa a unidade de um pedido | Até a entrega 6, um seletor não mudaria nada na tela |

A lista de sessões, o encerramento de cada uma, a troca de senha e a troca de e-mail já existem. A 5.3 as reaproveita.

## Estratégia recomendada

Um PR por etapa, a partir da `main` ou com dependência explícita. Se o proprietário autorizar a entrega inteira, implementar e testar as etapas sem pedir aprovações intermediárias; preservar a revisão e o aceite consolidado antes do merge conforme [COLLABORATION.md](COLLABORATION.md). Sem framework: as telas atuais não pedem um, e adotá-lo obrigaria a refazer regras já testadas.

1. **5.1 · Sistema visual.** Guardar o guia em `docs/`, trocar as variáveis do `style.css` e criar as peças comuns. Aplicar às três páginas sem mudar textos, regras nem `id`. Prova: os mesmos testes passam, contraste medido nos dois temas, foco visível e capturas de 320 a 1920 px.
2. **5.2 · Navegação.** Barra lateral no computador e menu no celular, montados a partir de `pode`. Começa com as áreas que existem. Uma área nova é acrescentada em um só lugar.
3. **5.3 · Meu perfil e dispositivos.** A única etapa com migração, a partir da `0021`. Primeiro o servidor, com testes; depois a tela.
4. **5.4 · Experiência de uso.** Revisão das situações de erro em todas as telas, e-mail longo em 320 px, teclado, leitor de tela real e o Chrome dos vendedores. Precisa de uma pessoa para a parte que não se automatiza.

**Riscos:** misturar mudança visual e de regra no mesmo PR, o que esconde um defeito; e perder a limpeza dos dados ao reorganizar as telas. Repetir o roteiro do Chrome ao fim da 5.1, da 5.2 e da 5.3.

## Decisões do proprietário do projeto

1. **Seletor de unidade na 5.2.** Recomendado: esperar a entrega 6 e, até lá, mostrar as unidades da pessoa só como informação.
2. **Preferências na 5.3.** Recomendado: tema guardado na conta, com uma cópia no navegador só para a tela de entrada.
3. **Identificar o computador na 5.3.** Recomendado: um apelido que a própria pessoa escreve, como "Caixa 1", sem guardar endereço de rede nem dados do navegador.
4. **O nome Teseu nos e-mails e no autenticador.** Recomendado: junto com a 5.1, para a pessoa não ver dois nomes.
