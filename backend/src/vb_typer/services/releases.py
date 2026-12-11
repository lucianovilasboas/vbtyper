"""Consulta da release mais recente, com cache e fallback.

O backend é o único que fala com o GitHub: os clientes perguntam a ele. Além de
economizar requisições, isso funciona mesmo quando o cliente não alcança o
GitHub e deixa o aviso disponível para o app web (mesma origem, cookie).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from vb_typer.core.config import AppSettings
from vb_typer.core.timeutil import iso_stamp, local_stamp
from vb_typer.domain.releases import normalize_github_release, normalize_manifest, parse_sums

log = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"


class ReleaseService:
    def __init__(
        self,
        settings: AppSettings,
        client: httpx.Client | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self._client = client
        self._clock = clock
        self._cache: dict[str, Any] | None = None
        self._cache_at = 0.0
        self._error: str | None = None

    # -- URLs --------------------------------------------------------------

    def manifest_url(self) -> str:
        if self.settings.release_manifest_url:
            return self.settings.release_manifest_url
        return (
            f"https://github.com/{self.settings.release_repo}/releases/latest/download/latest.json"
        )

    def api_url(self) -> str:
        return f"{GITHUB_API}/repos/{self.settings.release_repo}/releases/latest"

    # -- leitura -----------------------------------------------------------

    @property
    def client(self) -> httpx.Client:
        if self._client is None:
            self._client = httpx.Client(timeout=self.settings.release_timeout_s)
        return self._client

    def latest(self, force: bool = False) -> tuple[dict | None, str | None]:
        """``(manifesto, erro)``; o cache é servido mesmo quando a rede falha."""
        if not self.settings.release_enabled:
            return None, None

        current = self._clock()
        if (
            not force
            and self._cache is not None
            and current - self._cache_at < self.settings.release_cache_s
        ):
            return self._cache, self._error

        try:
            payload = self._fetch()
        except Exception as exc:  # noqa: BLE001 - a rede nunca derruba a tela
            log.warning("Falha ao consultar a release: %s", exc)
            self._error = "Não foi possível consultar a última versão."
            return self._cache, self._error

        if payload is None:
            self._error = "Nenhuma release publicada ainda."
            return self._cache, self._error

        payload["checked_at"] = iso_stamp(local_stamp())
        self._cache = payload
        self._cache_at = current
        self._error = None
        return self._cache, None

    def _fetch(self) -> dict | None:
        response = self.client.get(self.manifest_url(), follow_redirects=True)
        if response.status_code == 200:
            manifest = normalize_manifest(response.json())
            if manifest is not None:
                manifest["source"] = "manifest"
                return manifest

        # Release antiga (sem latest.json) ou manifesto inválido: API do GitHub.
        release = self.client.get(
            self.api_url(),
            headers={"Accept": "application/vnd.github+json"},
            follow_redirects=True,
        )
        if release.status_code != 200:
            return None
        data = release.json()
        sums = self._fetch_sums(data)
        normalized = normalize_github_release(data, sums)
        if normalized is not None:
            normalized["source"] = "github"
        return normalized

    def _fetch_sums(self, release: dict) -> dict[str, str]:
        for asset in release.get("assets") or []:
            if isinstance(asset, dict) and asset.get("name") == "sha256sums.txt":
                url = str(asset.get("browser_download_url") or "")
                if not url:
                    return {}
                try:
                    response = self.client.get(url, follow_redirects=True)
                except httpx.HTTPError:
                    return {}
                if response.status_code == 200:
                    return parse_sums(response.text)
        return {}

    # -- utilidades --------------------------------------------------------

    def asset(self, kind: str, platform: str = "linux_x86_64") -> dict | None:
        """Artefato da release atual: ``kind`` é appimage, deb ou sha256sums."""
        payload, _ = self.latest()
        if payload is None:
            return None
        assets = payload.get("assets") or {}
        if kind == "sha256sums":
            return assets.get("sha256sums")
        return (assets.get(platform) or {}).get(kind)
