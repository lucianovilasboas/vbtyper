"""Aparelhos: presença pelos cabeçalhos, origem do ditado e custo por aparelho."""

from __future__ import annotations

import httpx
import pytest

ENDPOINT = "/api/v1/transcription-jobs"

NOTEBOOK = {
    "X-Device-Id": "note-1a2b3c4d",
    "X-Device-Name": "mint-xps",
    "X-Device-Platform": "linux",
    "X-Client-Version": "0.21.0",
}
CELULAR = {
    "X-Device-Id": "phone-9f8e7d6c",
    "X-Device-Name": "Chrome Android",
    "X-Device-Platform": "android",
}


def _headers(auth: dict, device: dict) -> dict:
    return {**auth, **device}


async def _upload(wav: bytes):
    return {"file": ("recording.wav", wav, "audio/wav")}, {}


async def test_presence_comes_from_the_device_headers(client, auth):
    response = await client.get("/api/v1/settings", headers=_headers(auth, NOTEBOOK))
    assert response.status_code == 200

    devices = (await client.get("/api/v1/devices", headers=auth)).json()
    assert devices["total"] == 1
    assert devices["online"] == 1
    item = devices["items"][0]
    assert item["id"] == NOTEBOOK["X-Device-Id"]
    assert item["name"] == "mint-xps"
    assert item["platform"] == "linux"
    assert item["client_version"] == "0.21.0"
    assert item["online"] is True
    assert item["dictations"] == 0


async def test_unauthenticated_calls_do_not_register_a_device(client):
    response = await client.get(
        "/api/v1/settings", headers={"X-Device-Id": NOTEBOOK["X-Device-Id"]}
    )
    assert response.status_code == 401

    devices = await client.get("/api/v1/devices", headers={"Authorization": "Bearer errado"})
    assert devices.status_code == 401


async def test_invalid_device_id_is_ignored_without_breaking_the_call(client, auth):
    response = await client.get(
        "/api/v1/settings", headers=_headers(auth, {"X-Device-Id": "curto"})
    )
    assert response.status_code == 200
    assert (await client.get("/api/v1/devices", headers=auth)).json()["total"] == 0


async def test_touch_is_throttled_to_one_write_per_window(client, auth, container):
    """O poll de /settings a cada 2 s não pode virar escrita a cada 2 s."""
    device = "note-throttle-1"
    clock = [1000.0]
    container.devices._last_write.clear()
    container.devices._monotonic = lambda: clock[0]

    await client.get("/api/v1/settings", headers=_headers(auth, {"X-Device-Id": device}))
    assert container.devices._last_write[device] == 1000.0

    clock[0] += 10  # dentro da janela de 45 s: não grava
    await client.get("/api/v1/settings", headers=_headers(auth, {"X-Device-Id": device}))
    assert container.devices._last_write[device] == 1000.0

    clock[0] += 60  # passou da janela: grava de novo
    await client.get("/api/v1/settings", headers=_headers(auth, {"X-Device-Id": device}))
    assert container.devices._last_write[device] == 1070.0


async def test_dictation_records_the_device_that_sent_it(
    client, auth, container, make_wav, with_api_key, respx_mock, wait_for_job
):
    respx_mock.post("https://api.openai.com/v1/audio/transcriptions").mock(
        return_value=httpx.Response(200, json={"text": "olá do notebook"})
    )
    files, data = await _upload(make_wav(1.0))
    response = await client.post(ENDPOINT, headers=_headers(auth, NOTEBOOK), files=files, data=data)
    assert response.status_code == 202

    job = await wait_for_job(client, response.json()["id"], auth, {"succeeded"})
    assert job["result"]["device_id"] == NOTEBOOK["X-Device-Id"]
    assert job["result"]["device_name"] == "mint-xps"


async def test_totals_are_split_per_device(client, auth, container):
    container.history.record(
        text="do notebook",
        duration_s=60.0,
        model="gpt-4o-mini-transcribe",
        language="pt",
        device_id=NOTEBOOK["X-Device-Id"],
    )
    container.history.record(
        text="do celular",
        duration_s=30.0,
        model="gpt-4o-mini-transcribe",
        language="pt",
        device_id=CELULAR["X-Device-Id"],
    )
    container.history.record(
        text="sem origem",
        duration_s=10.0,
        model="gpt-4o-mini-transcribe",
        language="pt",
    )
    await client.get("/api/v1/settings", headers=_headers(auth, NOTEBOOK))
    await client.get("/api/v1/settings", headers=_headers(auth, CELULAR))

    items = (await client.get("/api/v1/devices", headers=auth)).json()["items"]
    by_id = {item["id"]: item for item in items}

    assert by_id[NOTEBOOK["X-Device-Id"]]["dictations"] == 1
    assert by_id[NOTEBOOK["X-Device-Id"]]["seconds"] == 60.0
    assert by_id[NOTEBOOK["X-Device-Id"]]["cost_usd"] == pytest.approx(0.003, abs=1e-6)
    assert by_id[CELULAR["X-Device-Id"]]["seconds"] == 30.0
    assert by_id[CELULAR["X-Device-Id"]]["cost_usd"] == pytest.approx(0.0015, abs=1e-6)


