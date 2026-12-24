# Segurança da conta

Como o segundo fator protege a conta de uma pessoa. É da entrega 4.2.4, validada só com dados fictícios. A recuperação e a troca de senha entram na 4.2.5.

Entrar e sair estão em [AUTHENTICATION.md](AUTHENTICATION.md); as etapas da sessão, em [SESSIONS.md](SESSIONS.md).

## O segundo fator

Uma senha pode vazar sem a pessoa perceber. O segundo fator pede também algo que só ela tem: o celular. Um aplicativo autenticador guarda uma chave e, a cada 30 segundos, calcula com ela um código de seis números. O servidor faz a mesma conta e compara. Esse método se chama TOTP.

| Quem | Precisa? |
| --- | --- |
| Proprietário, administrador ou gerente em **alguma** empresa ativa | Sempre, em todas as entradas |
| Quem é só vendedor | Se quiser. Depois de ativar, o código é pedido em todas as entradas |

A obrigação é da pessoa, e não da empresa escolhida, porque a conta é uma só e a sessão alcança todas as empresas dela.

```mermaid
stateDiagram-v2
    [*] --> Email: senha certa
    Email --> SegundoFator: e-mail comprovado, já tem o fator
    Email --> Cadastro: e-mail comprovado, precisa e não tem
    Email --> Empresa: não precisa e não tem
    Cadastro --> Empresa: ativou, código de sessão novo
    SegundoFator --> Empresa: código certo, código de sessão novo
    Empresa --> [*]
```

**Quem está em `Cadastro` ou `SegundoFator` não vê nome, empresas nem pedidos.** Só alcança o próprio cadastro, o código e a saída. A etapa é calculada no banco, por `session_step`.

### Cadastrar

1. O servidor sorteia a chave, guarda-a cifrada como **pendente** e a mostra uma vez, no QR e por extenso.
2. A pessoa lê o QR e digita o código que o aplicativo mostra. Isso prova que a chave chegou ao celular.
3. O servidor ativa o fator, encerra as outras sessões da pessoa, avisa por e-mail e mostra dez códigos de emergência.
4. A página só segue depois de a pessoa marcar que os guardou. Se ela fechar antes, um lembrete aparece ao entrar.

Uma chave pendente não protege nada nem substitui a atual, e vence em 30 minutos. Abandonar o cadastro não tranca ninguém: basta recomeçar.

### O que um código aceita

| Regra | Motivo |
| --- | --- |
| Vale no intervalo atual e em um para cada lado | Relógios de celular se atrasam alguns segundos |
| **Serve uma vez.** O banco guarda o último intervalo aceito, e só um posterior passa | Quem viu o código por cima do ombro não o repete. Duas entradas simultâneas com o mesmo código abrem uma só |
| Um código já usado não conta como erro | É a própria pessoa entrando em dois lugares. A página pede para esperar o próximo |
| Três erros e a espera começa, de 15 segundos a 15 minutos | A contagem é da conta, separada da contagem da senha. Acertar a senha não a apaga |
| O relógio é o do banco | Todos os processos da API usam a mesma hora |

### Códigos de emergência

São dez, de 120 bits, para quando o celular não está à mão. Cada um entra uma vez, e o titular é avisado por e-mail. O banco guarda só o SHA-256: com 120 bits aleatórios, ninguém os adivinha, então não é preciso um cálculo lento como o da senha. Gerar novos anula todos os anteriores.

Eles servem só para entrar. O aceite de um convite pede o código do aplicativo.

### Mudar o segundo fator

| Ação | Exige |
| --- | --- |
| Trocar de aparelho, gerar novos códigos, desativar | Senha **e** código conferidos há menos de 10 minutos |
| Desativar | Além disso, nenhum perfil que obrigue, em nenhuma empresa ativa |

- **O aparelho antigo só deixa de valer quando o novo é ativado.** Quem desiste no meio continua com o antigo.
- **Trocar, ativar ou desativar encerra as outras sessões** da pessoa e avisa o titular. O aviso não tem link: ele diz para abrir a página pelo endereço conhecido.
- **Confirmar a identidade pede a senha e o código no mesmo envio.** Se a senha estiver certa e o código não, a sessão volta para a etapa do código.

### Obrigação da conta e sessões já abertas

As duas regras pareciam se contradizer: a pessoa com algum perfil privilegiado sempre usa o segundo fator, mas uma promoção na empresa A não derruba quem trabalha em B. O que vale:

| Situação | Resultado |
| --- | --- |
| Uma vendedora de B é promovida em A | A sessão dela em B continua até o prazo normal |
| Essa sessão tenta ir para A | Recusa: pede senha e segundo fator, posteriores à promoção |
| Ela confirma só para continuar em B | Continua em B, sem ganhar A |
| Ela entra de novo, para qualquer empresa | Precisa do segundo fator |

