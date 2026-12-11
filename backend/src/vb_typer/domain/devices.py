"""Identidade do aparelho que usa a API.

O ``device_id`` é declarado pelo cliente (uuid persistido na instalação) e é
apenas um rótulo: com um token único, ele não prova nada sobre quem chamou. Serve
para separar o histórico por máquina, não como fronteira de segurança — essa vem
com token por dispositivo, quando o app for multiusuário.

Entrada inválida nunca derruba o ditado: o campo é descartado e o registro fica
sem origem, como os anteriores a esta funcionalidade.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

DEVICE_ID_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{8,64}$")
MAX_NAME = 80
MAX_PLATFORM = 20
MAX_VERSION = 20


@dataclass(frozen=True)
class DeviceClaim:
    """O que o cliente disse sobre si em ``X-Device-*``."""

    id: str
    name: str = ""
    platform: str = ""
    version: str = ""


def ascii_text(value: str) -> str:
    """Cabeçalho HTTP só aceita ASCII: translitera o que der ("João" -> "Joao").

    O nome pode ser corrigido depois na interface, que aceita Unicode.
    """
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return stripped.encode("ascii", "ignore").decode("ascii")


def clean_label(value: str | None, limit: int) -> str:
    """Texto de exibição: sem controles, espaços colapsados e no limite da coluna."""
    if not value:
        return ""
    # Remove categorias de controle (C*) e normaliza espaços.
    text = "".join(ch for ch in value if unicodedata.category(ch)[0] != "C")
    return " ".join(text.split())[:limit].strip()


def parse_claim(
    device_id: str | None,
    name: str | None = None,
    platform: str | None = None,
    version: str | None = None,
) -> DeviceClaim | None:
    """Monta a identidade declarada; ``None`` quando o id não é aceitável."""
    candidate = (device_id or "").strip()
    if not DEVICE_ID_PATTERN.match(candidate):
        return None
    return DeviceClaim(
        id=candidate,
        name=clean_label(ascii_text(name or ""), MAX_NAME) or candidate[:12],
        platform=clean_label(ascii_text(platform or ""), MAX_PLATFORM).lower(),
        version=clean_label(ascii_text(version or ""), MAX_VERSION),
    )


def clean_device_name(value: str | None) -> str:
    """Nome escolhido pelo usuário na interface; vazio não é aceito."""
    cleaned = clean_label(value, MAX_NAME)
    if not cleaned:
        raise ValueError("O nome do aparelho não pode ficar vazio.")
    return cleaned