async def test_history_filters_by_device_and_by_missing_origin(client, auth, container):
    container.history.record(
        text="notebook",
        duration_s=10,
        model="gpt-transcribe",
        language="pt",
        device_id=NOTEBOOK["X-Device-Id"],
    )
    container.history.record(
        text="celular",
        duration_s=10,
        model="gpt-transcribe",
        language="pt",
        device_id=CELULAR["X-Device-Id"],
    )
    container.history.record(text="antigo", duration_s=10, model="gpt-transcribe", language="pt")

    only_note = await client.get(
        "/api/v1/transcriptions", headers=auth, params={"device": NOTEBOOK["X-Device-Id"]}
    )
    assert [item["text"] for item in only_note.json()["items"]] == ["notebook"]

    no_origin = await client.get("/api/v1/transcriptions", headers=auth, params={"device": "none"})
    assert [item["text"] for item in no_origin.json()["items"]] == ["antigo"]


async def test_rename_and_forget_keep_the_history(client, auth, container):
    device_id = NOTEBOOK["X-Device-Id"]
    await client.get("/api/v1/settings", headers=_headers(auth, NOTEBOOK))
    container.history.record(
        text="um ditado", duration_s=10, model="gpt-transcribe", language="pt", device_id=device_id
    )

    renamed = await client.patch(
        f"/api/v1/devices/{device_id}", headers=auth, json={"name": "Notebook da sala"}
    )
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Notebook da sala"

    # O nome escolhido na interface vence o que o cliente reenvia.
    await client.get("/api/v1/settings", headers=_headers(auth, NOTEBOOK))
    listed = (await client.get("/api/v1/devices", headers=auth)).json()["items"]
    assert listed[0]["name"] == "Notebook da sala"

    forgotten = await client.delete(f"/api/v1/devices/{device_id}", headers=auth)
    assert forgotten.status_code == 204
    assert (await client.get("/api/v1/devices", headers=auth)).json()["total"] == 0

    history = await client.get("/api/v1/transcriptions", headers=auth)
    assert history.json()["items"][0]["device_id"] == device_id
    assert history.json()["items"][0]["device_name"] == "Notebook da sala"


async def test_rename_rejects_an_empty_name(client, auth):
    device_id = NOTEBOOK["X-Device-Id"]
    await client.get("/api/v1/settings", headers=_headers(auth, NOTEBOOK))
    response = await client.patch(
        f"/api/v1/devices/{device_id}", headers=auth, json={"name": "   "}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_name"


async def test_unknown_device_cannot_be_renamed(client, auth):
    response = await client.patch("/api/v1/devices/nao-existe-1", headers=auth, json={"name": "x"})
    assert response.status_code == 404


def test_header_names_are_transliterated_to_ascii():
    """Cabeçalho é ASCII: "João · Pixel" não pode chegar cru ao banco."""
    from vb_typer.domain.devices import parse_claim

    claim = parse_claim("phone-12", "João · Pixel", "Android", "0.21.0")
    assert claim is not None
    assert claim.name == "Joao Pixel"
    assert claim.platform == "android"


def test_rename_keeps_unicode_from_the_interface():
    from vb_typer.domain.devices import clean_device_name

    assert clean_device_name("Notebook do João") == "Notebook do João"


async def test_csv_carries_the_device_name(client, auth, container):
    device_id = NOTEBOOK["X-Device-Id"]
    await client.get("/api/v1/settings", headers=_headers(auth, NOTEBOOK))
    container.history.record(
        text="no notebook",
        duration_s=10,
        model="gpt-transcribe",
        language="pt",
        device_id=device_id,
    )

    text = (await client.get("/api/v1/transcriptions/export.csv", headers=auth)).content.decode(
        "utf-8-sig"
    )
    header = text.splitlines()[0].split(";")
    row = text.splitlines()[1].split(";")
    assert row[header.index("device")] == "mint-xps"
