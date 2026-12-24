# Interface

Como as páginas são organizadas e o que uma mudança precisa preservar. A aparência está em [design/README.md](design/README.md).

HTML, CSS e JavaScript sem framework e sem etapa de compilação. As telas não pedem um framework, e adotá-lo obrigaria a refazer regras já testadas.

| Página | Endereços | Conteúdo |
| --- | --- | --- |
| `index.html` | `/`, `/confirmar-email`, `/novo-email` | A entrada e a aplicação: um painel visível por vez |
| `invitation.html` | `/convite` | Aceite, com e sem conta |
| `password.html` | `/redefinir-senha` | Pedido do link e senha nova |

## Regras de um lado, desenho do outro

| Parte | Regras, sem acesso à página | Desenho |
| --- | --- | --- |
| Entrada, empresa e saída | `auth.js` | `auth-view.js` |
| Segundo fator | `factor.js` | `factor-view.js` |
| Próprias sessões e e-mail | `own.js` | `own-view.js` |
| Pedidos, total e chat | `sales.js` | `sales-view.js` |
| Equipe | `team.js` | `team-view.js` |
| Convite e recuperação | `link.js`, em comum | `invitation.js`, `password.js` |
| Base | `http.js`, `app.js` | `ui.js`, `menu.js`, `theme.js`, `theme-control.js` |

Cada módulo da coluna do meio guarda um `state` e avisa quando ele muda. O da direita desenha esse estado e não decide nada. Foi essa separação que permitiu trocar toda a aparência sem mexer nas regras da entrega 4.

## O que uma mudança precisa preservar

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
- Esconder um botão não protege nada: cada rota confere de novo.
- Os testes e o roteiro do navegador acham os elementos pelo `id`. Mudar um deles é mudar o teste no mesmo commit.

**Política de conteúdo**

Só arquivos desta aplicação: `script-src`, `style-src`, `img-src`, `connect-src` e `font-src` aceitam apenas `'self'`. Não há exceção para código ou estilo escritos no HTML. Uma peça que precise de uma exceção é refeita.

**O que fica no navegador**

Nada sobre a pessoa. `theme.js` grava uma de três palavras, o tema, e um teste impede os outros arquivos de gravar.
