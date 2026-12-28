# Formato do relatório

JSON em UTF-8. As chaves são em inglês; os textos, em português. `python -m tools.teseu report` valida e escreve o Markdown.

```json
{
  "identification": {
    "repository": "dono/repositorio", "base_sha": "40 caracteres", "head_sha": "40 caracteres",
    "prs": [], "issues": [], "mode": "quick | standard | deep | release-gate"
  },
  "coverage": {
    "specialists": [{
      "name": "security | ai | quality", "required": true,
      "state": "completed | failed | timeout | unavailable | no_evidence | not_run",
      "read": ["app/x.py"], "detail": "obrigatório se não for completed"
    }],
    "read": ["o que a própria sessão leu"], "not_read": ["o que ninguém leu"],
    "excluded": [{"file": "package-lock.json", "reason": "por que não precisava ser lido"}]
  },
  "findings": [{
    "id": "SEC-01",
    "title": "O defeito em uma frase",
    "severity": "critical | high | medium | low",
    "confidence": "high | medium | low",
    "status": "reproduced | confirmed | hypothesis",
    "category": "isolamento, revogação, concorrência, orçamento…",
    "locations": [{"file": "app/x.py", "line": 10, "quote": "trecho literal da linha"}],
    "root_cause": "Por que acontece",
    "evidence": "O que foi lido ou executado",
    "impact": "Quem é afetado, e como",
    "reproduction": "Passos ou intercalação, com dados fictícios",
    "fix": "A menor correção que ataca a causa",
    "regression_test": "O teste que falharia hoje",
    "regression": false,
    "reported_by": ["security"],
    "origin": {"source": "security", "id": "SEC-01"},
    "consolidated": [{"finding": {"…": "o achado junto, inteiro"}, "reason": "a causa comum", "confirmed_by": "revisão"}]
  }],
  "validation": {
    "ci": "aprovado em <sha> | não consultado | …",
    "tests_run": [], "tests_not_run": [], "deterministic": [], "limitations": [], "residual_risks": []
  },
  "verdict": {"state": "favorable | favorable_with_reservations | blocked | insufficient_evidence", "reason": "…"}
}
```

`origin` e `consolidated` vêm de `merge` e são opcionais. Um achado consolidado continua valendo para o parecer.

## Cobertura

- `specialists` traz todos os de `required`, também no modo `quick`, em que o estado é `not_run`. O validador refaz a lista a partir do diff.
- Todo arquivo do diff aparece em `read`, `not_read` ou `excluded`. Uma pasta inteira pode ser dita com barra no fim: `docs/`. Se uma pasta e um arquivo dela discordarem, vale o arquivo.
- O mesmo nome em `read` e em `not_read` é recusado, também quando quem leu foi um especialista. Um nome que não existe no commit também.
- `excluded` é opcional, e só aceita arquivos do diff, um a um, com o motivo. Deixa uma ressalva, e não dispensa o que tem risco médio ou alto.
- **Escreva só o que foi lido de verdade.** O validador não tem como saber se alguém leu.
- `no_evidence` é quem respondeu sem dizer o que leu. Uma lista de achados vazia **com** `read` é `completed`.

**O que cada modo precisa ter lido para o parecer ser favorável, com ou sem ressalvas:**

| Modo | Leitura exigida | O que pode ficar sem ler, com ressalva |
| --- | --- | --- |
| `quick` | O diff inteiro | Só o que está em `excluded` |
| `standard` | Tudo o que tem risco médio ou alto | O resto |
| `deep` | Tudo o que não é documento | Documentos, e o que está em `excluded` |
| `release-gate` | Algum arquivo da mudança | O resto |

Em todos, alguém leu pelo menos um arquivo da mudança, e cada especialista obrigatório também. Senão, o parecer é `insufficient_evidence`. Um diff vazio também.

## Severidade

| Nível | Quando |
| --- | --- |
| `critical` | Dados de uma empresa ou pessoa chegam a outra, credencial exposta, escrita indevida, gasto sem limite |
| `high` | Autorização, cálculo ou garantia prometida falha em uso plausível; perda de dados |
| `medium` | Falha em situação menos comum, com contenção; informação enganosa sem dano direto |
| `low` | Efeito pequeno e localizado |

## Parecer

- `blocked`: há um achado crítico ou alto confirmado ou reproduzido.
- `insufficient_evidence`: um especialista obrigatório não concluiu, faltou uma leitura que o modo exige, ou o escopo ou o código não pôde ser lido.
- `favorable_with_reservations`: há um achado médio, uma hipótese grave, um risco residual, um teste que não rodou, um arquivo não lido ou excluído, um opcional que falhou ou um modo menor que o recomendado. É o melhor parecer de `release-gate`.
- `favorable`: nada disso. Continua dependendo de uma pessoa.

Pode ser mais cauteloso que os achados. Nunca mais favorável.
