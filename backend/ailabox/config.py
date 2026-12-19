"""Typed configuration.

Settings are read, highest priority first, from:

1. environment variables (``AILABOX_<SECTION>__<KEY>``, e.g. ``AILABOX_DATABASE__URL``),
2. a ``.env`` file in the working directory,
3. the TOML file named by ``AILABOX_CONFIG`` (default ``ailabox.toml`` in the working
   directory, then ``/etc/ailabox/ailabox.toml``),
4. the defaults below.

Every field carries a description. ``ailabox config-docs`` turns them into the
configuration reference in the documentation, so keep descriptions accurate.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

DEFAULT_CONFIG_PATHS = (Path("ailabox.toml"), Path("/etc/ailabox/ailabox.toml"))


def config_file_path() -> Path | None:
    """Return the TOML config file in use, or None if there isn't one."""
    explicit = os.environ.get("AILABOX_CONFIG")
    if explicit:
        return Path(explicit)
    for candidate in DEFAULT_CONFIG_PATHS:
        if candidate.is_file():
            return candidate
    return None


class ServerSettings(BaseModel):
    """HTTP server for the API."""

    host: str = Field("0.0.0.0", description="Address the API listens on.")  # noqa: S104
    port: int = Field(8000, description="Port the API listens on.")
    public_url: str = Field(
        "http://localhost:8080",
        description=(
            "Public URL of the web app, e.g. ``https://mail.example.com``. Used for "
            "cookie security, allowed origins and links in notifications."
        ),
    )
    trusted_proxies: list[str] = Field(
        default_factory=lambda: ["127.0.0.1", "172.16.0.0/12", "10.0.0.0/8"],
        description="Proxy addresses whose X-Forwarded-For header is trusted.",
    )
    log_level: Literal["debug", "info", "warning", "error"] = Field(
        "info", description="Log verbosity."
    )

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")


class DatabaseSettings(BaseModel):
    """PostgreSQL connection for Ailabox's own data (index, views, rules, accounts)."""

    url: SecretStr = Field(
        SecretStr("postgresql+asyncpg://ailabox:ailabox@localhost:5432/ailabox"),
        description=(
            "SQLAlchemy URL for PostgreSQL 16 or newer, using the asyncpg driver: "
            "``postgresql+asyncpg://user:password@host:5432/ailabox``. The database needs "
            "the ``vector`` (pgvector) and ``pg_trgm`` extensions."
        ),
    )
    pool_size: int = Field(10, description="Connections kept open in the pool.")
    auto_migrate: bool = Field(
        True, description="Apply database migrations automatically when the API starts."
    )

    @field_validator("url")
    @classmethod
    def _require_asyncpg(cls, v: SecretStr) -> SecretStr:
        raw = v.get_secret_value()
        if raw.startswith(("postgres://", "postgresql://")):
            raw = "postgresql+asyncpg://" + raw.split("://", 1)[1]
        return SecretStr(raw)


class StalwartSettings(BaseModel):
    """Connection to the Stalwart mail server."""

    url: str = Field(
        "http://stalwart:8080",
        description="Internal base URL of Stalwart's HTTP listener (JMAP and management API).",
    )
    admin_user: str = Field("admin", description="Stalwart administrator user name.")
    admin_password: SecretStr = Field(
        SecretStr(""), description="Stalwart administrator password or API key."
    )
    mail_hostname: str = Field(
        "mail.example.com",
        description="Public host name of the mail server (MX target, IMAP and SMTP host).",
    )
    sync_poll_seconds: int = Field(
        15,
        description=(
            "How often the worker checks each mailbox for changes. Changes made in "
            "Ailabox itself show up immediately; this sets the delay for new mail and "
            "changes made in other mail apps."
        ),
    )
    quiet_hours: int = Field(
        12,
        ge=0,
        description=(
            "Warn administrators when no mail has arrived for this many hours: a relay, "
            "DNS or the network in front of the mail server may be down. 0 turns the "
            "warning off. A value set in Administration → Mail server takes precedence."
        ),
    )
    log_dir: str = Field(
        "/var/log/stalwart",
        description=(
            "Where Stalwart writes its log files (stalwart.log.YYYY-MM-DD), shared with "
            "Ailabox for Administration → Mail server. Empty turns the log view off."
        ),
    )
    log_days: int = Field(
        14,
        description="How many days of Stalwart's log files to keep. 0 keeps them all.",
    )


