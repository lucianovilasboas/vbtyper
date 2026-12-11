"""Identidade deste aparelho, em ``~/.config/vb-typer/device.json``.

O ``id`` nasce uma vez e nunca muda: é ele que separa o histórico desta máquina
dos ditados dos outros computadores na central. O nome pode ser trocado na
interface; aqui ele nasce do hostname.

O cabeçalho HTTP só aceita ASCII, então o nome é transliterado (``João`` ->
``Joao``). A renomeação pela web aceita acentos.
"""

from __future__ import annotations

import json
import os
import platform
import socket
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path

DEVICE_FILENAME = "device.json"


@dataclass(frozen=True)
class DeviceIdentity:
    id: str
    name: str
    platform: str

    def headers(self) -> dict[str, str]:
        return {
            "X-Device-Id": self.id,
            "X-Device-Name": self.name,
            "X-Device-Platform": self.platform,
        }


def _config_home() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "vb-typer"


def device_file() -> Path:
    return _config_home() / DEVICE_FILENAME


def platform_name() -> str:
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith(("win", "cygwin", "msys")):
        return "windows"
    return platform.system().lower()[:20] or "desconhecido"


def ascii_name(value: str) -> str:
    """Transliteração para cabeçalho HTTP; remove o que não couber em ASCII."""
    import unicodedata

    decomposed = unicodedata.normalize("NFKD", value or "")
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    text = " ".join(stripped.encode("ascii", "ignore").decode("ascii").split())
    return text[:80]


def default_name() -> str:
    try:
        host = socket.gethostname()
    except OSError:
        host = ""
    return ascii_name(host) or platform_name()


def _identity_from(data: dict) -> DeviceIdentity | None:
    device_id = str(data.get("id") or "").strip()
    if not device_id:
        return None
    return DeviceIdentity(
        id=device_id,
        name=str(data.get("name") or "") or default_name(),
        platform=str(data.get("platform") or "") or platform_name(),
    )


def load_device() -> DeviceIdentity | None:
    """Lê a identidade existente; nunca cria arquivo (seguro em testes)."""
    path = device_file()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    return _identity_from(data)


def ensure_device() -> DeviceIdentity:
    """Devolve a identidade, criando o arquivo (0600) na primeira vez."""
    existing = load_device()
    if existing is not None:
        return existing

    identity = DeviceIdentity(
        id=uuid.uuid4().hex,
        name=default_name(),
        platform=platform_name(),
    )
    path = device_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {"id": identity.id, "name": identity.name, "platform": identity.platform},
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        os.chmod(path, 0o600)
    except OSError:
        # Sem disco gravável ainda dá para ditar: a origem fica só em memória.
        return identity
    return identity
