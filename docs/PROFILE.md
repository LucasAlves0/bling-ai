# Perfil, preferências e apelido da sessão

O que cada pessoa muda na própria conta desde a entrega 5.3. Senha, segundo fator e recuperação estão em [ACCOUNT_SECURITY.md](ACCOUNT_SECURITY.md); a troca do e-mail, em [TEAM.md](TEAM.md#trocar-o-próprio-e-mail).

Na página, tudo fica em **Configurações**, no menu da conta:

| Categoria | O que tem |
| --- | --- |
| Geral | Tema, idioma (só português do Brasil, por enquanto) e Enviar com Enter |
| Perfil | Nome de exibição, e-mail, empresa, unidades e perfil. Só o nome é editável aqui |
| Segurança | Segundo fator, senha, e-mail, e dispositivos e sessões |

## Onde cada dado fica

| Dado | Lugar | Vale para | Termina |
| --- | --- | --- | --- |
| Nome | `users.name` | A pessoa, em todas as empresas | Quando ela muda de novo |
| Tema e Enviar com Enter | `user_preferences` | A pessoa, em qualquer aparelho e empresa | Quando ela muda de novo |
| Apelido | `sessions.label` | Uma sessão | Com a sessão, em até 12 h |
| Tema de quem ainda não entrou | O navegador, em `teseu-tema` | Aquele navegador | Quando alguém o muda na tela de entrada |

As preferências não moram em `users` porque quem administra a empresa lê aquela tabela. Uma pessoa sem linha em `user_preferences` usa os valores iniciais: tema claro e Enter que envia.

## Rotas

Todas exigem uma sessão completa e valem só para quem é dono dela. Nenhuma aceita dizer de quem é a mudança: a pessoa vem do código da sessão, dentro do banco, e um identificador enviado a mais é ignorado.

| Rota | Corpo | Resposta |
| --- | --- | --- |
| `POST /sessao/nome` | `nome` e `nome_atual`, o que a tela mostrava | O nome gravado; 422 se for inválido; 409 se mudou em outro acesso |
| `POST /sessao/preferencias` | `tema`, `enter_envia` ou os dois. O que faltar não muda | As duas preferências, como ficaram |
| `POST /sessao/apelido` | `apelido`; vazio o retira | O apelido gravado |

`GET /sessao` passou a trazer `preferencias`, e `GET /sessao/abertas`, o `apelido` de cada sessão.

**No banco**, a API continua sem poder gravar em `users` e `sessions`, e não lê `user_preferences`. Quatro funções da migração `0021` fazem isso com o hash do código: `change_own_name`, `own_preferences`, `save_preferences` e `label_session`. Cada uma bloqueia a pessoa, relê a sessão e só então grava, na [ordem de travas](SESSIONS.md#concorrência) das outras.

**Na trilha da conta** entra só `profile.name_changed`, sem o nome antigo nem o novo. Preferências e apelidos não mudam o que alguém pode fazer, e registrá-los só daria volume.

## O apelido identifica a sessão, e não o aparelho

"Caixa 1" ajuda a pessoa a reconhecer um acesso na lista antes de encerrá-lo. Ele vale até aquela sessão terminar: ao entrar de novo, ela escolhe outro.

Um apelido permanente exigiria um identificador guardado no navegador, que acompanharia todos os que usam aquele computador, ou deduzir o aparelho por endereço de rede e características do navegador. Nenhum dos dois se paga para nomear itens de uma lista. O computador do caixa como dispositivo autorizado é da entrega 6.3 e precisa de um cadastro próprio.

- Só a sessão em uso recebe um apelido. A pessoa não tem como saber em que computador outra está.
- Ele nunca prova nada: quem escreve "Proprietário" continua com o próprio perfil. Nenhuma regra o lê.
- Quem administra a empresa não o vê.

## Duas mudanças ao mesmo tempo

- **Nome:** o servidor compara `nome_atual` com o que está gravado. Uma tela esquecida em outro computador recebe um 409 e o nome atual, em vez de desfazer a mudança. O que a pessoa escreveu continua no campo.
- **Preferências:** cada campo muda sozinho. Trocar o tema em um aparelho e o Enter em outro mantém as duas escolhas. No mesmo campo, vale a última.

## Sem resposta do servidor

O tema muda na hora, porque é assim que a pessoa o avalia. Se o servidor recusar, ele volta ao último valor confirmado e a página diz por quê. Se não houver resposta, a página pergunta como ficou, e só diz "salvo" se o servidor disser. Nada é enviado de novo sozinho.

## Um computador, várias pessoas

- O tema da conta fica guardado no navegador, em `teseu-tema-conta`, só para a página não piscar ao recarregar. Sai quando a pessoa sai.
- O próximo encontra o tema do navegador, e nunca o da pessoa anterior.
- As duas chaves guardam uma de três palavras. Nome, e-mail, apelido e preferência do Enter nunca vão para o navegador.

## Decisões

| Decisão | Alternativa | Por quê |
| --- | --- | --- |
| Colunas para as duas preferências | Um campo JSON | O banco recusa um valor desconhecido. Com duas preferências, uma coluna nova por preferência ainda é pouco |
| `nome_atual` como prova de que a tela está em dia | Um número de versão | O nome é o único campo do formulário, e a comparação dispensa outra coluna |
| Nome da pessoa único em todas as empresas | Um nome por vínculo | A conta já é uma só. Um administrador não pode mudar o nome de ninguém |
| Mudar o nome sem pedir a senha de novo | Pedir, como no e-mail | O nome não dá acesso nem recebe links. Fica na trilha |

## Limites

- Quem administra a empresa vê o nome novo na lista de pessoas, mas não é avisado da mudança.
- O nome é livre: duas pessoas podem usar o mesmo. O e-mail, na lista, é o que as distingue.
- Reverter a migração `0021` apaga preferências e apelidos. Os nomes continuam.