class AISettings(BaseModel):
    """Embedding and language-model providers. Everything AI is optional.

    Usually chosen in the app, under Administration → AI; what's saved there takes precedence
    over these values, which then only serve as a starting point.
    """

    embedding_provider: Literal["none", "ollama", "openai_compatible"] = Field(
        "none", description="Where embeddings for semantic search come from."
    )
    embedding_model: str = Field(
        "nomic-embed-text", description="Embedding model name at the provider."
    )
    llm_provider: Literal["none", "ollama", "anthropic", "openai_compatible"] = Field(
        "none",
        description=(
            "Language model for natural-language search, Ask mode and routing suggestions. "
            "With ``anthropic`` or another cloud provider, message content is sent to it."
        ),
    )
    llm_model: str = Field(
        "",
        description=(
            "Language model name at the provider. Empty means the provider's default "
            "(claude-opus-5-5 for anthropic)."
        ),
    )
    llm_temperature: float | None = Field(
        0.2,
        ge=0,
        le=2,
        description=(
            "Sampling temperature sent with each request to Ollama or an OpenAI-compatible "
            "server. Low values keep search translation and Ask answers close to the "
            "facts. Empty (null) leaves it to the server. Not sent to Claude, which "
            "doesn't accept it."
        ),
    )
    suggest_labels: bool = Field(
        True,
        description=(
            "Default for each person's 'suggest labels' setting (policy ai.suggest_labels): "
            "suggest labels for new inbox mail by comparing it with mail already labelled. "
            "Needs an embedding model; nothing leaves your server. Administrators can set "
            "or lock it in Administration → Policies."
        ),
    )
    llm_classification: bool = Field(
        False,
        description=(
            "Default for each person's 'let the language model read my mail' setting "
            "(policy ai.read_mail): ask the model about each new inbox message, which label "
            "fits, whether it needs a reply (tag:needs-reply), whether it looks like a scam. "
            "This sends an excerpt of every new message to the model; only allow it with a "
            "provider you trust with mail."
        ),
    )
    today_briefing: bool = Field(
        True,
        description=(
            "Default for each person's Today summary setting (policy ai.today_briefing): a "
            "short summary of the day's mail. Needs a language model that may read their "
            "mail, which writes the one-line notes it's built from."
        ),
    )
    record_confidence: float = Field(
        0.6,
        ge=0,
        le=1,
        description=(
            "Day View: how sure the language model must be of what kind of mail a message "
            "is (conversation, monitor, account, promotional). Below this, the message is "
            "counted as unclassified instead."
        ),
    )
    today_hide_scams: bool = Field(
        True,
        description=(
            "Default for each person's setting (policy ai.today_hide_scams): leave mail "
            "that scores as a likely scam out of Today (it's counted, and still in the mail)."
        ),
    )
    llm_disable_thinking: bool = Field(
        True,
        description=(
            "Ask local models with a thinking mode (e.g. Qwen3) not to use it. Ailabox asks "
            "for short JSON answers; thinking first makes them much slower and can use up "
            "the token limit. Sent as chat_template_kwargs (llama.cpp, vLLM) or think "
            "(Ollama); turn off if your server rejects it."
        ),
    )
    ollama_url: str = Field("http://ollama:11434", description="Base URL of an Ollama server.")
    openai_compatible_url: str = Field(
        "", description="Base URL of an OpenAI-compatible API (vLLM, llama.cpp, LM Studio...)."
    )
    api_key: SecretStr = Field(
        SecretStr(""), description="API key for a cloud or OpenAI-compatible provider."
    )
    embedding_url: str = Field(
        "",
        description=(
            "Base URL of a separate OpenAI-compatible server for embeddings (e.g. a second "
            "llama.cpp server started with --embedding). Empty: use openai_compatible_url."
        ),
    )
    embedding_api_key: SecretStr = Field(
        SecretStr(""),
        description="API key for embedding_url. Empty: use api_key.",
    )

    def embedding_endpoint(self) -> tuple[str, str]:
        """(URL, key) of the OpenAI-compatible embedding server."""
        url = self.embedding_url or self.openai_compatible_url
        key = self.embedding_api_key.get_secret_value() or self.api_key.get_secret_value()
        return url, key


