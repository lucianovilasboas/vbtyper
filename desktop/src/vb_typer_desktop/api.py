"""Cliente HTTP da API REST local do VB Typer."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import httpx

from vb_typer_desktop import __version__
from vb_typer_desktop.device import DeviceIdentity, load_device

DEFAULT_BASE_URL = "http://127.0.0.1:8765"
TOKEN_ENV_VAR = "VB_TYPER_API_TOKEN"
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "canceled"})


class ApiError(RuntimeError):
    """Falha de comunicação com a API ou erro de domínio devolvido por ela.

    ``code`` traz o código do envelope (``invalid_model``, ``audio_too_large``…)
    quando a API manda um; é o que permite reagir a um caso específico — como
    cair para o modelo do servidor quando o cliente pede um modelo recusado.
    """

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code


def token_file() -> Path:
    """Caminho do token gravado pelo backend (arquivo 0600)."""
    base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "vb-typer" / "api-token"


def load_token() -> str | None:
    """Token da API; a variável de ambiente tem precedência sobre o arquivo."""
    override = os.environ.get(TOKEN_ENV_VAR, "").strip()
    if override:
        return override
    try:
        value = token_file().read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


@dataclass(frozen=True)
class Job:
    """Estado de um job de transcrição segundo a API."""

    id: str
    status: str
    error: str | None = None
    transcription_id: int | None = None
    text: str = ""
    # Sub-fase do job: "transcribing" ou "rendering" (segunda chamada do perfil).
    phase: str = ""
    # Como o texto foi entregue; o cliente aplica o guard do destino.
    delivery: str = "text"
    tools: tuple[str, ...] = ()

    @property
    def finished(self) -> bool:
        return self.status in TERMINAL_STATUSES


def parse_job(payload: dict) -> Job:
    result = payload.get("result") or {}
    tools = result.get("tools")
    return Job(
        id=str(payload.get("id", "")),
        status=str(payload.get("status", "")),
        error=payload.get("error"),
        transcription_id=payload.get("transcription_id"),
        text=str(result.get("text") or ""),
        phase=str(payload.get("phase") or ""),
        delivery=str(result.get("delivery") or "text"),
        tools=tuple(str(item) for item in tools if isinstance(item, str))
        if isinstance(tools, list)
        else (),
    )


def error_message(response: httpx.Response) -> str:
    """Extrai a mensagem do envelope de erro da API, quando existir."""
    return error_details(response)[0]


def error_details(response: httpx.Response) -> tuple[str, str]:
    """Mensagem e código do envelope de erro (``("", "")`` quando não há)."""
    try:
        payload = response.json()
    except ValueError:
        return f"A API respondeu HTTP {response.status_code}.", ""
    if isinstance(payload, dict):
        envelope = payload.get("error")
        if isinstance(envelope, dict) and envelope.get("message"):
            return str(envelope["message"]), str(envelope.get("code") or "")
        if payload.get("detail"):
            return str(payload["detail"]), ""
    return f"A API respondeu HTTP {response.status_code}.", ""


class ApiClient:
    """Acesso à API local; o token nunca é logado nem devolvido ao chamador."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        token: str | None = None,
        timeout: float = 30.0,
        client: httpx.Client | None = None,
        device: DeviceIdentity | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._token = load_token() if token is None else token
        # Sem `device` explícito vale o arquivo do aparelho, se existir: ler é
        # seguro em teste (nenhum arquivo é criado aqui).
        self._device = device if device is not None else load_device()
        self._client = client or httpx.Client(timeout=timeout)

    @property
    def client(self) -> httpx.Client:
        return self._client

    def close(self) -> None:
        self._client.close()

    def _headers(self) -> dict[str, str]:
        if not self._token:
            return {}
        headers = {"Authorization": f"Bearer {self._token}"}
        if self._device is not None:
            headers.update(self._device.headers())
            headers["X-Client-Version"] = __version__
        return headers

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        url = f"{self.base_url}{path}"
        try:
            response = self._client.request(method, url, headers=self._headers(), **kwargs)
        except httpx.HTTPError as exc:
            raise ApiError(f"Não foi possível falar com a API do VB Typer: {exc}") from exc
        if response.status_code >= 400:
            message, code = error_details(response)
            raise ApiError(message, code)
        return response

    def ready(self) -> dict:
        """Estado de prontidão; nunca devolve segredos."""
        return self._request("GET", "/api/v1/ready").json()

    def settings(self) -> dict:
        return self._request("GET", "/api/v1/settings").json()

    def latest_release(self) -> dict:
        """Versão publicada do cliente (o backend consulta e cacheia)."""
        return self._request("GET", "/api/v1/releases/latest").json()

    def download_asset(self, path: str, target: Path) -> None:
        """Baixa um artefato da release (o backend redireciona para o arquivo)."""
        url = f"{self.base_url}{path}"
        try:
            with self._client.stream(
                "GET",
                url,
                headers=self._headers(),
                follow_redirects=True,
                timeout=180.0,
            ) as response:
                if response.status_code >= 400:
                    raise ApiError(f"A API respondeu HTTP {response.status_code} ao baixar.")
                with target.open("wb") as handle:
                    for chunk in response.iter_bytes(256 * 1024):
                        handle.write(chunk)
        except httpx.HTTPError as exc:
            raise ApiError(f"Não foi possível baixar o arquivo: {exc}") from exc

    def create_job(
        self,
        data: bytes,
        filename: str,
        content_type: str,
        model: str | None = None,
        language: str | None = None,
        mode: str | None = None,
        profile: str | None = None,
        duration_s: float | None = None,
    ) -> Job:
        """Envia o áudio e recebe ``202`` com o job aceito.

        ``duration_s`` importa para o Opus/WebM, que não trazem a duração no
        cabeçalho: sem ela o histórico perde o dado e a estimativa de custo.
        """
        fields: dict = {
            key: value
            for key, value in (
                ("model", model),
                ("language", language),
                ("mode", mode),
                ("profile", profile),
            )
            if value
        }
        if duration_s is not None and duration_s > 0:
            fields["duration_s"] = f"{duration_s:.3f}"
        response = self._request(
            "POST",
            "/api/v1/transcription-jobs",
            files={"file": (filename, data, content_type)},
            data=fields,
        )
        return parse_job(response.json())

    def get_job(self, job_id: str) -> Job:
        return parse_job(self._request("GET", f"/api/v1/transcription-jobs/{job_id}").json())

    def cancel_job(self, job_id: str) -> Job:
        """Cancela o job; cobrança já enviada ao provedor não é estornada."""
        return parse_job(self._request("DELETE", f"/api/v1/transcription-jobs/{job_id}").json())

    def mark_inserted(
        self, transcription_id: int, inserted: bool, insert_ms: int | None = None
    ) -> None:
        payload: dict = {"inserted": inserted}
        if insert_ms is not None:
            payload["insert_ms"] = insert_ms
        self._request("PATCH", f"/api/v1/transcriptions/{transcription_id}", json=payload)

    def patch_settings(self, changes: dict) -> dict:
        """Altera configurações no backend (a bandeja usa para trocar o perfil)."""
        return self._request("PATCH", "/api/v1/settings", json=changes).json()

    def settings_or_empty(self) -> dict:
        """Configurações do backend; vazio quando ele não responde.

        Uma falha nunca impede o ditado: o daemon mantém o que já estava em uso.
        """
        try:
            return self.settings()
        except ApiError:
            return {}

    def list_profiles(self) -> list[dict]:
        """Perfis de texto disponíveis (slug e nome), na ordem da API.

        Alimenta o menu da bandeja. Uma falha devolve lista vazia: o ditado
        segue com o perfil que já estava em uso.
        """
        try:
            payload = self._request("GET", "/api/v1/profiles").json()
        except (ApiError, ValueError):
            return []
        if not isinstance(payload, list):
            return []
        return [
            {"slug": str(item.get("slug") or ""), "name": str(item.get("name") or "")}
            for item in payload
            if isinstance(item, dict) and item.get("slug")
        ]
