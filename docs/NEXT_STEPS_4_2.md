# Prontidão das próximas etapas da 4.2

Análise feita em 23/12/2026, ao fim da 4.2.2. **Nada daqui está implementado nem autorizado.** Cada etapa começa com a aprovação da modelagem detalhada.

| Marca | Significado |
| --- | --- |
| **Decidido** | Aprovado pelo proprietário do projeto. A fonte é [ACCESS.md](ACCESS.md#decisões-para-a-42) |
| **Recomendado** | Proposta nova, ainda sem aprovação |
| **Em aberto** | Depende de uma resposta do proprietário do projeto |

## 4.2.3 — E-mail comprovado e convites

Resolve a DT-35: hoje, quem convida também tem o link e pode aceitar no lugar da pessoa.

**Decidido:** só tem acesso efetivo quem comprovou o e-mail; e-mail informado e e-mail comprovado são coisas diferentes; no fluxo definitivo, quem convida não recebe o link; o envio passa por uma interface, com simulador local; nenhum serviço é contratado agora.

### Arquitetura recomendada

```mermaid
sequenceDiagram
    actor D as Quem convida
    participant A as API
    participant P as PostgreSQL
    participant W as Worker
    participant E as Serviço de e-mail
    actor C as Pessoa convidada
    D->>A: convidar gerente@…
    A->>P: convite e tarefa de envio, na mesma transação
    A-->>D: "convite enviado", sem o link
    W->>P: pega a tarefa: só o identificador do convite
    W->>W: sorteia o código
    W->>P: grava o hash e recebe o endereço
    W->>E: envia o link
    C->>A: abre o link e aceita
    A->>P: aceita e marca o e-mail como comprovado
```

- **O worker sorteia o código, e não a API.** Assim, o código não passa pela fila nem pelo banco, onde ficaria legível e entraria no backup. Os argumentos da tarefa levam só identificadores, como já é regra.
- **Aceitar pelo link do e-mail já é a comprovação.** Só quem lê aquela caixa tem o código, então a pessoa nova não precisa de uma segunda mensagem.
- **A fila entrega ao menos uma vez**, então um e-mail pode chegar repetido, e o segundo código anularia o primeiro. Recomendado: aceitar os dois últimos códigos emitidos para o mesmo convite, até um deles ser usado.
- **Um envio por SMTP**, com a `smtplib` do Python em outra thread. O mesmo código serve ao simulador e a todos os provedores avaliados: muda só a configuração.

| Peça | Recomendação | Alternativa e custo |
| --- | --- | --- |
| Simulador | [Mailpit](https://github.com/axllent/mailpit), em contêiner, só em `127.0.0.1`. Licença MIT; versão 1.35.1, de 13/12/2026. Mostra a mensagem como a pessoa a veria | Gravar arquivos em uma pasta: sem contêiner novo, mas o caminho real do envio fica sem teste |
| Testes automáticos | Uma implementação em memória da mesma interface | Mailpit também no CI: mais lento |
| Biblioteca | Nenhuma nova | `aiosmtplib` (MIT): evita a thread, com uma dependência a mais |
| Proteção | Produção recusa o simulador, e desenvolvimento recusa endereços que não sejam `.example` | — |

### Dados

| Mudança | Para quê |
| --- | --- |
| `users.email_verified_at` | Vazio para todas as contas atuais. Trocar o e-mail volta a deixá-lo vazio |
| Tabela `email_links`: pessoa ou convite, uso, hash, prazo, uso feito e envio | Comprovar o e-mail das contas atuais e, na 4.2.5, recuperar a senha |
| Situação do envio no convite | Quem convida vê "enviado", "falhou" ou "aguardando", nunca o link |
| Etapa `email` em `session_step` | A senha certa abre uma sessão que só consegue pedir e concluir a comprovação |
| Função para o worker | Recebe o identificador e o hash, e devolve o endereço. O worker continua sem ler as tabelas |

`email_links` fica fora do conteúdo do backup, como as sessões.

**Contas existentes:** entram com a senha, caem na etapa `email` e recebem o link. Nenhuma é marcada como comprovada pela migração: ninguém provou nada.

### Critérios de aceite sugeridos

1. Quem convida não obtém o código em resposta, log, trilha, banco ou fila.
2. Uma conta sem e-mail comprovado não alcança dados nem a escolha de empresa.
3. O link serve uma vez, vence e não funciona para outra pessoa, outro uso ou outro convite.
4. Pedir o link para um e-mail inexistente responde igual, e no mesmo tempo.
5. O serviço fora do ar não perde o convite: a tarefa é repetida, e a situação aparece.
6. Um worker morto no meio do envio não deixa um convite sem saída.
7. Existe limite de envios por endereço e por empresa, para a aplicação não servir de máquina de *spam*.
8. Backup, restauração e migração com contas dos dois tipos.

### Custos de um provedor, para depois

Consultados em 23/12/2026; confirme antes de contratar. Uma loja enviaria dezenas de mensagens por mês.

| Serviço | Preço | Observação |
| --- | --- | --- |
| [Azure Communication Services](https://learn.microsoft.com/azure/communication-services/concepts/email-pricing) | US$ 0,00025 por mensagem, mais US$ 0,00012 por MB | Mesma nuvem da hospedagem pretendida. A página diz que os valores são ilustrativos |
| [Amazon SES](https://aws.amazon.com/ses/pricing/) | De US$ 0,10 a 0,16 por mil, conforme o plano | Outra conta de nuvem |
| [Resend](https://resend.com/docs/knowledge-base/account-quotas-and-limits) | Gratuito até 3.000 por mês e 100 por dia | Mais simples de começar |
| [Zoho CPaaS](https://www.zoho.com/cpaas/transactional-email.html), antigo ZeptoMail | Créditos de 10 mil mensagens, válidos por 6 meses; o primeiro é gratuito. Preço atual não confirmado | Aceita SMTP e exige DKIM e CNAME. É outro produto: o Zoho Mail comum tem [limite variável por hora](https://www.zoho.com/mail/help/adminconsole/rates-and-limits.html) e não aceita envio em massa |

### Decisões de 23/12/2026

1. **Domínio:** a empresa já tem um serviço de e-mail. Antes do primeiro envio real, falta confirmar que o endereço usa um domínio próprio e quem pode alterar o DNS dele, onde ficam SPF e DKIM.
2. **O link do primeiro proprietário** vai só por e-mail em produção. No desenvolvimento, aparece no simulador.
3. **O Mailpit** entra no `compose.yaml` de desenvolvimento.
4. **Trocar o e-mail de uma conta** fica para a 4.4.

A escolha do provedor real continua em aberto e não impede a etapa.

## 4.2.4 — Segundo fator

**Decidido:** aplicativo autenticador (TOTP), obrigatório para proprietário, administrador e gerente, opcional para vendedores; segredo cifrado com a chave fora do banco; códigos de emergência, só com o hash; quem tem segundo fator também o informa ao aceitar convites; PyOTP, `qrcode` e `cryptography` aprovadas em conceito.

**Impacto no que existe:**

| Parte | O que muda |
| --- | --- |
| `session_step` | Duas etapas: `second_factor`, para informar o código, e `enrollment`, para quem precisa cadastrar |
| `sessions` | A hora em que o segundo fator foi conferido, comparada com `access_since`, como a da senha |
| Tentativas | Mais um uso em `password_attempts`, com reserva e recusa. O nome da tabela ficará estreito |
| Promoção | Um vendedor promovido a gerente passa pela etapa `enrollment` no login que a mudança já exige |
| Confirmar a senha | Decidir se pede também o código. Recomendado: sim, para quem o tem |
| Comandos de `app.access` | Também precisam pedir o código, ou virariam um desvio |
| Aceite do convite | `finish_acceptance` ganha a conferência, na mesma transação |
| Backup | O segredo volta cifrado. Sem a chave, ninguém com segundo fator entra: a chave precisa de uma cópia própria, separada do backup |

**Recomendado:** recusar um código já usado, guardando o último intervalo aceito; tolerar um intervalo de 30 segundos para cada lado; dez códigos de emergência; não oferecer "confiar neste aparelho" agora; segundo fator **antes** da escolha da empresa, porque a conta é uma só.

**Em aberto:**

1. **Onde fica a chave.** Recomendado: `.env` no desenvolvimento e o cofre da Azure na hospedagem. Quem guarda a cópia de segurança dela?
2. **Um vendedor em uma empresa e gerente em outra** precisa do segundo fator sempre? Recomendado: sim, ao entrar, porque a sessão alcança as duas.
3. **Chaves de acesso (*passkeys*)** resistem a páginas falsas, e o TOTP não. Recomendado: avaliar depois da entrega 5, sem substituir a decisão atual.

Versões vistas em 23/12/2026: PyOTP 2.12.5 (MIT), `qrcode` 8.3.1 (BSD) e `cryptography` 51.0.1 (Apache 2.0 ou BSD), todas publicadas neste mês e compatíveis com o Python 3.12.

## 4.2.5 — Recuperação e troca de senha

**Depende de** e-mail comprovado (4.2.3) e segundo fator (4.2.4). Antes delas, um link de recuperação daria a conta a quem controla uma caixa que ninguém comprovou.

**Decidido:** link individual, temporário e de uso único, só para o e-mail comprovado; não entra sozinho depois; encerra as sessões; preserva o segundo fator; avisa o titular; administradores nunca obtêm o link nem redefinem a senha de um proprietário ou de outro administrador.

**O que a 4.2.2 deixou pronto e precisa ser preservado:**

- Trocar a senha já encerra as sessões, por gatilho, na mesma transação.
- `open_session` recusa um hash que mudou durante a conferência.
- `consecutive_refusals` só zera com a senha certa. A troca comprovada também deve zerar, junto com as esperas.
- As respostas não revelam se uma conta existe. "Se houver uma conta, enviamos um link" deve levar o mesmo tempo nos dois casos, o que o envio pelo worker já ajuda.

**Recomendado:** link de 1 hora. O NIST admite [no máximo 24 horas](https://pages.nist.gov/800-63-4/sp800-63b/events/) por e-mail e, para contas com segundo fator, pede duas provas: o link mais o código do aplicativo, ou o link mais um código de emergência.

**Em aberto:**

1. **O que acontece em 100 recusas seguidas.** Hoje só há um aviso. Recomendado: a partir daqui, exigir a recuperação, porque ela passa a existir.
2. **Um proprietário único que perdeu o e-mail e o segundo fator.** Recomendado: um comando em `ops`, no computador do banco, com registro na trilha. É um poder grande e precisa de uma decisão explícita.
3. **Limite por endereço de rede (DT-40)**, agora ou só com o proxy da hospedagem.

## 4.2.6 — Encerramento

| Pendência | Critério para encerrar |
| --- | --- |
| Quarentena depois de restaurar (DT-38) | Os sete critérios de [BACKUP.md](BACKUP.md#depois-de-restaurar), inclusive o teste do desligamento |
| Senhas comprometidas (DT-36) | Lista local escolhida por licença, origem, tamanho e memória. Nenhuma senha sai do servidor |
| Validação integrada | Duas pessoas de unidades diferentes, do convite à recuperação, no navegador, com quedas no meio |
| Dívidas | DT-35, DT-36, DT-37 e DT-38 retiradas; DT-40 decidida |
| Documentação | Um roteiro só, do banco vazio à equipe trabalhando |

**Em aberto:** a origem da lista de senhas, e quem pode liberar um banco em quarentena.

**Antes de dados reais ainda faltarão**, além da 4.2: perfis nas rotas (4.3), backup cifrado fora do computador (DT-27) e hospedagem com HTTPS (16).
