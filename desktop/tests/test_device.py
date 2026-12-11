"""Identidade do aparelho: criada uma vez e enviada em toda chamada à API."""

from __future__ import annotations

import httpx
import respx

from vb_typer_desktop import __version__, api, device

BASE = "http://127.0.0.1:8765"


def test_ensure_device_creates_a_private_file_with_a_stable_id():
    first = device.ensure_device()
    second = device.ensure_device()

    assert first.id == second.id
    path = device.device_file()
    assert path.is_file()
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    assert len(first.id) >= 8


def test_loading_never_creates_the_file():
    assert device.load_device() is None
    assert not device.device_file().exists()


def test_header_name_is_transliterated_to_ascii():
    assert device.ascii_name("João · Pixel") == "Joao Pixel"


def test_default_name_is_never_empty():
    assert device.default_name()


@respx.mock
def test_client_sends_the_device_headers():
    route = respx.get(f"{BASE}/api/v1/settings").mock(
        return_value=httpx.Response(200, json={"version": "x"})
    )
    identity = device.ensure_device()

    api.ApiClient(token="t").settings()

    headers = route.calls[0].request.headers
    assert headers["x-device-id"] == identity.id
    assert headers["x-device-name"] == identity.name
    assert headers["x-device-platform"] == identity.platform
    assert headers["x-client-version"] == __version__


@respx.mock
def test_client_without_an_identity_sends_no_device_headers():
    """Quem não tem arquivo continua funcionando: só fica sem origem."""
    route = respx.get(f"{BASE}/api/v1/settings").mock(
        return_value=httpx.Response(200, json={"version": "x"})
    )

    api.ApiClient(token="t").settings()

    headers = route.calls[0].request.headers
    assert "x-device-id" not in headers
    assert headers["authorization"] == "Bearer t"
