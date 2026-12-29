# Hospedagem: o que decidir antes

Nota técnica de 28/12/2026, para a entrega 16. **Nada foi contratado, criado ou decidido aqui.** A Azure é a candidata citada no projeto, não uma escolha feita por esta nota. Preços e limites de cada serviço mudam: confira na página do fornecedor na hora de decidir.

Em 29/12/2026, há a intenção de fazer uma homologação restrita na **Vultr**, só com dados fictícios. Nada foi contratado nem autorizado, e nada foi testado lá: as decisões e os critérios estão na [#230](https://github.com/LucasAlves0/bling-ai/issues/230). Esta nota não avaliou os serviços da Vultr.

## O desenho mínimo

```mermaid
flowchart LR
    pessoa[Navegador] -->|HTTPS| proxy[Proxy com TLS e limites]
    proxy --> api[API]
    api --> banco[(PostgreSQL gerenciado)]
    worker[Worker, uma instância] --> banco
    worker --> email[Provedor de e-mail]
    banco -.cópia cifrada.-> copia[Outro lugar, outra conta]
```

São a mesma imagem da [homologação local](HOMOLOGATION.md) e os mesmos papéis do banco. Não há fila, cache ou serviço novo.

| Assunto | O que a aplicação já exige | O que a hospedagem precisa dar |
| --- | --- | --- |
| Banco | Em produção, só conecta com `verify-full`. Quatro papéis separados | PostgreSQL 18 com TLS e certificado conferível. **Testar os papéis primeiro:** sem superusuário, o de backup pode não receber `BYPASSRLS` (DT-24), e a conferência de `ops.server`, feita pelo contêiner, não se aplica |
| Endereço | Um endereço só, em `ACCESS_PUBLIC_URL`, com HTTPS. Cookies `__Host-` | Um domínio usado só pelo Teseu (DT-39) |
| Proxy | Ignora `X-Forwarded-For`. Corpo de até 16 KB em 15 s, fora os anexos | Prazo dos cabeçalhos, conexões por origem e tamanho do corpo (DT-56). Não guardar nem juntar em blocos as respostas em fluxo (SSE). Só depois disso, definir de quem aceitar o endereço de origem e ligar `ACCESS_ORIGIN_LIMIT` (DT-40) |
| Segredos | Cada processo lê só os seus | Um cofre, e não arquivos na máquina. As [chaves](#quem-guarda-o-quê) fora do lugar do banco |
| Worker | Supervisor próprio, e `app.jobs.alive` | Reinício e um aviso quando ele para (DT-28) |
| Arquivos | A análise roda em um processo isolado | De preferência, um contêiner próprio, sem rede nem segredos (DT-52) |
| Observação | Logs em texto, sem segredos | Guarda e prazo dos logs, aviso de queda e de fila atrasada (DT-17) |
| Orçamento | Limites de gasto com IA por empresa | Um teto e um aviso na conta do fornecedor, antes de ligar qualquer coisa |

As ferramentas `ops.backup`, `ops.quarantine` e `ops.erasures` recusam um servidor que não seja local. É de propósito: rodá-las contra um banco hospedado pede outra prova de identidade do servidor, e essa mudança precisa de revisão própria.

## Decisões do proprietário

Nenhuma tem um valor presumido no código.

| # | Decisão | O que ela muda | Sugestão técnica, sem valer como escolha |
| --- | --- | --- | --- |
| 1 | Quanto se pode perder (RPO) | A frequência do backup e da cópia do diário | Começar por um dia e comparar com quanto custa redigitar um dia |
| 2 | Quanto se pode ficar parado (RTO) | Se basta restaurar ou se é preciso outro servidor pronto | Medir com um volume parecido com o real antes de prometer |
| 3 | Onde fica a cópia externa | Quem precisa falhar ao mesmo tempo para se perder tudo | Outra conta e outro fornecedor, ou um disco guardado fora da loja |
| 4 | Por quanto tempo guardar backups | Por quanto tempo o que alguém apagou ainda existe dentro deles | O menor prazo que atenda à empresa. O diário precisa durar mais do que o backup mais antigo |
| 5 | Quem guarda as chaves | Quem consegue ler a cópia, e quem consegue impedir a recuperação | Duas pessoas, em lugares diferentes, nenhuma junto da cópia |
| 6 | Quem são os dois proprietários da empresa no Teseu | Se perder um celular tranca a empresa | Dois de verdade, cada um com os códigos de emergência guardados |
| 7 | O que fazer quando ninguém tem provas | Se existe um caminho de volta | A [proposta 0008](decisions/0008-recuperacao-humana.md) |
| 8 | Fornecedor, região e teto de gasto | Tudo o que vem depois | Decidir depois de testar o papel de backup em um servidor de teste |

### Quem guarda o quê

| Item | Perdê-lo significa | Nunca junto de |
| --- | --- | --- |
| Cópia cifrada do backup | Perder os dados, se o servidor também se perder | `BACKUP_COPY_KEYS` |
| Cópia do diário de exclusões | O que foi apagado volta, ou tudo o que é privado é apagado | O backup e `ERASURE_KEYS` |
| `BACKUP_COPY_KEYS` | A cópia não abre, nunca mais | A cópia |
| `ERASURE_KEYS` | O diário não abre | O diário |
| `ACCESS_FACTOR_KEYS` | Ninguém com segundo fator entra | O backup |
| `BLING_TOKEN_KEYS` | Cada empresa conecta de novo | O backup |

Para trocar uma chave, acrescente a nova com a versão seguinte e mantenha a antiga até a última cópia feita com ela vencer.

## Antes de ativar com dados reais

- [ ] As oito decisões acima, por escrito.
- [ ] DT-24: papéis, isolamento e restauração repetidos no serviço escolhido.
- [ ] DT-27: backup e diário agendados, cifrados e copiados para fora, com uma restauração testada em **outro** computador.
- [ ] DT-40 e DT-56: limites do proxy definidos e testados com ele na frente.
- [ ] DT-41: a proposta 0008 aceita ou trocada por outra, e dois proprietários com códigos guardados.
- [ ] DT-39: domínio próprio. Remetente do e-mail comprovado no domínio.
- [ ] DT-28 e DT-17: aviso de worker parado, de fila atrasada e de erro, chegando a uma pessoa.
- [ ] Teto de gasto na hospedagem e em cada provedor de IA.
- [ ] As travas começam desligadas: assistente, avisos do caixa, sugestões e anexos são ligados um de cada vez, depois da [validação na loja](REAL_VALIDATION.md).
- [ ] Uma pessoa sabe parar tudo sem ajuda: desligar o assistente e os avisos pela página, e parar a API sem tocar no caixa do Bling.
