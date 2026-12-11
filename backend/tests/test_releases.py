"""Release mais recente: manifesto, fallback do GitHub, cache e downloads."""

from __future__ import annotations

import httpx

MANIFEST_URL = "https://github.com/lucianovilasboas/vbtyper/releases/latest/download/latest.json"
API_URL = "https://api.github.com/repos/lucianovilasboas/vbtyper/releases/latest"

MANIFEST = {
    "version": "0.23.0",
    "tag": "v0.23.0",
    "published_at": "2026-12-12T10:00:00Z",
    "notes_url": "https://github.com/lucianovilasboas/vbtyper/releases/tag/v0.23.0",
    "assets": {
        "linux_x86_64": {
            "appimage": {
                "name": "VB-Typer-0.23.0-x86_64.AppImage",
                "url": "https://example.test/VB-Typer-0.23.0-x86_64.AppImage",
                "sha256": "a" * 64,
                "bytes": 1234,
            },
            "deb": {
                "name": "vb-typer_0.23.0_amd64.deb",
                "url": "https://example.test/vb-typer_0.23.0_amd64.deb",
                "sha256": "b" * 64,
                "bytes": 567,
            },
        },
        "sha256sums": {
            "name": "sha256sums.txt",
            "url": "https://example.test/sha256sums.txt",
            "sha256": "c" * 64,
            "bytes": 10,
        },
    },
}

GITHUB_RELEASE = {
    "tag_name": "v0.22.0",
    "html_url": "https://github.com/lucianovilasboas/vbtyper/releases/tag/v0.22.0",
    "published_at": "2026-12-11T16:45:47Z",
    "assets": [
        {
            "name": "VB-Typer-0.22.0-x86_64.AppImage",
            "browser_download_url": "https://example.test/VB-Typer-0.22.0-x86_64.AppImage",
            "size": 100,
        },
        {
            "name": "vb-typer_0.22.0_amd64.deb",
            "browser_download_url": "https://example.test/vb-typer_0.22.0_amd64.deb",
            "size": 200,
        },
        {
            "name": "sha256sums.txt",
            "browser_download_url": "https://example.test/sha256sums.txt",
            "size": 50,
        },
    ],
}

SUMS = "d" * 64 + "  VB-Typer-0.22.0-x86_64.AppImage\n" + "e" * 64 + "  vb-typer_0.22.0_amd64.deb\n"


async def test_manifest_is_used_when_published(respx_mock, client, auth):
    respx_mock.get(MANIFEST_URL).mock(return_value=httpx.Response(200, json=MANIFEST))

    body = (await client.get("/api/v1/releases/latest", headers=auth)).json()

    assert body["latest"]["version"] == "0.23.0"
    assert body["latest"]["source"] == "manifest"
    assert body["latest"]["assets"]["linux_x86_64"]["appimage"]["sha256"] == "a" * 64
    assert body["server_version"]
    assert body["error"] is None


async def test_falls_back_to_the_github_api_without_a_manifest(respx_mock, client, auth):
    """A 0.22.0 foi publicada antes do manifesto existir."""
    respx_mock.get(MANIFEST_URL).mock(return_value=httpx.Response(404))
    respx_mock.get(API_URL).mock(return_value=httpx.Response(200, json=GITHUB_RELEASE))
    respx_mock.get("https://example.test/sha256sums.txt").mock(
        return_value=httpx.Response(200, text=SUMS)
    )

    latest = (await client.get("/api/v1/releases/latest", headers=auth)).json()["latest"]

    assert latest["version"] == "0.22.0"
    assert latest["source"] == "github"
    appimage = latest["assets"]["linux_x86_64"]["appimage"]
    assert appimage["sha256"] == "d" * 64
    assert latest["assets"]["linux_x86_64"]["deb"]["sha256"] == "e" * 64


