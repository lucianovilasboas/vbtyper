#!/usr/bin/env python3
"""Gera ``dist/latest.json``: o manifesto que os clientes leem para atualizar.

Sem manifesto, cada cliente teria de adivinhar nome de arquivo, plataforma e
checksum. Com ele, o backend só repassa o que está aqui — e o cliente baixa e
confere a integridade antes de trocar o binário.

Uso:
    ./scripts/build-manifest.py --version 0.23.0 [--tag v0.23.0]
                                [--repo lucianovilasboas/vbtyper] [--dist dist]
"""

from __future__ import annotations

import argparse
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

# Ordem importa: a primeira regra que casar define o papel do arquivo.
ASSET_RULES = (
    (".AppImage", "appimage"),
    (".deb", "deb"),
    (".exe", "installer"),
    (".msi", "installer"),
    (".dmg", "installer"),
)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _role(name: str) -> str | None:
    for suffix, role in ASSET_RULES:
        if name.endswith(suffix):
            return role
    return None


def _platform(name: str) -> str | None:
    lowered = name.lower()
    if "x86_64" in lowered or "amd64" in lowered or ".deb" in lowered:
        return "linux_x86_64"
    if "arm64" in lowered or "aarch64" in lowered:
        return "linux_arm64"
    if ".exe" in lowered or ".msi" in lowered:
        return "windows_x86_64"
    return None


def build(dist: Path, version: str, tag: str, repo: str) -> dict:
    base = f"https://github.com/{repo}/releases/download/{tag}"
    assets: dict[str, dict] = {}

    for path in sorted(dist.iterdir()):
        if not path.is_file():
            continue
        name = path.name
        if name == "latest.json":
            continue
        if name == "sha256sums.txt":
            assets["sha256sums"] = {
                "name": name,
                "url": f"{base}/{name}",
                "sha256": _sha256(path),
                "bytes": path.stat().st_size,
            }
            continue
        role = _role(name)
        platform = _platform(name)
        if role is None or platform is None:
            continue
        assets.setdefault(platform, {})[role] = {
            "name": name,
            "url": f"{base}/{name}",
            "sha256": _sha256(path),
            "bytes": path.stat().st_size,
        }

    return {
        "version": version,
        "tag": tag,
        "published_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "notes_url": f"https://github.com/{repo}/releases/tag/{tag}",
        "assets": assets,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Gera o manifesto de atualização.")
    parser.add_argument("--version", required=True)
    parser.add_argument("--tag", default=None, help="padrão: v<version>")
    parser.add_argument("--repo", default="lucianovilasboas/vbtyper")
    parser.add_argument("--dist", default="dist")
    args = parser.parse_args()

    dist = Path(args.dist)
    if not dist.is_dir():
        raise SystemExit(f"diretório não encontrado: {dist}")
    tag = args.tag or f"v{args.version}"
    manifest = build(dist, args.version, tag, args.repo)
    if not manifest["assets"]:
        raise SystemExit(f"nenhum artefato reconhecido em {dist}")
    target = dist / "latest.json"
    target.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"manifesto: {target}")
    print(json.dumps(manifest["assets"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
