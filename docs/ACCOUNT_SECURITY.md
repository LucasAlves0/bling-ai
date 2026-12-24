# Segurança da conta

Como o segundo fator protege a conta de uma pessoa (4.2.4) e como ela recupera o acesso (4.2.5). Tudo validado só com dados fictícios.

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

## Recuperar o acesso

A regra de fundo: **quem usa o segundo fator precisa sempre de duas provas independentes**, também para se recuperar. Se bastasse uma, a recuperação seria o caminho mais fácil para um invasor.

| O que a pessoa perdeu | Como volta | O que precisa ter |
| --- | --- | --- |
| A senha | "Esqueci minha senha", na entrada | O e-mail da conta. Com segundo fator, também um código do aplicativo ou de emergência |
| O celular | Entra com a senha e um código de emergência, e marca "Perdi o celular" | A senha e um código de emergência |
| A senha e o celular | Redefine a senha com o link e um código de emergência; entra com outro | O e-mail e dois códigos de emergência |
| O celular **e** todos os códigos | Não há caminho pela aplicação. [Ver abaixo](#quando-não-sobra-nenhuma-prova) | — |

### Redefinir a senha

```mermaid
sequenceDiagram
    actor P as Pessoa
    participant A as API
    participant B as Banco
    participant W as Worker
    P->>A: e-mail da conta
    A->>B: há conta ativa com este e-mail comprovado?
    A-->>P: a mesma resposta, haja ou não
    B-->>W: mensagem a enviar
    W->>P: link de uma hora, só por e-mail
    P->>A: código do link, senha nova e segundo fator
    A->>B: troca a senha e encerra tudo, em uma transação
    W->>P: aviso de que a senha foi trocada
```

- **Pedir não muda nada na conta.** Qualquer um pode digitar o e-mail de outra pessoa.
- **A resposta não revela quem tem conta:** mesmo texto e tempo mínimo igual. O limite de um pedido por minuto e dez por dia também é silencioso.
- **O link vale uma hora e uma vez.** Pedir outro, trocar o endereço ou ter a conta bloqueada o inutiliza. Quem administra a empresa nunca o vê.
- **Trocar a senha encerra todas as sessões**, em todas as empresas e aparelhos, e apaga um cadastro de segundo fator que tenha ficado pela metade.
- **Não entra sozinho depois**, e o segundo fator continua ativo.
- **Conta sem e-mail comprovado não recebe link.** O endereço dela pode ter sido digitado errado.

### Trocar a senha já dentro

Em Configurações, Segurança. Pede a senha atual e, de quem o tem, o segundo fator, mesmo digitados há pouco: um computador esquecido aberto não pode trocar a senha do dono. As outras sessões terminam, e esta continua com um código novo.

Trocar é diferente de recalcular. Quando o custo do Argon2id aumenta, o hash é refeito na entrada, com a mesma senha: só `updated_at` muda, sem aviso nem trilha. `changed_at` guarda a última troca de verdade.

### Perder o celular

Marcar "Perdi o celular" ao usar um código de emergência suspende o aplicativo antigo e encerra as outras sessões na hora. A pessoa cai na etapa de cadastro e **não vê nenhuma empresa antes de cadastrar outro aparelho**. Se parar no meio, o antigo continua sem valer.

### Quando não sobra nenhuma prova

Sem o celular e sem códigos de emergência, a aplicação recusa, **mesmo que a pessoa seja a única proprietária**. Não existe senha mestra nem comando que devolva o acesso: ele serviria igualmente a quem tomasse o computador do servidor.

O que restaria é uma decisão humana, fora da aplicação: confirmar a identidade por outro meio, registrar quem decidiu e por quê, e só então alterar o banco com o papel administrador. **Isso não foi implementado, e o procedimento precisa ser decidido antes do uso real.**

Para não chegar lá: guarde os códigos longe do celular e tenha **duas pessoas como proprietárias**.

### Ver as sessões e trocar o e-mail

Também em Configurações, Segurança. A pessoa vê onde está conectada, encerra o que não reconhece e troca o próprio endereço, que só muda depois de comprovado. [Como funciona](TEAM.md#trocar-o-próprio-e-mail).

## Tentativas demais

| Situação | O que acontece | Como volta |
| --- | --- | --- |
| Três erros seguidos | Espera de 15 segundos, dobrando até 15 minutos | Esperando |
| **Cem senhas erradas** desde a última certa | A senha é suspensa, também quando os erros são em um convite. A resposta continua a mesma, e o titular é avisado por e-mail | Redefinindo a senha |
| **Cem códigos errados** desde o último certo, em qualquer caminho | O aplicativo é suspenso, sempre | Código de emergência e novo cadastro. Sem nenhum, [não há caminho pela aplicação](#quando-não-sobra-nenhuma-prova) |
| Noventa códigos errados, sem códigos de emergência, depois de acertar a senha | A **senha** é suspensa. As dez tentativas que restam ficam para o link | Link e código do aplicativo |
| Noventa códigos errados, sem códigos de emergência, pelo link de recuperação | O **link** deixa de valer, e a senha continua. As dez que restam ficam para a entrada | Entrando com a senha e o aplicativo |

- **A contagem é uma só.** Entrar, confirmar a identidade, redefinir a senha e aceitar um convite somam na mesma conta, no banco. Trocar de caminho, de aparelho ou de processo não devolve tentativas; só um código certo, do aplicativo ou de emergência, zera.
- **O tempo não devolve o que foi suspenso.** Do contrário, bastaria ao invasor ter paciência.
- **Quem estava no meio da entrada para também.** Com a senha suspensa, uma sessão que ainda não apresentou o segundo fator termina, inclusive a de quem ia cadastrá-lo. Quem já tinha terminado de entrar continua: um estranho errando de propósito não derruba quem está trabalhando.
- **Só uma recusa gravada conta.** Uma queda do banco, a falta da chave ou uma página fechada no meio não somam.
- **Conta sem e-mail comprovado não tem a senha suspensa**, porque não teria como voltar. A senha dela só alcança a tela que pede a comprovação.

#### Por que noventa e cem

O teto e a recuperação puxam para lados opostos. Suspender o aplicativo de quem não tem códigos de emergência tranca a pessoa; não suspender deixa o invasor tentar sem fim. As escolhas:

| Situação de quem não tem códigos | Resultado |
| --- | --- |
| O invasor sabe a senha | Para na nonagésima. A pessoa redefine a senha com o link e o aplicativo |
| O invasor lê o e-mail | Para na nonagésima. A pessoa entra com a senha e o aplicativo, e isso reabre o link |
| O invasor tem **os dois** | Chega à centésima, e o aplicativo é suspenso. A pessoa fica sem saída pela aplicação |

O último caso é o preço do limite: quem já tem as outras duas provas ficaria a um acerto de tomar a conta. Os dois caminhos nunca ficam fechados juntos antes disso: suspender a senha reabre o link, sem devolver as tentativas gastas. **Guardar os códigos de emergência evita os três casos.**

### Limite por origem

A espera é por conta, e não percebe quem tenta uma senha comum em muitas contas. `ACCESS_ORIGIN_LIMIT` define quantas **contas diferentes** podem ser recusadas a partir de um mesmo endereço em 15 minutos. Vale para a entrada, o segundo fator e a recuperação.

- **Desligado por padrão, e sem efeito neste computador:** aqui, todos chegam de `127.0.0.1`.
- **Errar muitas vezes a própria senha não conta**, para não bloquear os colegas da mesma rede.
- **Cabeçalhos como `X-Forwarded-For` são ignorados**, porque qualquer um os escreve. Atrás de um proxy, o endereço visto é o dele, e o limite bloquearia todos juntos: não o ligue até a entrega 16 definir o proxy confiável.

As referências são o [NIST SP 800-63B-4](https://pages.nist.gov/800-63-4/sp800-63b.html), seções 3.2.2 (no máximo cem falhas seguidas por autenticador, que então é desativado) e 4.2 (recuperação), e as folhas da OWASP sobre [autenticação](https://cheatsheetseries.owasp.org/cheatsheets/Authentication_Cheat_Sheet.html) e [recuperação de senha](https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html). O projeto não declara conformidade.

## Que links cada mudança inutiliza

| O que aconteceu | Recuperação | Comprovação do e-mail | Troca de e-mail | Convites que a pessoa recebeu | Avisos sem link |
| --- | --- | --- | --- | --- | --- |
| Senha redefinida ou trocada | Sim | Não se aplica: só existe antes de o e-mail ser comprovado | Sim | Não | Não |
| E-mail trocado | Sim | Sim | Sim | Só valem para o endereço convidado | Não |
| Conta bloqueada | Enquanto durar | Sim | Enquanto durar | Não podem ser aceitos com essa conta | Não |
| Pedido novo do mesmo tipo | O anterior | O anterior | O anterior | O anterior, ao reenviar | Não |
| Segundo fator trocado, sessões encerradas | Não | Não | Não: sem uma sessão da pessoa, o link não faz nada | Não | Não |
| Banco restaurado | Sim | Sim | Sim | Sim | Sim |

- **Por que a senha nova cancela a troca de e-mail:** o pedido pode ser de quem sabia a senha antiga. Sozinho ele não toma a conta, porque só vale em uma sessão da própria pessoa. Mas o link iria para a caixa do invasor, que poderia mandá-lo ao titular e esperar um clique.
- **Por que um convite não é cancelado:** ele é da empresa e prova só o endereço convidado. Aceitá-lo com uma conta existente já pede a senha atual.
- **Uma mensagem ainda na fila é conferida de novo ao enviar.** Se o pedido foi cancelado, ela não sai.

## Decisões

| Escolha | Motivo | Alternativa e custo |
| --- | --- | --- |
| Aplicativo autenticador | Sem custo por uso nem dependência de operadora | SMS custa por envio e pode ser desviado ao clonar o número. *Passkeys* resistem a páginas falsas; ficam para depois da entrega 5 |
| PyOTP, `cryptography` e `qrcode` | Nenhuma criptografia própria. Licenças MIT, Apache 2.0 ou BSD, e BSD | Escrever o TOTP seria curto, mas um erro ali não aparece nos testes comuns |
| QR desenhado como traçado SVG | A chave não vira imagem, arquivo nem endereço, e a política de segurança da página não muda | Um serviço externo de QR receberia a chave |
| Fernet com número da versão | Cifra e detecta alterações, e permite trocar a chave aos poucos | Cifrar dentro do PostgreSQL colocaria a chave nos logs e na memória do banco |
| Perda do celular só com senha e código de emergência | Duas provas independentes | Aceitar senha e link do e-mail ajudaria quem perdeu os códigos, mas muita gente deixa o e-mail aberto no mesmo celular. **Pode ser revista** |
| Suspender em 100, reservando as dez últimas tentativas a quem não tem códigos | Só o que foi atacado para de valer, e a pessoa se recupera sozinha | Só esperar daria palpites sem fim |
| Recuperação sem comando em `ops` | Um atalho administrativo vira a porta mais fraca | Um comando registrado na trilha resolveria a perda total. **Precisa de decisão** |
| Sem "confiar neste aparelho" | Seria mais um código de longa duração para proteger | Digitar o código a cada entrada, no máximo a cada 12 horas |

## Limites

- **O TOTP não protege contra uma página falsa** que peça a senha e o código e os use na hora. *Passkeys* protegem.
- **Quem tem o banco e a chave** consegue gerar códigos. A proteção é a separação das duas.
- **Perder o celular e todos os códigos de emergência** não tem saída pela aplicação. O mesmo vale para quem não tem códigos e tem a senha **e** o e-mail nas mãos de outra pessoa que erre cem vezes (DT-41).
- **Quem controla o e-mail de um vendedor sem segundo fator** consegue redefinir a senha dele. Ativar o fator evita isso.
- **Alguém que saiba o e-mail de uma pessoa pode suspender a senha dela**, errando cem vezes. Com as esperas, isso leva cerca de um dia, e ela é avisada e se recupera pelo link.
- **O limite por origem não foi testado atrás de um proxy** (entrega 16).

## Conceitos

- **TOTP:** código calculado com uma chave compartilhada e a hora ([RFC 6238](https://www.rfc-editor.org/rfc/rfc6238)). O servidor e o celular não conversam: basta os dois terem a chave e a hora certa. Veja `matching_counter`, em `app/access/factor_codes.py`.
- **Uso único de verdade:** conferir e gravar são o mesmo passo. `use_factor`, na migração `0015`, trava a linha, compara o intervalo e o grava antes de outra entrada ler.
- **Cifrar e calcular um hash são coisas diferentes.** A senha e os códigos de emergência só precisam ser comparados, então basta o hash, que não volta. A chave do aplicativo precisa voltar, então é cifrada.
