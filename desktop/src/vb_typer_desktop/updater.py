"""Troca do AppImage em execução por uma versão nova.

Regras que não se negociam:

- **Só** atualiza quem roda como AppImage (``$APPIMAGE``). Rodando do
  repositório ou de um ``.deb``, o cliente orienta a atualizar pelo caminho
  certo em vez de substituir arquivo alheio.
- **Sempre** confere o sha256 do manifesto antes de trocar. Sem checksum
  publicado, a atualização é recusada.
- A troca é por *rename*: o arquivo em execução não pode ser sobrescrito
  (``ETXTBSY``) e o binário antigo fica como ``.bak``.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from pathlib import Path

from vb_typer_desktop.updates import UpdateInfo

CHUNK = 256 * 1024


class UpdateError(RuntimeError):
    """Falha esperada na atualização; a mensagem é segura para o usuário."""


def appimage_path() -> Path | None:
    """Caminho do AppImage em execução, ou ``None`` quando não é um AppImage."""
    value = os.environ.get("APPIMAGE") or ""
    if not value:
        return None
    path = Path(value)
    return path if path.is_file() else None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prepare(info: UpdateInfo, api, target_dir: Path | None = None) -> Path:
    """Baixa e confere o binário novo; devolve o arquivo pronto para a troca."""
    if not info.sha256:
        raise UpdateError("A release não publicou o checksum; atualização recusada.")
    destination = appimage_path()
    if destination is None:
        raise UpdateError(
            "Este cliente não roda como AppImage; atualize pelo repositório ou pelo pacote."
        )

    base = target_dir or destination.parent
    base.mkdir(parents=True, exist_ok=True)
    download = base / f".{destination.name}.{info.version}.download"

    try:
        api.download_asset("/api/v1/releases/download/appimage", download)
    except Exception as exc:  # noqa: BLE001 - erro de rede vira mensagem curta
        download.unlink(missing_ok=True)
        raise UpdateError(f"Não foi possível baixar a atualização: {exc}") from exc

    actual = sha256_file(download)
    if actual != info.sha256:
        download.unlink(missing_ok=True)
        raise UpdateError("O arquivo baixado não confere com o checksum publicado.")
    download.chmod(0o755)
    return download


def install(prepared: Path, target: Path | None = None) -> Path:
    """Troca o AppImage pelo arquivo conferido, guardando o anterior como ``.bak``."""
    destination = target or appimage_path()
    if destination is None:
        raise UpdateError("AppImage em execução não encontrado.")
    backup = destination.with_name(f"{destination.name}.bak")
    try:
        shutil.copy2(destination, backup)
        os.replace(prepared, destination)
    except OSError as exc:
        prepared.unlink(missing_ok=True)
        raise UpdateError(f"Não foi possível trocar o AppImage: {exc}") from exc
    return destination


def apply(info: UpdateInfo, api, target_dir: Path | None = None) -> Path:
    """Baixa, confere e troca. Quem chama reinicia o processo depois."""
    prepared = prepare(info, api, target_dir=target_dir)
    return install(prepared)
