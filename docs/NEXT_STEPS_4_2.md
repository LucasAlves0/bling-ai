# Prontidão das próximas etapas da 4.2

Análise feita em 23/12/2026, ao fim da 4.2.2. As etapas restantes da entrega 4 foram autorizadas em 23/12/2026, com um PR para cada uma; todas foram aceitas em 24/12/2026. Este documento fica como registro das análises e do que ainda falta decidir.

| Marca | Significado |
| --- | --- |
| **Decidido** | Aprovado pelo proprietário do projeto. A fonte é [ACCESS.md](ACCESS.md#decisões-para-a-42) |
| **Recomendado** | Proposta nova, ainda sem aprovação |
| **Em aberto** | Depende de uma resposta do proprietário do projeto |

## 4.2.3 — E-mail comprovado e convites

**Implementada e aceita.** Resolve a DT-35. O que foi feito está em [AUTHENTICATION.md](AUTHENTICATION.md#confirmar-o-e-mail), e o envio, em [WORKER.md](WORKER.md#e-mails). Mudou em relação à análise: a tabela se chama `outgoing_emails` e também guarda os links dos convites, e o Mailpit entrou no CI, porque o caminho real do SMTP só se prova assim.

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
4. **Trocar o e-mail de uma conta** ficou para a 4.4, e está [implementado](TEAM.md#trocar-o-próprio-e-mail).

A escolha do provedor real continua em aberto e não impede a etapa.

## 4.2.4 — Segundo fator

Implementada em 23/12/2026 e aceita. Funcionamento, decisões e limites em [ACCOUNT_SECURITY.md](ACCOUNT_SECURITY.md). **Falta decidir:** quem guarda a cópia da chave da cifra quando houver hospedagem.

## 4.2.5 — Recuperação e troca de senha

Implementada em 24/12/2026 e aceita. Funcionamento, decisões e limites em [ACCOUNT_SECURITY.md](ACCOUNT_SECURITY.md#recuperar-o-acesso).

**Falta decidir:**

1. **O que fazer quando não sobra nenhuma prova.** Hoje a aplicação recusa, mesmo para um proprietário único. Um comando em `ops` resolveria, mas seria um poder grande.
2. **Se senha e link do e-mail bastam para quem perdeu o celular e os códigos.** Hoje não bastam.

## 4.2.6 — Encerramento

**Implementada e aceita.** A quarentena está em [BACKUP.md](BACKUP.md#depois-de-restaurar), e a lista de senhas, em [ACCESS.md](ACCESS.md#senhas-muito-usadas). O teste `tests/integration/test_journey.py` percorre a conta inteira pelas rotas. A validação no navegador é feita uma vez só, no fim da entrega 4.

| Dívida | Situação |
| --- | --- |
| DT-35, comprovar o e-mail | Resolvida na 4.2.3 |
| DT-36, senhas comuns | Reduzida: de 150 para 22 mil entradas, com origem e licença conhecidas. Continua aberta, com prioridade menor |
| DT-37, recuperação | Resolvida na 4.2.5 |
| DT-38, quarentena | Resolvida |
| DT-39, cookie em outra porta | Continua: só um domínio próprio resolve (16) |
| DT-40, limite por origem | Continua: o código existe, e falta o proxy confiável (16) |

**Antes de dados reais ainda faltarão**: backup cifrado fora do computador (DT-27), o procedimento para quem perde todas as provas (DT-41) e hospedagem com HTTPS (16).
