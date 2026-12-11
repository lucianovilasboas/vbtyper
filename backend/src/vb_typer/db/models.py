"""Modelos persistidos no SQLite."""

from __future__ import annotations

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from vb_typer.db.base import Base


class Transcription(Base):
    __tablename__ = "transcriptions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[str] = mapped_column(String(19), nullable=False, index=True)
    audio_path: Mapped[str | None] = mapped_column(Text)
    audio_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_s: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    words: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    model: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    language: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    transcribe_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    insert_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inserted: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Como o texto foi entregue ("literal" ou "smart") e o que a transcrição
    # devolveu antes do ajuste, para auditar e poder voltar atrás.
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="literal")
    # Perfil aplicado (slug). `mode` continua sendo o resumo literal/smart.
    profile: Mapped[str] = mapped_column(String(40), nullable=False, default="literal")
    raw_text: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    # Quantos ditados anteriores entraram como contexto de continuidade.
    continuity_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Destino de entrega ("text", "tui", ...) e ferramentas efetivas aplicadas,
    # para o cliente e o histórico saberem como o texto foi preparado.
    delivery: Mapped[str] = mapped_column(String(20), nullable=False, default="text")
    tools: Mapped[list] = mapped_column(JSON, nullable=False, default=list)

    # De onde veio o ditado (aparelho). Nulo nos registros anteriores aos
    # dispositivos e nos importados: origem desconhecida, nunca inventada.
    device_id: Mapped[str | None] = mapped_column(String(64), index=True)

    # Rastreabilidade da importação do app 1.x (idempotência).
    legacy_source: Mapped[str | None] = mapped_column(String(255))
    legacy_id: Mapped[int | None] = mapped_column(Integer)

    __table_args__ = (
        UniqueConstraint("legacy_source", "legacy_id", name="uq_transcriptions_legacy"),
    )


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    # Sub-fase do processamento ("", "transcribing", "rendering"), para o
    # cliente mostrar o que está acontecendo de fato.
    phase: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    created_at: Mapped[str] = mapped_column(String(19), nullable=False, index=True)
    updated_at: Mapped[str] = mapped_column(String(19), nullable=False)
    started_at: Mapped[str | None] = mapped_column(String(19))
    finished_at: Mapped[str | None] = mapped_column(String(19))

    model: Mapped[str] = mapped_column(String(64), nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="literal")
    profile: Mapped[str] = mapped_column(String(40), nullable=False, default="literal")
    # Aparelho que enviou o áudio (mesmo valor que vai para a transcrição).
    device_id: Mapped[str | None] = mapped_column(String(64), index=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    content_type: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_s: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    audio_path: Mapped[str | None] = mapped_column(Text)
    transcription_id: Mapped[int | None] = mapped_column(
        ForeignKey("transcriptions.id", ondelete="SET NULL")
    )
    error: Mapped[str | None] = mapped_column(Text)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class AppSetting(Base):
    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    model: Mapped[str] = mapped_column(String(64), nullable=False)
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="literal")
    # Perfil usado quando o cliente não escolhe um na hora do ditado.
    default_profile: Mapped[str] = mapped_column(String(40), nullable=False, default="literal")
    # Modelo de texto (segunda etapa). O ambiente define só o valor inicial.
    smart_model: Mapped[str] = mapped_column(String(64), nullable=False, default="gpt-4o-mini")
    week_start: Mapped[str] = mapped_column(String(16), nullable=False, default="monday")
    # Atalhos do cliente desktop ({"profile_next": "ctrl+alt+Tab", ...}).
    hotkeys: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    # A semente dos perfis padrão já rodou (uma vez; apagar não ressuscita).
    profiles_seeded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    updated_at: Mapped[str] = mapped_column(String(19), nullable=False)


class Profile(Base):
    """Perfil de texto; os padrões nascem de uma semente e são editáveis."""

    __tablename__ = "profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(40), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    instructions: Mapped[str] = mapped_column(Text, nullable=False)
    hint: Mapped[str | None] = mapped_column(Text)
    options: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    # Veio do padrão (badge "padrão" no app); não é mais somente leitura.
    seeded: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Ordem dos padrões na lista; os personalizados usam 0 e caem no nome.
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[str] = mapped_column(String(19), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(19), nullable=False)


class Device(Base):
    """Aparelho que usa a API. O ``id`` vem do cliente (uuid) e é o mesmo de
    todas as requisições dele; sem ele, o ditado fica sem origem."""

    __tablename__ = "devices"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # Nome editável na interface ("mint-xps", "Chrome · Linux").
    name: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    platform: Mapped[str] = mapped_column(String(20), nullable=False, default="")
    client_version: Mapped[str] = mapped_column(String(20), nullable=False, default="")
    first_seen: Mapped[str] = mapped_column(String(19), nullable=False)
    last_seen: Mapped[str] = mapped_column(String(19), nullable=False, index=True)
    # Arquivar esconde da lista sem perder a origem do histórico.
    archived_at: Mapped[str | None] = mapped_column(String(19))
    created_at: Mapped[str] = mapped_column(String(19), nullable=False)
    updated_at: Mapped[str] = mapped_column(String(19), nullable=False)


class TranscriptionVersion(Base):
    """Cada geração editorial de um ditado, a partir do texto reconhecido."""

    __tablename__ = "transcription_versions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    transcription_id: Mapped[int] = mapped_column(
        ForeignKey("transcriptions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    profile: Mapped[str] = mapped_column(String(40), nullable=False, default="literal")
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    model: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    prompt_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    created_at: Mapped[str] = mapped_column(String(19), nullable=False)
    error: Mapped[str | None] = mapped_column(Text)
