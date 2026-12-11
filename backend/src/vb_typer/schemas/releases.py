"""Esquemas da release mais recente e dos links de download."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class LatestRelease(BaseModel):
    """O que a web e o cliente precisam para avisar de uma versão nova."""

    server_version: str
    # Maior ``client_version`` já vista entre os aparelhos ("" quando nenhuma).
    seen_client_version: str = ""
    latest: dict[str, Any] | None = None
    error: str | None = None