async def test_repeated_calls_hit_the_cache(respx_mock, client, auth):
    route = respx_mock.get(MANIFEST_URL).mock(return_value=httpx.Response(200, json=MANIFEST))

    await client.get("/api/v1/releases/latest", headers=auth)
    await client.get("/api/v1/releases/latest", headers=auth)

    assert route.call_count == 1


async def test_cache_expires_after_the_window(respx_mock, client, auth, container):
    route = respx_mock.get(MANIFEST_URL).mock(return_value=httpx.Response(200, json=MANIFEST))
    clock = [1000.0]
    container.releases._clock = lambda: clock[0]

    await client.get("/api/v1/releases/latest", headers=auth)
    clock[0] += container.settings.release_cache_s + 1
    await client.get("/api/v1/releases/latest", headers=auth)

    assert route.call_count == 2


async def test_network_failure_keeps_the_last_known_release(respx_mock, client, auth):
    route = respx_mock.get(MANIFEST_URL).mock(return_value=httpx.Response(200, json=MANIFEST))
    await client.get("/api/v1/releases/latest", headers=auth)

    route.mock(side_effect=httpx.ConnectError("sem rede"))
    respx_mock.get(API_URL).mock(side_effect=httpx.ConnectError("sem rede"))

    body = (await client.get("/api/v1/releases/latest", headers=auth)).json()
    assert body["latest"]["version"] == "0.23.0"
    assert body["error"] is None


async def test_without_any_cache_the_error_is_reported(client, auth, respx_mock):
    respx_mock.get(MANIFEST_URL).mock(side_effect=httpx.ConnectError("sem rede"))
    respx_mock.get(API_URL).mock(side_effect=httpx.ConnectError("sem rede"))

    body = (await client.get("/api/v1/releases/latest", headers=auth)).json()
    assert body["latest"] is None
    assert body["error"]


async def test_download_redirects_to_the_current_asset(respx_mock, client, auth):
    respx_mock.get(MANIFEST_URL).mock(return_value=httpx.Response(200, json=MANIFEST))

    response = await client.get(
        "/api/v1/releases/download/appimage", headers=auth, follow_redirects=False
    )

    assert response.status_code == 307
    assert response.headers["location"] == "https://example.test/VB-Typer-0.23.0-x86_64.AppImage"


async def test_unknown_asset_is_not_found(respx_mock, client, auth):
    respx_mock.get(MANIFEST_URL).mock(return_value=httpx.Response(200, json=MANIFEST))

    response = await client.get(
        "/api/v1/releases/download/deb", headers=auth, params={"platform": "windows_x86_64"}
    )

    assert response.status_code == 404


async def test_seen_client_version_comes_from_the_devices(respx_mock, client, auth):
    respx_mock.get(MANIFEST_URL).mock(return_value=httpx.Response(200, json=MANIFEST))
    for version in ("0.19.0", "0.22.0", "0.9.0"):
        await client.get(
            "/api/v1/settings",
            headers={**auth, "X-Device-Id": f"dev-{version}-xx", "X-Client-Version": version},
        )

    body = (await client.get("/api/v1/releases/latest", headers=auth)).json()

    assert body["seen_client_version"] == "0.22.0"


def test_version_ordering():
    from vb_typer.domain.releases import is_newer, version_tuple

    assert version_tuple("v0.23.1") == (0, 23, 1)
    assert is_newer("0.23.0", "0.22.9")
    assert not is_newer("0.22.0", "0.22.0")
    assert is_newer("1.0.0", "0.99.99")
    assert not is_newer("", "0.1.0")


def test_asset_classification():
    from vb_typer.domain.releases import classify_asset

    assert classify_asset("VB-Typer-0.23.0-x86_64.AppImage") == ("linux_x86_64", "appimage")
    assert classify_asset("vb-typer_0.23.0_amd64.deb") == ("linux_x86_64", "deb")
    assert classify_asset("VB-Typer-0.23.0-x64.exe") == ("windows_x86_64", "installer")
    assert classify_asset("notas.txt") is None
