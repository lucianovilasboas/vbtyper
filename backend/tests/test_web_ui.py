"""Interface web servida pelo backend, na mesma origem."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from asgi_lifespan import LifespanManager

from tests.conftest import TEST_TOKEN
from vb_typer.core.config import AppSettings
from vb_typer.core.security import TOKEN_COOKIE
from vb_typer.main import create_app


@pytest.fixture
def web_dir(tmp_path):
    root = tmp_path / "web"
    (root / "static").mkdir(parents=True)
    (root / "index.html").write_text("<!doctype html><title>VB Typer</title>", encoding="utf-8")
    (root / "static" / "app.js").write_text("console.log('ok')", encoding="utf-8")
    (root / "static" / "sw.js").write_text(
        "self.addEventListener('fetch', () => {});", encoding="utf-8"
    )
    (root / "static" / "manifest.webmanifest").write_text(
        '{"name": "VB Typer", "start_url": "/"}', encoding="utf-8"
    )
    return root


@pytest.fixture
def web_settings(tmp_path, monkeypatch, web_dir) -> AppSettings:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return AppSettings(
        config_dir=tmp_path / "cfg",
        data_dir=tmp_path / "data",
        api_token=TEST_TOKEN,
        allowed_hosts=("testserver", "127.0.0.1", "localhost"),
        worker_concurrency=1,
        log_level="WARNING",
        web_dir=web_dir,
    )


@pytest_asyncio.fixture
async def web_client(web_settings):
    application = create_app(web_settings)
    async with LifespanManager(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield client


async def test_root_serves_html_and_sets_httponly_cookie(web_client):
    response = await web_client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "VB Typer" in response.text
    cookie = response.headers["set-cookie"].lower()
    assert TOKEN_COOKIE in cookie
    assert "httponly" in cookie
    assert "samesite=strict" in cookie
    assert "secure" not in cookie


async def test_secure_cookie_when_configured(web_settings):
    """Atrás de TLS (Traefik), o cookie de sessão ganha o atributo Secure."""
    settings = web_settings.model_copy(update={"cookie_secure": True})
    application = create_app(settings)
    async with LifespanManager(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as client:
            response = await client.get("/")
    assert "secure" in response.headers["set-cookie"].lower()


async def test_static_assets_are_served(web_client):
    response = await web_client.get("/static/app.js")
    assert response.status_code == 200
    assert "console.log" in response.text


async def test_cookie_authenticates_api_requests(web_client):
    await web_client.get("/")  # estabelece o cookie no cliente
    response = await web_client.get("/api/v1/settings")
    assert response.status_code == 200
    assert response.json()["model"]


async def test_api_still_requires_credentials_without_cookie(web_client):
    response = await web_client.get("/api/v1/settings")
    assert response.status_code == 401


async def test_service_worker_is_served_from_the_root(web_client):
    """O worker mora em /sw.js para controlar a origem inteira (não só /static)."""
    response = await web_client.get("/sw.js")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/javascript")
    assert "no-cache" in response.headers["cache-control"]
    assert "addEventListener" in response.text


async def test_manifest_is_served_with_the_right_type(web_client):
    response = await web_client.get("/manifest.webmanifest")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/manifest+json")
    assert response.json()["name"] == "VB Typer"


async def test_real_brand_intro_shell_is_served(web_settings):
    """Exercise real assets through the backend, not the browser's preview server."""
    root = Path(__file__).resolve().parents[2] / "web"
    application = create_app(web_settings.model_copy(update={"web_dir": root}))
    async with LifespanManager(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            response = await client.get("/")
            assert response.status_code == 200
            assert '<script type="module" src="/static/brand-intro.js">' in response.text
            assert '<link rel="stylesheet" href="/static/brand-intro.css">' in response.text
            for name in ("brand-intro.js", "brand-intro.css", "icon-maskable-512.png"):
                asset = await client.get(f"/static/{name}")
                assert asset.status_code == 200
                assert asset.content == (root / "static" / name).read_bytes()
            worker = await client.get("/sw.js")
            assert '"vb-typer-v2-brand-intro"' in worker.text
            assert "/static/brand-intro.js" in worker.text


async def test_shell_ships_the_update_and_devices_sections(web_settings):
    """A faixa de atualização e a aba de aparelhos fazem parte do HTML servido."""
    root = Path(__file__).resolve().parents[2] / "web"
    application = create_app(web_settings.model_copy(update={"web_dir": root}))
    async with LifespanManager(application):
        transport = httpx.ASGITransport(app=application)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            html = (await client.get("/")).text

    assert 'id="update-banner"' in html
    assert 'id="update-dismiss"' in html
    assert 'id="about-update"' in html
    assert "/api/v1/releases/download/appimage" in html
    assert "/api/v1/releases/download/deb" in html
    assert 'data-section="s-devices"' in html
