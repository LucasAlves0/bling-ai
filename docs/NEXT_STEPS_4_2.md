# Prontidão das próximas etapas da 4.2

Análise feita em 23/12/2026, ao fim da 4.2.2. As etapas restantes da entrega 4 foram autorizadas em 23/12/2026, com um PR para cada uma; o aceite continua sendo um passo à parte.

| Marca | Significado |
| --- | --- |
| **Decidido** | Aprovado pelo proprietário do projeto. A fonte é [ACCESS.md](ACCESS.md#decisões-para-a-42) |
| **Recomendado** | Proposta nova, ainda sem aprovação |
| **Em aberto** | Depende de uma resposta do proprietário do projeto |

## 4.2.3 — E-mail comprovado e convites

**Implementada, em revisão.** Resolve a DT-35. O que foi feito está em [AUTHENTICATION.md](AUTHENTICATION.md#confirmar-o-e-mail), e o envio, em [WORKER.md](WORKER.md#e-mails). Mudou em relação à análise: a tabela se chama `outgoing_emails` e também guarda os links dos convites, e o Mailpit entrou no CI, porque o caminho real do SMTP só se prova assim.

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
