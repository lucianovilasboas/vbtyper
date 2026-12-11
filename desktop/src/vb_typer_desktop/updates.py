"""Nova versão do cliente: o que perguntar e como comparar.

A consulta vai para a **API** (que já é acessível pelo token), nunca para o
GitHub direto: o backend cacheia o manifesto e os clientes não precisam de
credencial extra nem de acesso a outro domínio.
"""

from __future__ import annotations

from dataclasses import dataclass

from vb_typer_desktop import __version__

CHECK_INTERVAL_S = 6 * 3600


@dataclass(frozen=True)
class UpdateInfo:
    version: str
    appimage_url: str | None
    sha256: str | None
    notes_url: str = ""


def version_tuple(value: str) -> tuple[int, ...]:
    core = (value or "").strip().lstrip("vV")
    parts: list[int] = []
    for chunk in core.split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def is_newer(candidate: str, current: str = __version__) -> bool:
    left, right = version_tuple(candidate), version_tuple(current)
    size = max(len(left), len(right))
    return left + (0,) * (size - len(left)) > right + (0,) * (size - len(right))


def parse(payload: dict) -> UpdateInfo | None:
    """``UpdateInfo`` quando a release publicada for mais nova que este cliente."""
    latest = (payload or {}).get("latest") or {}
    version = str(latest.get("version") or "")
    if not version or not is_newer(version):
        return None
    assets = latest.get("assets") or {}
    appimage = ((assets.get("linux_x86_64") or {}).get("appimage")) or {}
    return UpdateInfo(
        version=version,
        appimage_url=str(appimage.get("url") or "") or None,
        sha256=str(appimage.get("sha256") or "") or None,
        notes_url=str(latest.get("notes_url") or ""),
    )


def check(api) -> UpdateInfo | None:
    """Consulta a API; qualquer falha vira ``None`` (sem aviso, sem erro na tela)."""
    try:
        return parse(api.latest_release())
    except Exception:  # noqa: BLE001 - checar versão nunca atrapalha o ditado
        return None
