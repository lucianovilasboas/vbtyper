"""Configuração da aplicação, carregada de variáveis de ambiente e `.env`."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Modelos aceitos pelo domínio. A lista de preços fica em `vb_typer.services.stats`.
DEFAULT_ALLOWED_MODELS = ("gpt-4o-mini-transcribe", "gpt-transcribe")
# Modelos de texto (segunda etapa, dos perfis). Verificados na API em 21/10/2026.
DEFAULT_ALLOWED_SMART_MODELS = ("gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1")
DEFAULT_ALLOWED_CONTENT_TYPES = (
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/webm",
    "audio/ogg",
    "audio/mpeg",
    "audio/mp4",
    "audio/x-m4a",
    "audio/m4a",
)

WEEK_STARTS = ("monday", "sunday")
TRANSCRIPTION_MODES = ("literal", "smart")

# Lista de textos vinda de variável de ambiente. `NoDecode` desliga o JSON
# automático do pydantic-settings: sem ele, `VB_TYPER_ALLOWED_HOSTS=a,b` falha no
# start antes de `_split_csv` rodar (o pydantic-settings tentaria decodificar o
# valor como JSON).
CsvTuple = Annotated[tuple[str, ...], NoDecode]


def _split_csv(value: Any) -> Any:
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return ()
        if stripped.startswith("["):
            return json.loads(stripped)
        return tuple(part.strip() for part in stripped.split(",") if part.strip())
    return value


class AppSettings(BaseSettings):
    """Configuração efetiva do processo.

    Todas as variáveis usam o prefixo ``VB_TYPER_`` (ex.: ``VB_TYPER_PORT``).
    Nada sensível é lido daqui: a chave OpenAI vive no cofre do sistema.
    """

    model_config = SettingsConfigDict(
        env_prefix="VB_TYPER_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "VB Typer API"
    host: str = "127.0.0.1"
    port: int = 8765
    log_level: str = "INFO"

    # Diretórios explícitos (usados em testes). Quando vazios, `platformdirs` decide.
    config_dir: Path | None = None
    data_dir: Path | None = None
    database_path: Path | None = None

    # Segurança local.
    api_token: str | None = None
    allowed_hosts: CsvTuple = ("127.0.0.1", "localhost")
    cors_origins: CsvTuple = ()
    trust_origin_header: bool = True
    # Atrás de TLS (Traefik, por exemplo), o cookie de sessão deve ser Secure.
    cookie_secure: bool = False

    # Interface web (servida pelo próprio backend, na mesma origem).
    serve_web_ui: bool = True
    web_dir: Path | None = None

    # OpenAI.
    openai_base_url: str = "https://api.openai.com/v1"
    openai_timeout_s: float = 120.0
    keyring_service: str = "VibeTyper"
    keyring_username: str = "openai_api_key"

    # Áudio e transcrição.
    max_upload_bytes: int = 25 * 1024 * 1024
    # Teto de sanidade para a duração informada pelo cliente. O limite real é o
    # tamanho do arquivo; 4 h cobrem com folga o que cabe em 25 MB.
    max_audio_seconds: float = 4 * 3600.0
    allowed_models: CsvTuple = DEFAULT_ALLOWED_MODELS
    allowed_content_types: CsvTuple = DEFAULT_ALLOWED_CONTENT_TYPES
    default_model: str = "gpt-4o-mini-transcribe"
    default_language: str = "pt"
    # Modo de transcrição padrão: literal (as palavras reconhecidas como vieram).
    # O modo inteligente só entra quando o cliente pede.
    default_mode: str = "literal"
    # Modelo do ajuste do modo inteligente (só texto, então é outro modelo).
    smart_model: str = "gpt-4o-mini"
    # Modelos de texto autorizados; o padrão fica em `smart_model`.
    allowed_smart_models: CsvTuple = DEFAULT_ALLOWED_SMART_MODELS
    keep_audio: bool = True
    week_start: str = "monday"

    # Worker de jobs.
    worker_concurrency: int = Field(default=2, ge=1, le=16)

    # Atualizações: o manifesto da release mais recente (GitHub Releases). O
    # backend é o único que fala com o GitHub; os clientes perguntam a ele.
    release_enabled: bool = True
    release_repo: str = "lucianovilasboas/vbtyper"
    release_manifest_url: str = ""
    release_cache_s: int = 900
    release_timeout_s: float = 8.0

    @field_validator(
        "allowed_hosts",
        "cors_origins",
        "allowed_models",
        "allowed_content_types",
        "allowed_smart_models",
        mode="before",
    )
    @classmethod
    def _parse_lists(cls, value: Any) -> Any:
        return _split_csv(value)

    @field_validator("week_start")
    @classmethod
    def _parse_week_start(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in WEEK_STARTS:
            raise ValueError(f"week_start deve ser um de {WEEK_STARTS}")
        return normalized

    @field_validator("default_mode")
    @classmethod
    def _parse_mode(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in TRANSCRIPTION_MODES:
            raise ValueError(f"default_mode deve ser um de {TRANSCRIPTION_MODES}")
        return normalized

    @field_validator("log_level")
    @classmethod
    def _parse_level(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("openai_base_url")
    @classmethod
    def _parse_base_url(cls, value: str) -> str:
        return value.rstrip("/")


@lru_cache
def get_settings() -> AppSettings:
    """Configuração em cache para uso fora do ciclo da aplicação (CLI)."""
    return AppSettings()
