# Interface

Como as páginas são organizadas e o que uma mudança precisa preservar. A aparência está em [design/README.md](design/README.md).

HTML, CSS e JavaScript sem framework e sem etapa de compilação. As telas não pedem um framework, e adotá-lo obrigaria a refazer regras já testadas.

| Página | Endereços | Conteúdo |
| --- | --- | --- |
| `index.html` | `/`, `/confirmar-email`, `/novo-email` | A entrada e a aplicação: um painel visível por vez |
| `invitation.html` | `/convite` | Aceite, com e sem conta |
| `password.html` | `/redefinir-senha` | Pedido do link e senha nova |
| `not-found.html` | Qualquer endereço que não existe | Explica e leva ao início. As rotas da API continuam respondendo em JSON |

## Regras de um lado, desenho do outro

| Parte | Regras, sem acesso à página | Desenho |
| --- | --- | --- |
| Entrada, empresa e saída | `auth.js` | `auth-view.js` |
| Segundo fator | `factor.js` | `factor-view.js` |
| Nome e preferências | `profile.js` | `settings-view.js`, que também abre a janela de configurações |
| Próprias sessões e e-mail | `own.js` | `own-view.js` |
| Pedidos, total e chat | `sales.js` | `sales-view.js` |
| Vendas do caixa | `operations.js` | `operations-view.js` |
| Equipe | `team.js` | `team-view.js` |
| Convite e recuperação | `link.js`, em comum | `invitation.js`, `password.js` |
| Base | `http.js`, `app.js` | `ui.js`, `menu.js`, `sidebar.js`, `theme.js`, `theme-control.js` |

Cada módulo da coluna do meio guarda um `state` e avisa quando ele muda. O da direita desenha esse estado e não decide nada. Foi essa separação que permitiu trocar toda a aparência sem mexer nas regras da entrega 4.

## Navegação

A lateral só existe para quem terminou de entrar. Antes disso, o menu da conta fica no topo, para a pessoa sempre poder sair.

