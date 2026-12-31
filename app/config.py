import re
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Self
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy import URL

from app.access.factor_keys import FactorKeys
from app.erp.coverage import Data
from app.integrations.secrets import ConnectionKeys
from app.keyring import parse_keys, read_keys
from app.knowledge.contract import read_public_keys
from app.knowledge.embeddings import LocalEmbedder


class ModelSettings(BaseSettings):
    """Acesso ao modelo de linguagem, separado para não ser exigido pelas demais rotas."""

    openai_api_key: SecretStr = Field(min_length=1)
    openai_model: str = Field(min_length=1)

    # O mesmo .env guarda variáveis de outras classes; sem "ignore", elas seriam um erro.
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")


def load_model_settings(env_file: str | Path | None = ".env") -> ModelSettings | None:
    """None se faltar alguma variável; o erro do Pydantic não é propagado."""
    try:
        return ModelSettings(_env_file=env_file)
    except ValidationError:
        return None


class BlingConfigurationError(Exception):
    """Diz qual variável está errada."""


CALLBACK_PATH = "/auth/bling/callback"


class BlingSettings(BaseSettings):
    """Como a aplicação se conecta ao Bling. Vale para todas as empresas; a autorização é de cada uma."""

    # Para onde o Bling devolve a pessoa. Vem só daqui: um endereço enviado pelo navegador levaria o código a outro
    # lugar. Em 127.0.0.1 serve ao uso neste computador; hospedado, precisa ser o mesmo endereço da página.
    callback_url: str = Field(
        f"http://127.0.0.1:8000{CALLBACK_PATH}",
        pattern=rf"^(https://[a-z0-9.-]+(:\d+)?|http://127\.0\.0\.1:\d+){CALLBACK_PATH}$",
    )
    # "read_write" aceita também a permissão de escrita, se o Bling não separar as duas (DT-07). READ_TOOLS continua
    # impedindo a escrita, mas o acesso guardado passa a permiti-la: é uma decisão, não um padrão.
    scope: Literal["read", "read_write"] = "read"
    # Os tipos de dado do Bling ligados além das vendas, separados por vírgula (docs/BLING_COVERAGE.md). Vazio até a
    # conferência autorizada em uma conta real: ligar um tipo deixa a aplicação consultá-lo, e a permissão da pessoa
    # continua valendo.
    reads: Annotated[frozenset[Data], NoDecode] = frozenset()
    # As chaves que cifram o acesso de cada empresa, como versão:chave. Sem elas, nenhuma empresa conecta.
    token_keys: SecretStr = SecretStr("")

    model_config = SettingsConfigDict(
        env_prefix="BLING_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    @field_validator("reads", mode="before")
    @classmethod
    def _named_reads(cls, value: Any) -> Any:
        return [one.strip() for one in value.split(",") if one.strip()] if isinstance(value, str) else value

    @field_validator("token_keys")
    @classmethod
    def _readable_keys(cls, value: SecretStr) -> SecretStr:
        parse_keys(value.get_secret_value())
        return value

    def keys(self) -> ConnectionKeys:
        return ConnectionKeys(parse_keys(self.token_keys.get_secret_value()))

    def check(self, access: "AccessSettings") -> None:
        """O retorno é deste computador ou da própria página, e em produção só da página. E cada chave tem um uso."""
        mine, others = (read_keys(text.get_secret_value()) for text in (self.token_keys, access.factor_keys))
        if set(mine.values()) & set(others.values()):
            raise BlingConfigurationError("BLING_TOKEN_KEYS não pode repetir uma chave de ACCESS_FACTOR_KEYS.")
        local = self.callback_url.startswith("http://")
        if local and access.environment != "production":
            return
        if self.callback_url != access.public_url + CALLBACK_PATH:
            raise BlingConfigurationError("BLING_CALLBACK_URL precisa usar o endereço de ACCESS_PUBLIC_URL.")


def load_bling_settings(env_file: str | Path | None = ".env") -> BlingSettings:
    try:
        return BlingSettings(_env_file=env_file)
    except ValidationError as exc:
        names = sorted({f"BLING_{str(error['loc'][0]).upper()}" for error in exc.errors(include_input=False)})
    raise BlingConfigurationError(f"configuração inválida ({', '.join(names)}).")


class AccessConfigurationError(Exception):
    """Diz qual variável está errada."""


class AccessSettings(BaseSettings):
    """Prazos dos convites e das sessões e o endereço da página."""

    activation_hours: int = Field(24, ge=1, le=168)
    invitation_hours: int = Field(72, ge=1, le=720)
    # Todos os processos da API precisam dos mesmos valores. O banco recusa sessões de mais de 12 horas.
    session_hours: int = Field(12, ge=1, le=12)
    idle_minutes: int = Field(30, ge=5, le=60)
    seller_idle_minutes: int = Field(60, ge=5, le=60)
    # Um nome só desta aplicação, que o navegador resolve sozinho para este computador. Com 127.0.0.1 ou
    # localhost, o cookie da sessão iria também para outros programas locais.
    public_url: str = Field(
        "http://bling-ai.localhost:8000", pattern=r"^(https://[a-z0-9.-]+|http://[a-z0-9-]+\.localhost)(:\d+)?$"
    )
    # Validade do link que comprova o e-mail de quem já tem conta.
    email_link_hours: int = Field(24, ge=1, le=24)
    # As chaves que cifram os segredos do segundo fator, como versão:chave. Sem elas, ninguém o cadastra nem o usa.
    factor_keys: SecretStr = SecretStr("")
    # Quantas contas diferentes podem ser recusadas a partir de uma origem em 15 minutos. 0 desliga, e é o certo
    # neste computador e atrás de um proxy (docs/ACCOUNT_SECURITY.md).
    origin_limit: int = Field(0, ge=0, le=1000)
    environment: Literal["development", "test", "production"] = Field("development", validation_alias="APP_ENV")

    model_config = SettingsConfigDict(
        env_prefix="ACCESS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    @field_validator("factor_keys")
    @classmethod
    def _readable_keys(cls, value: SecretStr) -> SecretStr:
        parse_keys(value.get_secret_value())
        return value

    def keys(self) -> FactorKeys:
        return FactorKeys(parse_keys(self.factor_keys.get_secret_value()))

    @field_validator("public_url")
    @classmethod
    def _as_the_browser_sends_it(cls, value: str) -> str:
        """O navegador omite a porta padrão: com ela aqui, o endereço certo nunca seria reconhecido."""
        address = urlsplit(value)
        if address.port == {"http": 80, "https": 443}[address.scheme]:  # .port recusa números acima de 65535
            raise ValueError("retire a porta padrão")
        return value


def load_access_settings(env_file: str | Path | None = ".env") -> AccessSettings:
    try:
        return AccessSettings(_env_file=env_file)
    except ValidationError as exc:
        fields = {str(error["loc"][0]) for error in exc.errors(include_input=False)}
        names = sorted(name if name.isupper() else f"ACCESS_{name.upper()}" for name in fields)
    raise AccessConfigurationError(f"configuração inválida ({', '.join(names)}).")


class PosConfigurationError(Exception):
    """Diz qual variável está errada."""


class PosSettings(BaseSettings):
    """O que está ligado do Frente de Caixa. Tudo começa desligado."""

    # A entrada dos avisos de venda. Só com o Bling simulado, até a validação real (entrega 8.5).
    events: bool = False
    # Avisar pessoas de verdade sobre uma sugestão. A empresa também precisa escolher. Só com dados fictícios.
    offers: bool = False
    # Avisar também pelo navegador (Web Push). Passa por um serviço externo: nunca com pessoas de verdade ainda.
    push: bool = False
    # Analisar vendas passadas e pôr em vigor as regras que alguém aceitou (docs/LEARNING.md). Só com dados fictícios.
    learned: bool = False
    push_key: SecretStr = SecretStr("")  # python -m ops.push new-key
    push_contact: str = Field("", pattern=r"^(|mailto:[^@\s]+@[^@\s]+|https://\S+)$")  # o serviço o exige

    model_config = SettingsConfigDict(
        env_prefix="PDV_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    @field_validator("push_key")
    @classmethod
    def _readable_key(cls, value: SecretStr) -> SecretStr:
        """32 bytes em base64url, sem o valor no erro."""
        if (key := value.get_secret_value()) and not re.fullmatch(r"[A-Za-z0-9_-]{43}=?", key):
            raise ValueError("use a chave gerada pelo comando new-key")
        return value

    def check(self, access: AccessSettings) -> None:
        if self.events and access.environment == "production":
            raise PosConfigurationError("PDV_EVENTS ainda não pode ser ligada em produção: falta a validação real.")
        if self.offers and access.environment == "production":
            raise PosConfigurationError("PDV_OFFERS ainda não pode ser ligada em produção: falta a validação real.")
        if self.learned and access.environment == "production":
            raise PosConfigurationError("PDV_LEARNED ainda não pode ser ligada em produção: falta a validação real.")
        if self.push and not self.offers:
            raise PosConfigurationError("PDV_PUSH só funciona com PDV_OFFERS, que é recusada em produção.")
        if self.push and not (self.push_key.get_secret_value() and self.push_contact):
            raise PosConfigurationError("PDV_PUSH precisa de PDV_PUSH_KEY e PDV_PUSH_CONTACT.")


def load_pos_settings(env_file: str | Path | None = ".env") -> PosSettings:
    try:
        return PosSettings(_env_file=env_file)
    except ValidationError as exc:
        names = sorted({f"PDV_{str(error['loc'][0]).upper()}" for error in exc.errors(include_input=False)})
    raise PosConfigurationError(f"configuração inválida ({', '.join(names)}).")


class KnowledgeConfigurationError(Exception):
    """Mensagem sem valores."""


class KnowledgeSettings(BaseSettings):
    """A base de conhecimento técnico (docs/KNOWLEDGE_BASE.md). Desligada até alguém dizer onde ela está."""

    enabled: bool = False
    # A pasta em que as publicações chegam. O worker só a lê; quem escreve nela é a entrega da base.
    folder: Path | None = None
    # As chaves públicas aceitas, em base64 e separadas por vírgula: duas durante uma troca.
    keys: str = ""
    # Candidatos que ninguém verificou, só para quem cuida da curadoria. Sem a pasta, o modo não existe.
    exploratory_folder: Path | None = None
    # Aceitar publicações fictícias. Só para a demonstração e os testes.
    synthetic: bool = False
    # A busca por significado na biblioteca: um servidor de modelos neste computador, o modelo e a semelhança mínima,
    # que sai de uma avaliação com aquele modelo. Sem o endereço, a busca é só por código e por palavras.
    embeddings_url: str = ""
    embeddings_model: str = ""
    embeddings_cut: float | None = Field(None, gt=0, lt=1)

    model_config = SettingsConfigDict(
        env_prefix="KNOWLEDGE_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    @field_validator("keys")
    @classmethod
    def _readable_keys(cls, value: str) -> str:
        read_public_keys(value)
        return value

    def trusted(self) -> dict[str, bytes]:
        return read_public_keys(self.keys)

    @property
    def exploratory(self) -> bool:
        return self.enabled and self.exploratory_folder is not None

    def embedder(self) -> LocalEmbedder | None:
        if not self.enabled or not self.embeddings_url:
            return None
        return LocalEmbedder(self.embeddings_url, self.embeddings_model, self.embeddings_cut)

    def _check_embeddings(self) -> None:
        """O texto de um documento da loja vai para este endereço: ele não pode ser o de outro computador."""
        if not self.embeddings_url:
            return
        try:
            address = urlsplit(self.embeddings_url)
            local = address.hostname in ("127.0.0.1", "::1") and address.port is not None
        except ValueError:
            local = False
        if not local or address.scheme != "http" or address.username or address.path.strip("/") or address.query:
            raise KnowledgeConfigurationError("KNOWLEDGE_EMBEDDINGS_URL precisa ser http://127.0.0.1 com a porta.")
        if not self.embeddings_model or self.embeddings_cut is None:
            raise KnowledgeConfigurationError(
                "a busca por significado precisa de KNOWLEDGE_EMBEDDINGS_MODEL e KNOWLEDGE_EMBEDDINGS_CUT."
            )
        if "cloud" in self.embeddings_model.lower():  # o servidor local repassaria o texto para fora
            raise KnowledgeConfigurationError("o modelo de KNOWLEDGE_EMBEDDINGS_MODEL precisa rodar neste computador.")

    def check(self, access: AccessSettings) -> None:
        if not self.enabled:
            return
        if (self.folder or self.exploratory_folder) and not self.trusted():
            raise KnowledgeConfigurationError("a base de conhecimento precisa de KNOWLEDGE_KEYS.")
        if self.folder and self.folder == self.exploratory_folder:
            raise KnowledgeConfigurationError("os candidatos precisam de outra pasta, e não da mesma da base.")
        self._check_embeddings()
        if self.synthetic and access.environment == "production":
            raise KnowledgeConfigurationError("KNOWLEDGE_SYNTHETIC não pode ser ligada em produção.")


def load_knowledge_settings(env_file: str | Path | None = ".env") -> KnowledgeSettings:
    try:
        return KnowledgeSettings(_env_file=env_file)
    except ValidationError as exc:
        names = sorted({f"KNOWLEDGE_{str(error['loc'][0]).upper()}" for error in exc.errors(include_input=False)})
    raise KnowledgeConfigurationError(f"configuração inválida ({', '.join(names)}).")


class AssistantConfigurationError(Exception):
    """Mensagem sem valores."""


class AssistantSettings(BaseSettings):
    """O assistente com modelos de verdade (docs/ASSISTANT.md#ligar-neste-computador). Começa desligado."""

    enabled: bool = False
    # Uma chave de cada provedor, só deste uso: nem a de outro cliente, nem a OPENAI_API_KEY da pergunta avulsa.
    anthropic_key: SecretStr = SecretStr("")
    openai_key: SecretStr = SecretStr("")

    model_config = SettingsConfigDict(
        env_prefix="ASSISTANT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    def keys(self) -> dict[str, SecretStr]:
        """As preenchidas, pelo nome do provedor."""
        found = {"anthropic": self.anthropic_key, "openai": self.openai_key}
        return {name: key for name, key in found.items() if key.get_secret_value()}

    def check(self, access: AccessSettings) -> None:
        if not self.enabled:
            return
        if access.environment == "production":
            raise AssistantConfigurationError(
                "ASSISTANT_ENABLED ainda não pode ser ligada em produção: falta a validação real."
            )
        if not self.keys():
            raise AssistantConfigurationError(
                "ASSISTANT_ENABLED precisa de ASSISTANT_ANTHROPIC_KEY ou de ASSISTANT_OPENAI_KEY."
            )


def load_assistant_settings(env_file: str | Path | None = ".env") -> AssistantSettings:
    try:
        return AssistantSettings(_env_file=env_file)
    except ValidationError as exc:
        names = sorted({f"ASSISTANT_{str(error['loc'][0]).upper()}" for error in exc.errors(include_input=False)})
    raise AssistantConfigurationError(f"configuração inválida ({', '.join(names)}).")


class WebConfigurationError(Exception):
    """Mensagem sem valores."""


class WebSearchSettings(BaseSettings):
    """A pesquisa na internet (docs/WEB_SEARCH.md). Sem um buscador, ela não existe nesta instalação."""

    # O endereço de um SearXNG deste operador. Nem a página, nem o modelo, nem o banco podem mudá-lo.
    search_url: str = ""

    model_config = SettingsConfigDict(
        env_prefix="WEB_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    def address(self) -> str:
        """Conferido. Quem o usa é app/assistant/assembly.py."""
        if not self.search_url:
            return ""
        try:
            address = urlsplit(self.search_url)
            host, port = address.hostname, address.port
        except ValueError:
            host = port = None
        # Fora deste computador, as palavras pesquisadas só andam cifradas.
        local = host in ("127.0.0.1", "::1") and port is not None
        plain = address.username or address.password or address.query or address.fragment if host else True
        if plain or not (address.scheme == "https" or (address.scheme == "http" and local)):
            raise WebConfigurationError("WEB_SEARCH_URL precisa ser https, ou http://127.0.0.1 com a porta.")
        return self.search_url


class ChatConfigurationError(Exception):
    """Mensagem sem valores."""


class ChatSettings(BaseSettings):
    """As conversas com o assistente. O que falta decidir fica sem valor, e nada é presumido."""

    # Dias sem uso até uma conversa ser apagada. Vazio: fica até a pessoa apagar. Decisão pendente do proprietário.
    retention_days: int | None = Field(None, ge=30, le=3650)
    # O mesmo para os arquivos já usados em uma pergunta. Os que ninguém usou saem em 24 horas, sempre.
    file_retention_days: int | None = Field(None, ge=30, le=3650)

    model_config = SettingsConfigDict(
        env_prefix="CHAT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )


def load_chat_settings(env_file: str | Path | None = ".env") -> ChatSettings:
    try:
        return ChatSettings(_env_file=env_file)
    except ValidationError as exc:
        names = sorted({f"CHAT_{str(error['loc'][0]).upper()}" for error in exc.errors(include_input=False)})
    raise ChatConfigurationError(f"configuração inválida ({', '.join(names)}).")


class MailConfigurationError(Exception):
    """Diz o que está errado na configuração do envio, nunca o valor lido."""


class MailSettings(BaseSettings):
    """Por onde o worker envia e-mails. Sem configuração, o simulador do compose.yaml.

    Um simulador em produção perderia convites em silêncio, e um provedor de verdade no desenvolvimento
    escreveria para pessoas. Por isso cada ambiente recusa o do outro.
    """

    environment: Literal["development", "test", "production"] = Field("development", validation_alias="APP_ENV")
    host: str = Field("127.0.0.1", min_length=1)
    port: int = Field(1025, ge=1, le=65535)
    security: Literal["none", "starttls", "tls"] = "none"
    user: str = ""
    password: SecretStr = SecretStr("")
    sender: str = Field("nao-responda@bling-ai.example", pattern=r"^[^@\s<>\"]+@[^@\s<>\"]+$")
    timeout_seconds: int = Field(20, ge=1, le=60)

    model_config = SettingsConfigDict(
        env_prefix="MAIL_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    @property
    def simulated(self) -> bool:
        return self.environment != "production"

    @model_validator(mode="after")
    def _match_the_environment(self) -> Self:
        local = self.host in ("127.0.0.1", "localhost", "::1")
        if self.simulated:
            if not local or self.user or self.password.get_secret_value():
                raise ValueError("fora de produção, só o simulador deste computador, sem usuário nem senha")
        elif local or self.security == "none" or not self.user or not self.password.get_secret_value():
            raise ValueError("em produção, um provedor real, com TLS, usuário e senha")
        elif self.sender.endswith(".example"):
            raise ValueError("em produção, um remetente de verdade")
        return self


def load_mail_settings(env_file: str | Path | None = ".env") -> MailSettings:
    try:
        return MailSettings(_env_file=env_file)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False, include_context=False)
    reasons = sorted({f"MAIL_{str(error['loc'][0]).upper()}" if error["loc"] else error["msg"] for error in errors})
    raise MailConfigurationError(f"configuração inválida ({', '.join(reasons)}).")


class DatabaseConfigurationError(Exception):
    """Diz qual variável está errada, nunca o valor lido."""


class DatabaseSettings(BaseSettings):
    """Endereço do PostgreSQL, comum a todos. Cada processo usa a subclasse do próprio papel.

    A senha de cada papel tem uma variável só dela: um processo sem a sua fica sem banco, em vez
    de usar a de outro. O que cada papel pode fazer está em docs/DATABASE.md.
    """

    environment: Literal["development", "test", "production"] = Field("development", validation_alias="APP_ENV")
    host: str = Field("127.0.0.1", min_length=1)
    port: int = Field(5433, ge=1, le=65535)
    db: str = Field("bling_ai", min_length=1)
    sslmode: Literal["disable", "prefer", "require", "verify-full"] = "prefer"
    pool_size: int = Field(5, ge=1, le=50)

    role: ClassVar[str]
    credential_variable: ClassVar[str]
    password: SecretStr

    model_config = SettingsConfigDict(
        env_prefix="POSTGRES_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    @model_validator(mode="after")
    def _protect_production(self) -> Self:
        # "require" cifra, mas não confere com quem está falando.
        if self.environment == "production" and self.sslmode != "verify-full":
            raise ValueError("em produção, POSTGRES_SSLMODE precisa ser verify-full")
        return self

    @property
    def username(self) -> str:
        return self.role

    @property
    def is_local(self) -> bool:
        return self.host in ("127.0.0.1", "localhost", "::1") and self.environment != "production"

    def url(self) -> URL:
        """Montada por partes: uma senha com @ ou / não quebra o endereço, e `str()` a esconde."""
        return URL.create(
            "postgresql+psycopg",
            username=self.username,
            password=self.password.get_secret_value(),
            host=self.host,
            port=self.port,
            database=self.db,
        )

    def connection(self, application_name: str, database: str | None = None) -> dict[str, str | int]:
        """Os mesmos dados de `url`, para quem usa o psycopg diretamente."""
        return {
            "host": self.host,
            "port": self.port,
            "dbname": database or self.db,
            "user": self.username,
            "password": self.password.get_secret_value(),
            **self.connect_args(application_name),
        }

    def connect_args(self, application_name: str) -> dict[str, str | int]:
        return {
            "sslmode": self.sslmode,
            "connect_timeout": 5,
            "application_name": application_name,
            # As tabelas da fila ficam no esquema "fila". O fuso fixo evita depender do servidor.
            "options": "-c search_path=public,fila -c timezone=UTC -c statement_timeout=30s "
            "-c idle_in_transaction_session_timeout=60s",
        }


class AdminDatabase(DatabaseSettings):
    """Cria os papéis e restaura backups. É o administrador que a imagem do PostgreSQL cria."""

    credential_variable = "POSTGRES_PASSWORD"
    user: str = Field("bling_ai", min_length=1)
    password: SecretStr = Field(min_length=1, validation_alias=credential_variable)

    @property
    def username(self) -> str:
        return self.user


class MigrationDatabase(DatabaseSettings):
    """Dono das tabelas: o único que muda a estrutura."""

    role = "bling_ai_migracao"
    credential_variable = "POSTGRES_MIGRATION_PASSWORD"
    password: SecretStr = Field(min_length=1, validation_alias=credential_variable)


class ApiDatabase(DatabaseSettings):
    role = "bling_ai_api"
    credential_variable = "POSTGRES_API_PASSWORD"
    password: SecretStr = Field(min_length=1, validation_alias=credential_variable)


class WorkerDatabase(DatabaseSettings):
    role = "bling_ai_worker"
    credential_variable = "POSTGRES_WORKER_PASSWORD"
    password: SecretStr = Field(min_length=1, validation_alias=credential_variable)


class BackupDatabase(DatabaseSettings):
    """Lê tudo e não grava nada."""

    role = "bling_ai_backup"
    credential_variable = "POSTGRES_BACKUP_PASSWORD"
    password: SecretStr = Field(min_length=1, validation_alias=credential_variable)


def load_database_settings[T: DatabaseSettings](kind: type[T], env_file: str | Path | None = ".env") -> T | None:
    """None se a senha do papel não foi preenchida; erro se algo foi preenchido errado."""
    try:
        return kind(_env_file=env_file)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False, include_context=False)
        if all(error["loc"] == (kind.credential_variable,) for error in errors):
            return None
        fields = sorted({str(error["loc"][0]) if error["loc"] else error["msg"] for error in errors})
    names = ", ".join(f"POSTGRES_{field.upper()}" if field.islower() else field for field in fields)
    raise DatabaseConfigurationError(f"configuração inválida ({names}).")


def require_database_settings[T: DatabaseSettings](kind: type[T]) -> T:
    """Para os comandos, que não têm o que fazer sem o banco."""
    settings = load_database_settings(kind)
    if settings is None:
        raise DatabaseConfigurationError(f"preencha {kind.credential_variable} no .env (docs/DATABASE.md).")
    return settings