A prova do fator é comparada com `access_since`, como a da senha.

### Convites e linha de comando

- **Aceitar um convite com uma conta que tem segundo fator pede também o código.** O campo só aparece depois da senha certa: antes, a resposta não diz se a conta tem segundo fator. Cinco erros encerram o convite.
- **Conta nova** aceita o convite sem segundo fator e o cadastra ao entrar.
- **`app.access`** pede o código depois da senha. Quem ainda precisa cadastrar o faz pela página, porque um terminal guarda histórico.

## A chave que cifra os segredos

Diferente da senha, a chave do aplicativo precisa ser lida de volta para calcular o código. Por isso ela é cifrada (Fernet, da biblioteca `cryptography`), e **a chave da cifra fica fora do banco**. Quem copiar só o banco não consegue gerar códigos.

Cada segredo é cifrado junto com o identificador da pessoa. Copiar a linha de uma conta para outra não funciona.

### Preparar

```powershell
# Mostra uma linha como 1:… e não grava nada
.\.venv\Scripts\python.exe -m ops.factors new-key
```

Coloque a linha em `ACCESS_FACTOR_KEYS`, no `.env`, e reinicie a API. Quem executa a API fornece a chave; ninguém a envia por mensagem.

**Guarde uma cópia da chave em outro lugar, separada do backup do banco.** Juntas, elas desfazem a proteção. Separadas, uma sem a outra não serve: o backup sem a chave deixa todos os que têm segundo fator sem entrar.

### Testar a cópia

Coloque a cópia guardada em `ACCESS_FACTOR_KEYS`, em uma configuração à parte, e confira:

```powershell
.\.venv\Scripts\python.exe -m ops.factors check
```

O comando tenta abrir cada segredo e mostra só quantos abriram, por versão. Faça isso ao criar a chave e depois de restaurar um banco.

### Trocar a chave

`new-key` gera a versão seguinte. Deixe as duas, separadas por vírgula: a maior cifra os cadastros novos, e a antiga ainda abre os anteriores. Só retire a antiga quando `check` não listar mais a versão dela.

### Se ela faltar

| Situação | O que acontece |
| --- | --- |
| Vazia ou ausente | A API inicia. Cadastrar e apresentar o segundo fator respondem 503, sem contar erro. O log diz qual versão falta |
| Malformada | A API não inicia, e a mensagem não mostra o valor |
| Outra chave | Igual à ausência: os segredos não abrem |

**A falta da chave nunca libera a entrada só com a senha.**

## Decisões

| Escolha | Motivo | Alternativa e custo |
| --- | --- | --- |
| Aplicativo autenticador | Sem custo por uso nem dependência de operadora | SMS custa por envio e pode ser desviado ao clonar o número. *Passkeys* resistem a páginas falsas; ficam para depois da entrega 5 |
| PyOTP, `cryptography` e `qrcode` | Nenhuma criptografia própria. Licenças MIT, Apache 2.0 ou BSD, e BSD | Escrever o TOTP seria curto, mas um erro ali não aparece nos testes comuns |
| QR desenhado como traçado SVG | A chave não vira imagem, arquivo nem endereço, e a política de segurança da página não muda | Um serviço externo de QR receberia a chave |
| Fernet com número da versão | Cifra e detecta alterações, e permite trocar a chave aos poucos | Cifrar dentro do PostgreSQL colocaria a chave nos logs e na memória do banco |
| Sem "confiar neste aparelho" | Seria mais um código de longa duração para proteger | Digitar o código a cada entrada, no máximo a cada 12 horas |

## Limites

- **O TOTP não protege contra uma página falsa** que peça a senha e o código e os use na hora. *Passkeys* protegem.
- **Quem tem o banco e a chave** consegue gerar códigos. A proteção é a separação das duas.
- **Cem erros seguidos só geram um aviso no log.** A suspensão do autenticador depende da recuperação e entra na 4.2.5.
- **Perder o celular e todos os códigos de emergência** ainda não tem saída. Também é da 4.2.5.

## Conceitos

- **TOTP:** código calculado com uma chave compartilhada e a hora ([RFC 6238](https://www.rfc-editor.org/rfc/rfc6238)). O servidor e o celular não conversam: basta os dois terem a chave e a hora certa. Veja `matching_counter`, em `app/access/factor_codes.py`.
- **Uso único de verdade:** conferir e gravar são o mesmo passo. `use_factor`, na migração `0015`, trava a linha, compara o intervalo e o grava antes de outra entrada ler.
- **Cifrar e calcular um hash são coisas diferentes.** A senha e os códigos de emergência só precisam ser comparados, então basta o hash, que não volta. A chave do aplicativo precisa voltar, então é cifrada.