class SearchSettings(BaseModel):
    """Search indexing."""

    language: str = Field(
        "english",
        description=(
            "PostgreSQL text-search configuration used for stemming subjects and bodies "
            "(e.g. english, german, french, simple). Changing it applies to newly indexed "
            "mail; run `ailabox reindex` to redo existing mail."
        ),
    )
    embed_batch_size: int = Field(
        16, description="Texts sent to the embedding model per request while indexing."
    )
    semantic_max_distance: float = Field(
        0.50,
        description=(
            "Search by meaning: the furthest (cosine distance) a meaning-only match may be. "
            "Model-dependent; the default suits nomic-embed-text."
        ),
    )
    semantic_margin: float = Field(
        0.08,
        description=(
            "Search by meaning: how much further than the best match another meaning-only "
            "match may be. Larger shows more loosely related mail."
        ),
    )
    index_pause_seconds: float = Field(
        0.5,
        description=(
            "Pause between indexing batches, so a large first index doesn't monopolise "
            "a small server."
        ),
    )


class SecuritySettings(BaseModel):
    """Sessions, login protection and first-run setup."""

    session_ttl_hours: int = Field(24 * 14, description="How long a login session lasts.")
    secret_key: SecretStr = Field(
        SecretStr(""),
        description=(
            "Key that encrypts stored secrets (OpenPGP and S/MIME private keys, import "
            "passwords) and signs internal URLs such as image-proxy links. If empty, one is "
            "generated on first start and kept in the database. Never change it, or add one "
            "to an installation that already has stored secrets: secrets encrypted with "
            "the old key can no longer be read."
        ),
    )
    setup_token: SecretStr = Field(
        SecretStr(""),
        description=(
            "Token required to create the first administrator in the web setup wizard. "
            "If empty, one is generated and printed to the API log while setup is pending."
        ),
    )
    login_max_failures: int = Field(
        5, description="Failed logins per user name and address before a lockout."
    )
    login_lockout_seconds: int = Field(300, description="Lockout duration after too many failures.")


class RiskSettings(BaseModel):
    """Scam and phishing checks. The defaults suit most installations."""

    trusted_authserv_ids: list[str] = Field(
        ["mail.protonmail.ch", "mx.google.com"],
        description=(
            "Servers whose Authentication-Results headers are believed, besides this "
            "server's own host name: the providers mail was imported from. Only the topmost "
            "such header is read, so a sender can't forge a passing result further down."
        ),
    )
    phone_region: str = Field(
        "US",
        description=(
            "Country (two letters) assumed for phone numbers written without a country "
            "code, when checking whether a number a message asks you to call is real."
        ),
    )
    ocr_languages: str = Field(
        "eng",
        description=(
            "Languages Tesseract reads in pictures attached to mail with almost no text "
            "(a fake invoice sent as an image), joined with + (eng+deu). Each needs its "
            "Tesseract language pack in the image. Empty turns reading pictures off."
        ),
    )
    ocr_days: int = Field(
        30,
        ge=0,
        description=(
            "Pictures are read only in mail received in this many days, so scoring "
            "imported mail doesn't read years of pictures. 0 turns reading pictures off."
        ),
    )


class TranslationSettings(BaseModel):
    """Where translation models are kept. Choosing how to translate is done in the app."""

    models_dir: str = Field(
        "/var/lib/ailabox/models",
        description=(
            "Directory for the built-in translator's language packs (downloaded from "
            "Administration → Translation). Keep it on a volume so packs survive upgrades."
        ),
    )
    index_url: str = Field(
        "https://raw.githubusercontent.com/argosopentech/argospm-index/main/index.json",
        description="Where the list of downloadable language packs (Argos models) comes from.",
    )


class Settings(BaseSettings):
    """All Ailabox settings."""

    model_config = SettingsConfigDict(
        env_prefix="AILABOX_",
        env_nested_delimiter="__",
        env_file=".env",
        extra="ignore",
    )

    server: ServerSettings = Field(default_factory=ServerSettings)
    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    stalwart: StalwartSettings = Field(default_factory=StalwartSettings)
    ai: AISettings = Field(default_factory=AISettings)
    search: SearchSettings = Field(default_factory=SearchSettings)
    security: SecuritySettings = Field(default_factory=SecuritySettings)
    risk: RiskSettings = Field(default_factory=RiskSettings)
    translation: TranslationSettings = Field(default_factory=TranslationSettings)

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [
            init_settings,
            env_settings,
            dotenv_settings,
        ]
        path = config_file_path()
        if path is not None and path.is_file():
            sources.append(TomlConfigSettingsSource(settings_cls, toml_file=path))
        sources.append(file_secret_settings)
        return tuple(sources)


@lru_cache
def get_settings() -> Settings:
    return Settings()
