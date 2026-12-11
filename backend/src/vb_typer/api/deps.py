"""Dependências do FastAPI e composição dos serviços."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Header, Request
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from vb_typer import __version__
from vb_typer.adapters.audio_store import AudioStore
from vb_typer.adapters.openai import OpenAIAdapter
from vb_typer.adapters.secrets import SecretsAdapter
from vb_typer.core.config import AppSettings
from vb_typer.core.paths import AppPaths
from vb_typer.core.security import TOKEN_COOKIE, bearer_token, token_matches
from vb_typer.db.session import make_engine, make_session_factory
from vb_typer.domain.devices import DeviceClaim, parse_claim
from vb_typer.domain.errors import UnauthorizedError
from vb_typer.services.continuity import ContinuityService
from vb_typer.services.devices import DeviceService
from vb_typer.services.history import HistoryService
from vb_typer.services.profiles import ProfileService
from vb_typer.services.releases import ReleaseService
from vb_typer.services.renditions import RenditionService
from vb_typer.services.settings import SettingsService
from vb_typer.services.stats import StatsService
from vb_typer.services.transcription import TranscriptionService
from vb_typer.workers.manager import JobManager


@dataclass
class Container:
    settings: AppSettings
    paths: AppPaths
    engine: Engine
    session_factory: sessionmaker[Session]
    secrets: SecretsAdapter
    audio_store: AudioStore
    openai: OpenAIAdapter
    history: HistoryService
    stats: StatsService
    settings_service: SettingsService
    profiles: ProfileService
    continuity: ContinuityService
    renditions: RenditionService
    transcription: TranscriptionService
    devices: DeviceService
    releases: ReleaseService

    @property
    def version(self) -> str:
        return __version__


def build_container(settings: AppSettings, paths: AppPaths) -> Container:
    engine = make_engine(paths.database)
    session_factory = make_session_factory(engine)
    secrets = SecretsAdapter(settings)
    audio_store = AudioStore(
        paths.audio_dir, settings.max_upload_bytes, settings.allowed_content_types
    )
    openai = OpenAIAdapter(settings.openai_base_url, settings.openai_timeout_s)
    settings_service = SettingsService(session_factory, settings)
    profiles = ProfileService(session_factory, settings)
    history = HistoryService(session_factory, settings, audio_store)
    return Container(
        settings=settings,
        paths=paths,
        engine=engine,
        session_factory=session_factory,
        secrets=secrets,
        audio_store=audio_store,
        openai=openai,
        history=history,
        stats=StatsService(session_factory, settings),
        settings_service=settings_service,
        profiles=profiles,
        continuity=ContinuityService(session_factory),
        renditions=RenditionService(
            session_factory, settings, openai, secrets, history, profiles, settings_service
        ),
        transcription=TranscriptionService(
            session_factory, settings, audio_store, secrets, profiles
        ),
        devices=DeviceService(session_factory),
        releases=ReleaseService(settings),
    )


def get_container(request: Request) -> Container:
    return request.app.state.container


def get_app_settings(request: Request) -> AppSettings:
    return request.app.state.container.settings


def get_manager(request: Request) -> JobManager:
    return request.app.state.manager


def device_claim(
    x_device_id: Annotated[str | None, Header(alias="X-Device-Id")] = None,
    x_device_name: Annotated[str | None, Header(alias="X-Device-Name")] = None,
    x_device_platform: Annotated[str | None, Header(alias="X-Device-Platform")] = None,
    x_client_version: Annotated[str | None, Header(alias="X-Client-Version")] = None,
) -> DeviceClaim | None:
    """O aparelho declarado pelo cliente; ``None`` sem um id aceitavel.

    Os nomes levam o prefixo ``x_`` porque um parâmetro chamado ``device_id``
    colidiria com ``{device_id}`` das rotas de aparelhos dentro das dependências.
    """
    return parse_claim(x_device_id, x_device_name, x_device_platform, x_client_version)


async def require_token(
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
    claim: Annotated[DeviceClaim | None, Depends(device_claim)] = None,
) -> None:
    """Aceita ``Authorization: Bearer`` ou o cookie de mesma origem do app web."""
    expected = request.app.state.api_token
    provided = bearer_token(authorization) or request.cookies.get(TOKEN_COOKIE)
    if not token_matches(provided, expected):
        raise UnauthorizedError("Token de acesso ausente ou inválido.")

    request.app.state.container.devices.touch(claim)


ContainerDep = Annotated[Container, Depends(get_container)]
ManagerDep = Annotated[JobManager, Depends(get_manager)]
DeviceDep = Annotated[DeviceClaim | None, Depends(device_claim)]