| Destino | Quem vê | O que faz |
| --- | --- | --- |
| Chat | Quem tem `pedidos` | Uma pergunta por vez, com a resposta e os dados |
| Vendas | Quem tem `pedidos`; o total exige `faturamento` | [Consulta direta](SALES.md) por data e situação, total e comparação de períodos, sem passar pelo modelo |
| Administração | Quem tem `pessoas` | [Pessoas, convites, unidades e registro](TEAM.md). [Integrações](INTEGRATIONS.md#a-tela), só com `bling`, e [Regras](RULES.md), só com `faturamento` |
| Conectar ao Bling, abrir e cancelar | Quem tem `bling` | No topo de todas as áreas |

- **Uma área nova** entra em `AREAS`, no `auth-view.js`, com a permissão que exige, e ganha um botão e um painel no HTML. Só depois de existir no servidor: nada de botões para o que ainda não funciona.
- **Acima de 1000 px**, a lateral é fixa e pode ser recolhida. **Até 1000 px**, ela abre por cima: a página atrás fica inerte, e Escape, o botão, um clique fora ou a escolha de um destino a fecham. O foco volta ao botão que a abriu, ou vai ao título do destino.
- **Empresa e unidades** aparecem no topo, como informação. A troca de empresa continua no menu da conta. O seletor de unidade só aparece se `recorte.unidades`, de `GET /sessao`, tiver itens; hoje vem vazio, porque o Bling não filtra por loja ([por quê](LINKS.md#pedidos-por-unidade)), e um aviso em Vendas diz isso. Trocar de unidade limpa os resultados e descarta as respostas que ainda iam chegar.

**O chat não guarda conversa.** Cada pergunta é independente e toma o lugar da anterior. A pergunta só sai do campo quando a resposta chega; em uma falha, ela continua ali, e quem tenta de novo é a pessoa. Enter envia, a menos que a pessoa tenha [preferido o contrário](PROFILE.md). Shift + Enter pula linha, e o Enter que aceita um caractere em composição não envia.

**Chat e Vendas têm resultados separados** (`results` e `listing`, em `sales.js`), mas uma consulta por vez, porque o limite de requisições do Bling é da conta inteira.

## Configurações

Uma janela sobre a página, com as categorias à esquerda. Até 700 px, ela ocupa a tela toda e as categorias viram um seletor. O que cada parte guarda está em [PROFILE.md](PROFILE.md).

- `state.securing` diz a parte aberta, e `PARTS`, em `settings-view.js`, liga cada uma ao painel e à categoria.
- **Três telas ficam na página, e não na janela:** o cadastro do segundo fator, os códigos de emergência e o link do e-mail novo. Uma tecla Escape não pode descartá-las.
- Com a janela aberta, os avisos aparecem dentro dela: o resto da página está inerte, e o leitor de tela não o alcança.
- Uma mudança a caminho segura a janela aberta, para a resposta ter onde aparecer.

## Estados e falhas

| Situação | O que a pessoa lê e pode fazer |
| --- | --- |
| Carregando | O que está sendo feito, no lugar do resultado |
| Nenhum pedido | Que nada foi encontrado e que vale conferir as datas |
| Aparelho sem rede | "Sem internet", com a pergunta ainda no campo |
| Aplicação sem resposta | Que não foi possível falar com ela |
| Bling ou modelo fora do ar | Que a resposta não saiu, sem códigos. No chat, que a consulta em Vendas não depende do modelo |
| Conexão com o Bling perdida | Reconectar, no topo |
| Total que não terminou | "Total incompleto", o motivo, os números parciais marcados como tais e "Calcular de novo" |
| Banco fora do ar | Que a sessão não foi encerrada. A página confere sozinha a cada minuto |
| Sessão vencida ou encerrada | O motivo, na tela de entrada, já sem os dados |
| Sem permissão | O que falta para o perfil. Os dados não chegam a ser pedidos |
| Mudança sem resposta | Que o resultado é desconhecido, e o que conferir antes de repetir |
| Outra pessoa mudou antes | Que os dados estavam antigos, e os atuais |

- **"Tentar de novo" só aparece quando repetir pode dar certo:** sem resposta, limite de uso ou erro 5xx. Uma data inválida não melhora com insistência. `again`, em `sales.js`, repete a mesma consulta, e só com um clique.
- **Quando a rede volta, a página confere a sessão e mais nada.** Nenhuma pergunta é reenviada: ela custa dinheiro, e a pessoa pode já ter mudado de ideia.
- **Uma falha tem dois textos.** O log recebe a etapa e o código, para quem investiga. A pessoa recebe uma frase que ela pode usar. No servidor, são `message` e `shown`, em `app/bling_failures.py` e `app/chat_model.py`.

## Acessibilidade

A referência é a WCAG 2.2, nível AA. O que o código garante:

- **O foco nunca some.** O botão que inicia uma consulta é desativado ou refeito. Depois dela, o foco vai ao título do que chegou ou ao "Tentar de novo". Na equipe, vai ao título da página quando a lista é refeita.
- **Um anúncio curto por resultado.** `done` e `listing-done` dizem quantos pedidos vieram ou o total. A tabela inteira não é lida sozinha.
- **Só a tabela rola para o lado.** A área dela recebe o foco e tem nome, para quem usa o teclado também alcançá-la. Ela é `position: relative`: sem isso, um texto só para leitor de tela escapa e estica a página inteira.
- **E-mails aparecem como texto, que quebra a linha.** No convite e na senha nova, o campo de e-mail existe só para o gerenciador de senhas e fica fora da vista, do teclado e do leitor de tela.
- **Com pouca altura**, como em zoom de 400% ou com o teclado do celular aberto, o campo da pergunta deixa de ser fixo.

Não foi testado com um leitor de tela real nem no computador de um vendedor: veja [DT-42 e DT-43](TECHNICAL_DEBT.md).

## O que uma mudança precisa preservar

**Contratos do servidor**

| Contrato | Por que importa |
| --- | --- |
| `GET /sessao`: `etapa`, `pode`, `impedimento`, `unidades`, `empresas`, `fator`, `preferencias` | A página desenha o que ele diz, sem deduzir pelo perfil |
| `motivo` e `espera` nas recusas | Decidem entre pedir a senha, esperar ou voltar à entrada |
| `versao` nas mudanças de equipe | Vem da tela e volta como veio; um 409 mostra os dados novos |
| Rotas em `app/route_rules.py` | Uma página ou rota nova sem classificação impede a API de iniciar |
| `activity=False` no que a página chama sozinha | Sem isso, uma aba esquecida nunca expira |

**Comportamentos**

- Os dados saem da página, e não só da vista, ao sair e ao mudar de pessoa, empresa ou permissão, antes de qualquer pedido.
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

Nada sobre a pessoa. `theme.js` grava uma de três palavras, o tema, em duas chaves: a deste navegador e, enquanto alguém está conectado, a da conta. Um teste impede os outros arquivos de gravar.
