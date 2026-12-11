"""Atualização do cliente: comparação, download conferido e troca do AppImage."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from fakes import FakeApi, FakePlatform
from vb_typer_desktop import updater, updates
from vb_typer_desktop.daemon import Daemon

RELEASE = {
    "version": "9.9.9",
    "notes_url": "https://example.test/notes",
    "assets": {
        "linux_x86_64": {
            "appimage": {
                "name": "VB-Typer-9.9.9-x86_64.AppImage",
                "url": "https://example.test/appimage",
                "sha256": "a" * 64,
                "bytes": 4,
            }
        }
    },
}


def build(**kwargs):
    notifications: list[tuple[str, str, str]] = []

    def notify(title: str, message: str, urgency: str = "normal") -> None:
        notifications.append((title, message, urgency))

    api = kwargs.pop("api", None) or FakeApi()
    agent = Daemon(api=api, platform=FakePlatform(), notify_fn=notify, poll_interval=0.0, **kwargs)
    return agent, notifications


class DownloadApi(FakeApi):
    """Dublê que grava um conteúdo conhecido no destino do download."""

    def __init__(self, content: bytes) -> None:
        super().__init__()
        self.content = content

    def download_asset(self, path: str, target: Path) -> None:
        Path(target).write_bytes(self.content)


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# ------------------------------------------------------------------ comparação


def test_newer_version_is_detected():
    assert updates.is_newer("0.23.0", "0.22.9")
    assert not updates.is_newer("0.22.0", "0.22.0")
    assert not updates.is_newer("0.21.0", "0.22.0")
    assert not updates.is_newer("", "0.22.0")


def test_parse_returns_none_when_already_current():
    payload = {"latest": {**RELEASE, "version": "0.0.1"}}
    assert updates.parse(payload) is None
    assert updates.parse({"latest": None}) is None


def test_parse_reads_the_appimage_asset():
    info = updates.parse({"latest": RELEASE})

    assert info is not None
    assert info.version == "9.9.9"
    assert info.sha256 == "a" * 64
    assert info.notes_url == "https://example.test/notes"


def test_check_swallows_api_failures():
    class Broken:
        def latest_release(self):
            raise RuntimeError("sem rede")

    assert updates.check(Broken()) is None


# ---------------------------------------------------------------- o AppImage


def test_refuses_when_not_running_as_appimage(monkeypatch, tmp_path):
    monkeypatch.delenv("APPIMAGE", raising=False)
    info = updates.UpdateInfo("9.9.9", "https://example.test/appimage", "a" * 64)

    with pytest.raises(updater.UpdateError, match="AppImage"):
        updater.prepare(info, DownloadApi(b"novo"), target_dir=tmp_path)


def test_refuses_without_a_published_checksum(monkeypatch, tmp_path):
    appimage = tmp_path / "VB-Typer.AppImage"
    appimage.write_bytes(b"antigo")
    monkeypatch.setenv("APPIMAGE", str(appimage))
    info = updates.UpdateInfo("9.9.9", "https://example.test/appimage", None)

    with pytest.raises(updater.UpdateError, match="checksum"):
        updater.prepare(info, DownloadApi(b"novo"), target_dir=tmp_path)


def test_checksum_mismatch_leaves_nothing_behind(monkeypatch, tmp_path):
    appimage = tmp_path / "VB-Typer.AppImage"
    appimage.write_bytes(b"antigo")
    monkeypatch.setenv("APPIMAGE", str(appimage))
    info = updates.UpdateInfo("9.9.9", "https://example.test/appimage", "b" * 64)

    with pytest.raises(updater.UpdateError, match="checksum|confere"):
        updater.prepare(info, DownloadApi(b"novo"), target_dir=tmp_path)

    assert appimage.read_bytes() == b"antigo"
    assert not list(tmp_path.glob("*.download"))


def test_successful_update_swaps_and_keeps_a_backup(monkeypatch, tmp_path):
    appimage = tmp_path / "VB-Typer.AppImage"
    appimage.write_bytes(b"antigo")
    monkeypatch.setenv("APPIMAGE", str(appimage))
    content = b"#!binario novo"
    info = updates.UpdateInfo("9.9.9", "https://example.test/appimage", _digest(content))

    path = updater.apply(info, DownloadApi(content), target_dir=tmp_path)

    assert path == appimage
    assert appimage.read_bytes() == content
    assert appimage.stat().st_mode & 0o111  # executável
    assert (tmp_path / "VB-Typer.AppImage.bak").read_bytes() == b"antigo"


# --------------------------------------------------------------------- daemon


def test_snapshot_exposes_the_available_version():
    agent, _ = build()
    assert agent.state_snapshot()["update"] == {}

    agent.update_info = updates.UpdateInfo("9.9.9", None, None)

    assert agent.state_snapshot()["update"] == {"version": "9.9.9"}


def test_check_update_announces_once_and_never_breaks():
    api = FakeApi()
    api.release = RELEASE
    agent, notifications = build(api=api)

    agent.check_update()
    agent.check_update()

    bodies = [message for _, message, _ in notifications]
    assert any("9.9.9" in body for body in bodies)
    assert sum(1 for body in bodies if "9.9.9" in body) == 1


def test_check_update_without_a_release_stays_quiet():
    agent, notifications = build()

    agent.check_update()
    agent.check_update(announce=True)

    bodies = [message for _, message, _ in notifications]
    assert any("última versão" in body for body in bodies)


def test_apply_update_reports_errors_instead_of_crashing(monkeypatch):
    api = FakeApi()
    api.release = RELEASE
    agent, notifications = build(api=api)
    monkeypatch.delenv("APPIMAGE", raising=False)

    agent.apply_update()

    assert any(urgency == "critical" for _, _, urgency in notifications)
    assert not agent.restart_requested
