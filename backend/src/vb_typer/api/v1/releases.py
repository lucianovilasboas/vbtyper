"""Versão publicada e links estáveis de download."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query
from fastapi.responses import RedirectResponse

from vb_typer.api.deps import ContainerDep
from vb_typer.domain.errors import NotFoundError
from vb_typer.schemas.releases import LatestRelease

router = APIRouter(prefix="/releases", tags=["atualizações"])

AssetKind = Literal["appimage", "deb", "sha256sums"]


@router.get("/latest", response_model=LatestRelease)
def latest_release(container: ContainerDep) -> LatestRelease:
    payload, error = container.releases.latest()
    return LatestRelease(
        server_version=container.version,
        seen_client_version=container.devices.max_client_version(),
        latest=payload,
        error=error,
    )


@router.get("/download/{kind}", status_code=307)
def download(
    kind: AssetKind,
    container: ContainerDep,
    platform: Annotated[str, Query(description="Plataforma do artefato.")] = "linux_x86_64",
) -> RedirectResponse:
    """Redireciona para o arquivo da release atual (link estável, sem versão)."""
    asset = container.releases.asset(kind, platform)
    if asset is None or not asset.get("url"):
        raise NotFoundError("Este arquivo não está disponível na última versão.")
    return RedirectResponse(str(asset["url"]), status_code=307)
