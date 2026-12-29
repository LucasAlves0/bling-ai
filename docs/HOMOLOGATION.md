# Homologação local

A aplicação em contêineres, neste computador e **só com dados fictícios**. Serve para ver a imagem funcionando e para ensaiar a perda do servidor antes de existir um de verdade. Não é uma implantação: nada sai deste computador, e nenhum serviço é contratado.

O que falta decidir para hospedar está em [HOSTING.md](HOSTING.md).

## Usar

Com o Docker Desktop aberto:

```powershell
.\.venv\Scripts\python.exe -m ops.homologation up
```

| Comando | O que faz |
| --- | --- |
| `up` | Constrói a imagem, sorteia as senhas, cria papéis e tabelas, põe as empresas fictícias e inicia tudo |
| `status` | Mostra cada serviço e a saúde dele |
| `down` | Para tudo e guarda os dados |
| `destroy` | Para tudo e **apaga os dados deste ambiente**, e de nenhum outro |
| `rehearse` | [Ensaia a perda do servidor](#o-ensaio), em um ambiente próprio, e apaga tudo no fim |

A página fica em `http://teseu-homologacao.localhost:8040`, e os e-mails simulados, em `http://127.0.0.1:58035`. As empresas não têm senhas prontas: para entrar, use a [demonstração](DEMO.md), que é outra ferramenta.

**Não mexe no banco de uso.** O projeto do Docker tem nome fixo (`teseu-homologacao`), portas e volume próprios. As senhas são sorteadas em `.homologacao/`, fora do Git. O programa não lê o `.env`, e as variáveis do terminal que configurariam outro servidor são retiradas antes de chamar o Docker.

## A imagem

| Item | Como é |
| --- | --- |
| Base | `python:3.12.16-slim`, com versão e *digest* fixos |
| Dependências | Só as de `requirements.txt`, sem resolver nada na hora, e a construção falha se faltar alguma. Seis dependências indiretas não estavam no arquivo e agora estão; um teste impede que isso volte |
| Conteúdo | Uma lista do que entra: `app/`, `pyproject.toml` e `requirements.txt`. Nada de `.env`, testes ou `ops/` |
| Usuário | Número 10001, sem terminal. Os arquivos são do root, e o disco é só de leitura |
| Processos | A mesma imagem serve à API, ao worker supervisionado e à migração |

## Os serviços

| Serviço | Perfil | Recebe | Saúde |
| --- | --- | --- | --- |
| `postgres` | — | a senha do administrador | `pg_isready` |
| `mail` | — | nada | `mailpit readyz` |
| `migrate` | `preparo` | só a senha da migração | termina sozinho |
| `api` | `aplicacao` | a própria senha e a chave do segundo fator | `/ready`, que consulta o banco |
| `worker` | `aplicacao` | só a própria senha | `python -m app.jobs.alive`: algum worker deu sinal no último minuto |

- Todas as portas publicadas são de `127.0.0.1`. Não há senha padrão: sem a configuração, o Compose recusa.
- O banco pede senha também a quem vem de `127.0.0.1`. A imagem oficial não pede, e aqui é desse endereço que a API e o worker chegam. Vale ao criar o volume: um ambiente mais antigo precisa de `destroy` e `up`.
- API, worker e e-mail **dividem o endereço do banco**, como em um pod. Fora de produção, a aplicação só aceita o banco e o simulador de e-mail em `127.0.0.1`, e isso continua valendo sem exceção.
- Bling, modelos de IA e avisos do caixa ficam sem chave e desligados.
- Ao parar, a API termina as respostas em andamento por até 20 s, e o worker, as tarefas.
- `/health` diz se o processo vive, e `/ready`, se ele pode atender. Quem reinicia deve olhar o primeiro; quem distribui os pedidos, o segundo.

## O ensaio

```powershell
.\.venv\Scripts\python.exe -m ops.homologation rehearse
```

Leva de três a quatro minutos, e o CI o repete a cada mudança. Para no primeiro passo que não cumprir o que promete:

1. Um servidor fictício sobe com a imagem. Só esta máquina o alcança, outro endereço é recusado, e uma ação vinda de outra página também.
2. A estrutura do banco **volta uma versão e avança** de novo, e os dados são os mesmos.
3. Uma **versão que não inicia** é percebida, e a anterior volta a atender.
4. Backup, [cópia cifrada](BACKUP.md#a-cópia-em-outro-lugar) em outra pasta e cópia do diário em uma terceira. Depois do backup, uma conversa é apagada e uma pessoa é desligada.
5. **O servidor é destruído**, com o volume.
6. Cópias alteradas, cortadas, vazias ou abertas com outra chave são recusadas.
7. Outro servidor, com **outras senhas**, recebe o backup. O conteúdo confere com o manifesto.
8. O banco está em quarentena: API, worker e backup não entram, e a liberação sem o diário é recusada.
9. Depois da revisão, a conversa apagada não volta, e só entra quem foi confirmado.
10. A API e o worker atendem com o banco recuperado. Nenhum log tem senha ou chave: nem os da migração, nem os de cada versão antes de ser trocada.

Medido em 28/12/2026 no Windows 11, com outras suítes rodando: 199 s ao todo, 17 s para restaurar um banco quase vazio.

## O que isto não prova

- **Tempo com dados de verdade.** O banco do ensaio é quase vazio: os 17 s não são um prazo de recuperação.
- **Outro computador.** Os dois servidores são contêineres do mesmo Docker, e as cópias, pastas do mesmo disco.
- **Um banco gerenciado**, em que o administrador não é superusuário (DT-24), HTTPS, proxy e domínio.
- **Voltar uma versão que apagou dados.** `downgrade` recusa o que destruiria cadastros; nesse caso, vale o backup.
