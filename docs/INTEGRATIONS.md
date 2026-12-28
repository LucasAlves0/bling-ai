# Integrações: situação, falhas e ritmo

O que a tela **Administração › Integrações** mostra, o que o Teseu faz quando o Bling falha e como ele evita passar do limite de consultas. Etapa 6.4, em revisão. Tudo foi validado **só com dados fictícios e um Bling simulado**. Conectar, desconectar e guardar o acesso estão em [BLING.md](BLING.md).

## A tela

Aparece para quem tem `MANAGE_BLING`: proprietários e administradores. Gerentes e vendedores não veem a aba, e as rotas respondem 403.

| Rota | Faz |
| --- | --- |
| `GET /integracoes` | A situação de cada conector, só com o que está guardado. Não fala com o Bling, não começa um login e não conta como atividade |
| `POST /integracoes/bling/verificacao` | **Verificar agora**: pergunta ao Bling e confere as ferramentas, sem ler nenhum pedido |

| O que aparece | Quer dizer |
| --- | --- |
| Última resposta do Bling | A última vez em que ele **respondeu**. Uma tentativa que falhou não muda essa data |
| A última consulta falhou | Só aparece se a falha for mais nova do que a última resposta |
| Permissões do acesso | O que o Bling concedeu. Sem essa informação, a tela diz que não sabe |
| Conta do Bling | O MCP não informa qual é, e a tela diz isso ([por quê](BLING.md#três-coisas-diferentes)) |
| Parado até o Teseu ser ajustado | O Bling [mudou uma consulta](#quando-o-bling-muda-uma-consulta) |
| Limite de consultas atingido em | A última vez em que ele pediu uma pausa |

**Conectar de novo** e **Desconectar** explicam o efeito antes. Desconectar pede a senha recente. Uma conexão nova suspende os [vínculos](LINKS.md#regras) até alguém confirmá-los.

Os avisos do caixa aparecem como **Ainda não disponível**: são da entrega 8 e terão outra autorização.

A tela não mostra códigos, endereços, nomes de ferramentas nem textos do Bling. As respostas atrasadas de outra pessoa, empresa ou conexão são descartadas.

## Quando uma consulta falha

O SDK do MCP esconde o status HTTP. A aplicação o lê antes dele, em `_Bearer`, e distingue:

| O que houve | Repete? | Resposta da API | A pessoa lê |
| --- | --- | --- | --- |
| 429, limite atingido | Sim | 503, com `Retry-After` quando se sabe quanto falta | Quantos segundos faltam |
| 5xx, queda da rede ou demora | Sim | 502, ou 504 na demora | Que pode tentar de novo |
| 401 | Renova o acesso uma vez. Se o Bling recusar, para | 409 | Que é preciso conectar de novo |
| 403 | Não | 502 | Que o acesso atual não permite |
| Contrato diferente | Não | 502 | Que a consulta está parada |
| Erro da própria ferramenta | Não | 502. Pedido inexistente: 404 | Que o Bling não executou |

- **Só leituras se repetem.** A troca do código e a renovação do acesso, nunca: um pedido sem resposta pode já ter gasto o código.
- **Até 3 tentativas**, com esperas de 0,5 s e 1 s, reduzidas ao acaso em até metade para que falhas simultâneas não voltem juntas.
- **Uma pausa pedida pelo Bling é respeitada.** Até 8 s, a aplicação espera. Acima disso, a pessoa lê quanto falta.
- **O prazo é da consulta inteira:** 60 s com esperas e repetições. Um total de muitas páginas repete no máximo 6 vezes ao todo.
- **Fechar a página ou parar a API cancela** a espera e o que faltava.
- **Um total interrompido continua incompleto**, com `completo: false` e o motivo.

## Quando o Bling muda uma consulta

O SDK já lê a lista de ferramentas em toda consulta. Antes de executar, a aplicação confere, na mesma sessão, se a ferramenta ainda aceita exatamente o que será enviado. Por isso não há requisição a mais.

- **Só a ferramenta que mudou para.** Com a listagem parada, o detalhe continua funcionando.
- **Conta como mudança** a ferramenta sumir, um parâmetro usado sumir ou trocar de tipo, surgir um obrigatório novo, ou ela deixar de se declarar uma leitura.
- **Não conta** uma descrição nova, um parâmetro opcional novo ou uma mudança em ferramenta que não usamos.
- **Na dúvida, para.** Um contrato inválido ou que aponte para outro endereço é recusado, sem buscar nada na rede.

O banco guarda os nomes, a data e um resumo SHA-256, nunca os textos. O que é usado de cada ferramenta está em `USES`, em `app/integrations/catalog.py`; um teste o compara com as consultas de verdade.

A conferência usa duas coisas: o exemplo em `USES`, que mostra na tela o que parou, e **os valores que vão ser enviados de verdade**. Um contrato que só recusa a página 2 para um total na página 2, e o total aparece como parcial.

**Para voltar:** ajuste `USES` e a consulta em `app/sales_orders.py`, com um teste do contrato novo. A próxima consulta confere de novo sozinha.

## O ritmo

O limite do Bling é da conta inteira, não de cada processo. Antes de cada tentativa, a aplicação reserva um horário no PostgreSQL.

- **3 por segundo**, o limite observado na REST durante a [entrega 2](experiments/POS_MONITORING_RESULTS.md). É uma referência prudente: **nunca foi medido pelo MCP**.
- **A fila é da conta**, quando o Bling prova qual é, em qualquer empresa ou conector.
- **Sem prova, a fila é da empresa**, e tudo o que ela consulta conta junto, porque MCP e REST podem ser a mesma conta. É a situação de hoje.
- **A espera tem fim.** Se a vez demorar mais de 10 s, a pessoa é avisada na hora, e nada é reservado.
- **Uma pausa vale para todos** os processos da mesma fila, pelo tempo que o Bling pediu. O teto é de 24 h, só para um valor absurdo não parar a empresa para sempre.
- **Vale também para quem já tinha a vez.** Depois de esperar, a consulta pergunta se surgiu uma pausa e, se sim, pega outra vez. Pergunta também se a pessoa ainda pode consultar e se a conexão é a mesma.
- **Uma pausa pedida a uma conexão que já acabou é ignorada.** A nova ouvirá do Bling, se for o caso.
- **Há uma via para os avisos do caixa**, desligada (`RESERVED_FOR_URGENT = 0`). A entrega 8 decide quanto reservar, com medições. Cada via tem o próprio ritmo, e a soma nunca passa do limite: nenhuma fica parada por causa da outra.

## No banco

A migração `0024` cria duas tabelas, e a `0025` corrige as funções. As duas mudam só por funções, e o worker não alcança nenhuma.

| Tabela | Guarda | Quem lê |
| --- | --- | --- |
| `bling_health` | Por empresa e conector: última resposta, última falha (só o código), duração, tentativas e resumo do contrato | Proprietários e administradores da empresa, por regra do banco |
| `bling_turns` | O próximo horário livre de cada fila. A conta aparece só como SHA-256 | Ninguém. Volta vazia de um backup |

Conectar de novo recomeça as medidas. Nada disso guarda pedidos, valores, períodos ou quem consultou. Conectar e desconectar ficam na trilha; verificar, não, porque nada muda.

## Limites

- **O ritmo conta consultas, não requisições.** Cada consulta pelo MCP usa mais de uma requisição HTTP ([medição](SALES.md#quantas-vezes-o-bling-é-chamado)), e não se sabe quais o Bling conta. Ver DT-19.
- **Um limite avisado só no texto de uma ferramenta não é reconhecido.** Ele aparece como erro da ferramenta, sem repetição (DT-47).
- **Duas empresas ligadas à mesma conta, sem prova, têm filas separadas** e podem somar mais do que o limite.
- **O contrato é conferido pelo que o Bling publica.** Se ele mudar o significado de um campo sem mudar o contrato, ninguém percebe.
- **Todos os status e pausas foram simulados.** Nenhum 429 real foi observado pelo MCP.

## Decisões que dependem do proprietário

1. **Provar a conta.** Alguma resposta do MCP e da REST precisa identificar a mesma conta e loja. Enquanto não houver prova, os dois conectores são tratados como possivelmente diferentes.
2. **Como loja, unidade, vendedor e operador se relacionam** na conta real ([perguntas](LINKS.md#decisões-que-dependem-do-proprietário)).
3. **Permissões e revogação.** Se o Bling real aceita só a leitura e se confirma a revogação ([detalhes](BLING.md#só-leitura)).

## Roteiro de validação da entrega 6

### 1. Simulado, sem o Bling

Com o Docker Desktop aberto, suba o banco descartável dos testes:

```powershell
docker compose --env-file tests/integration/banco.env -p bling-ai-test up -d --wait
```

A jornada completa, com duas empresas fictícias: conectar, consultar, perder o acesso no Bling, conectar de novo, desconectar e enfrentar uma queda, sem uma interferir na outra:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/integration -p "test_bling_journey.py" -v
```

Cada etapa, na ordem 6.1 e 6.2, 6.3 e 6.4:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/integration -p "test_bling_storage.py" -v
```

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/integration -p "test_links.py" -v
```

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/integration -p "test_bling_health.py" -v
```

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_resilience.py" -v
```

```powershell
npm test
```

O esperado é `OK`, ou `fail 0`, em todos. Avisos no log fazem parte dos testes de falha.

### 2. Na página, sem conectar

Use o banco de desenvolvimento, só com pessoas fictícias ([preparo](../README.md#instalar-e-executar)). **Não clique em Conectar:** esse botão fala com o Bling real.

1. Entre como proprietário e abra **Administração › Integrações**. O esperado é "Não conectado" e "Nenhuma ainda nesta conexão".
2. Abra **Vínculos**. Os formulários ficam desligados, com o aviso de que falta conectar.
3. Entre como vendedor. A área Administração não existe.
4. Percorra a tela só com o teclado, nos temas claro e escuro, e em uma janela estreita.

### 3. Com o Bling real

**Só com autorização explícita do proprietário**, depois do backup cifrado e do procedimento para quem perde as provas (DT-27 e DT-41). Nada desta parte foi feito.

1. Conecte uma empresa e veja se o Bling aceita só a leitura (DT-07).
2. Clique em **Verificar agora**. A última resposta muda e nada aparece como parado.
3. Compare um período curto e o total com o Bling.
4. Espere o acesso vencer e consulte de novo. Ele deve ser renovado sozinho.
5. Reinicie a API. A empresa continua conectada.
6. Remova o Teseu dentro do Bling e consulte. A tela pede para conectar de novo.
7. Conecte, desconecte pela tela e confira no Bling se o acesso sumiu.
