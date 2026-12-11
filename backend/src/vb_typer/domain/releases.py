"""Manifesto de release: leitura, normalização e comparação de versões.

Duas origens chegam ao mesmo formato:

- ``latest.json`` publicado pelo workflow (preferido: já traz sha256 de tudo);
- a API do GitHub (fallback para releases antigas, sem manifesto), enriquecida
  com o ``sha256sums.txt`` da própria release.

Nada aqui acessa a rede: funções puras, testáveis.
"""

from __future__ import annotations

from typing import Any

ASSET_RULES = (
    (".AppImage", "appimage"),
    (".deb", "deb"),
    (".exe", "installer"),
    (".msi", "installer"),
    (".dmg", "installer"),
)


def version_tuple(value: str) -> tuple[int, ...]:
    """``"v0.23.1"`` -> ``(0, 23, 1)``; partes não numéricas viram zero."""
    core = (value or "").strip().lstrip("vV")
    parts: list[int] = []
    for chunk in core.split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def is_newer(candidate: str, current: str) -> bool:
    """A ``candidate`` é mais nova que ``current``?"""
    left, right = version_tuple(candidate), version_tuple(current)
    size = max(len(left), len(right))
    return left + (0,) * (size - len(left)) > right + (0,) * (size - len(right))


def classify_asset(name: str) -> tuple[str, str] | None:
    """``(plataforma, papel)`` de um arquivo da release, ou ``None``."""
    role = None
    for suffix, candidate in ASSET_RULES:
        if name.endswith(suffix):
            role = candidate
            break
    if role is None:
        return None

    lowered = name.lower()
    if name.endswith((".exe", ".msi")):
        return "windows_x86_64", role
    if name.endswith(".dmg"):
        return ("macos_arm64" if "arm64" in lowered else "macos_x86_64"), role
    if ".deb" in lowered:
        return ("linux_arm64" if "arm64" in lowered else "linux_x86_64"), role
    if "arm64" in lowered or "aarch64" in lowered:
        return "linux_arm64", role
    return "linux_x86_64", role


def parse_sums(text: str) -> dict[str, str]:
    """Lê ``sha256sums.txt`` (``<hash>  <nome>``) para nome -> hash."""
    sums: dict[str, str] = {}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 64:
            name = parts[-1].lstrip("*")
            sums[name.rsplit("/", 1)[-1]] = parts[0].lower()
    return sums


def _clean_asset(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    name = str(raw.get("name") or "").strip()
    url = str(raw.get("url") or "").strip()
    if not name or not url:
        return None
    sha = str(raw.get("sha256") or "").strip().lower() or None
    size = raw.get("bytes")
    return {
        "name": name,
        "url": url,
        "sha256": sha,
        "bytes": int(size) if isinstance(size, int) else None,
    }


def normalize_manifest(data: Any) -> dict | None:
    """Valida o ``latest.json``; devolve ``None`` quando não serve."""
    if not isinstance(data, dict):
        return None
    version = str(data.get("version") or "").strip().lstrip("vV")
    assets = data.get("assets")
    if not version or not isinstance(assets, dict) or not assets:
        return None

    normalized: dict[str, Any] = {}
    for platform, roles in assets.items():
        if not isinstance(roles, dict):
            continue
        clean_roles = {}
        for role, asset in roles.items():
            cleaned = _clean_asset(asset)
            if cleaned:
                clean_roles[role] = cleaned
        if clean_roles:
            normalized[platform] = clean_roles

    sums = _clean_asset(assets.get("sha256sums"))
    if sums:
        normalized["sha256sums"] = sums
    if not normalized:
        return None

    return {
        "version": version,
        "tag": str(data.get("tag") or f"v{version}"),
        "published_at": str(data.get("published_at") or ""),
        "notes_url": str(data.get("notes_url") or ""),
        "assets": normalized,
    }


def normalize_github_release(data: Any, sums: dict[str, str] | None = None) -> dict | None:
    """Converte a resposta de ``/repos/.../releases/latest`` no mesmo formato."""
    if not isinstance(data, dict):
        return None
    tag = str(data.get("tag_name") or "").strip()
    version = tag.lstrip("vV")
    if not version:
        return None

    hashes = sums or {}
    assets: dict[str, dict] = {}
    sums_asset = None
    for item in data.get("assets") or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        url = str(item.get("browser_download_url") or "")
        if not name or not url:
            continue
        if name == "sha256sums.txt":
            sums_asset = {"name": name, "url": url, "sha256": hashes.get(name), "bytes": None}
            continue
        classified = classify_asset(name)
        if classified is None:
            continue
        platform, role = classified
        assets.setdefault(platform, {})[role] = {
            "name": name,
            "url": url,
            "sha256": hashes.get(name),
            "bytes": int(item.get("size") or 0) or None,
        }

    if not assets:
        return None
    if sums_asset:
        assets["sha256sums"] = sums_asset

    return {
        "version": version,
        "tag": tag,
        "published_at": str(data.get("published_at") or ""),
        "notes_url": str(data.get("html_url") or ""),
        "assets": assets,
    }
