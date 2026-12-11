"""Histórico: listagem, filtros, marcação de inserção, CSV e remoção."""

from __future__ import annotations

from datetime import datetime, timedelta

from vb_typer.core.timeutil import local_stamp


def _seed(container, count: int = 3):
    base = datetime.now() - timedelta(days=count)
    ids = []
    for index in range(count):
        moment = base + timedelta(days=index)
        row = container.history.record(
            text=f"ditado numero {index}",
            duration_s=10.0 + index,
            model="gpt-4o-mini-transcribe",
            language="pt",
            transcribe_ms=500 + index,
            inserted=index % 2 == 0,
            created_at=local_stamp(moment),
        )
        ids.append(row.id)
    return ids


async def test_list_is_paginated_newest_first(client, auth, container):
    ids = _seed(container, 3)
    response = await client.get("/api/v1/transcriptions", headers=auth, params={"limit": 2})
    assert response.status_code == 200
    body = response.json()
    assert body["total"] == 3
    assert body["limit"] == 2
    assert [item["id"] for item in body["items"]] == [ids[2], ids[1]]


async def test_continuity_count_starts_at_zero(client, auth, container):
    """Ditado sem memória entre ditados: zero, e o campo sempre existe."""
    row = container.history.record(
        text="texto", duration_s=10, model="gpt-4o-mini-transcribe", language="pt"
    )

    response = await client.get(f"/api/v1/transcriptions/{row.id}", headers=auth)

    assert response.status_code == 200
    assert response.json()["continuity_count"] == 0


async def test_filters_by_inserted_and_search(client, auth, container):
    _seed(container, 3)
    response = await client.get("/api/v1/transcriptions", headers=auth, params={"inserted": False})
    assert response.json()["total"] == 1
    response = await client.get("/api/v1/transcriptions", headers=auth, params={"q": "numero 1"})
    assert response.json()["total"] == 1


async def test_patch_records_insertion(client, auth, container):
    ids = _seed(container, 1)
    response = await client.patch(
        f"/api/v1/transcriptions/{ids[0]}",
        headers=auth,
        json={"inserted": True, "insert_ms": 320},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["inserted"] is True
    assert body["insert_ms"] == 320
    assert body["created_at"].count("T") == 1  # formato ISO


async def test_detail_and_delete(client, auth, container):
    ids = _seed(container, 1)
    detail = await client.get(f"/api/v1/transcriptions/{ids[0]}", headers=auth)
    assert detail.status_code == 200
    assert detail.json()["text"] == "ditado numero 0"

    removed = await client.delete(f"/api/v1/transcriptions/{ids[0]}", headers=auth)
    assert removed.status_code == 204
    again = await client.get(f"/api/v1/transcriptions/{ids[0]}", headers=auth)
    assert again.status_code == 404


async def test_csv_export_uses_bom_and_semicolon(client, auth, container):
    _seed(container, 2)
    response = await client.get("/api/v1/transcriptions/export.csv", headers=auth)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    text = response.content.decode("utf-8-sig")
    lines = text.strip().splitlines()
    assert lines[0].startswith("id;created_at;text")
    assert "cost_usd" in lines[0].split(";")
    assert len(lines) == 3
    assert "ditado numero 0" in text


async def test_cost_per_entry_uses_the_model_rate(client, auth, container):
    """O custo do ditado sai na própria linha, para contabilizar no histórico."""
    ids = _seed(container, 1)  # 10 s com gpt-4o-mini-transcribe (US$ 0,003/min)
    response = await client.get(f"/api/v1/transcriptions/{ids[0]}", headers=auth)
    body = response.json()
    assert body["cost_usd"] == round(10.0 / 60.0 * 0.003, 6)

    listing = await client.get("/api/v1/transcriptions", headers=auth)
    assert listing.json()["items"][0]["cost_usd"] == body["cost_usd"]


async def test_listing_adds_the_text_cost_to_the_dictation(client, auth, container):
    """A linha do histórico mostra o custo real: áudio + ajuste de texto."""
    from vb_typer.db.models import TranscriptionVersion

    ids = _seed(container, 1)  # 10 s com gpt-4o-mini-transcribe
    with container.session_factory() as session:
        session.add(
            TranscriptionVersion(
                transcription_id=ids[0],
                profile="revisado",
                text="ditado ajustado",
                model="gpt-4o-mini",
                prompt_tokens=1200,
                completion_tokens=300,
                cost_usd=0.0002,
                created_at=local_stamp(),
            )
        )
        session.commit()

    item = (await client.get("/api/v1/transcriptions", headers=auth)).json()["items"][0]

    assert item["cost_usd"] == round(10 / 60 * 0.003, 6)
    assert item["text_cost_usd"] == 0.0002
    assert item["total_cost_usd"] == round(item["cost_usd"] + 0.0002, 6)
    assert item["prompt_tokens"] == 1200
    assert item["completion_tokens"] == 300


async def test_csv_carries_text_cost_and_tokens(client, auth, container):
    from vb_typer.db.models import TranscriptionVersion

    ids = _seed(container, 1)
    with container.session_factory() as session:
        session.add(
            TranscriptionVersion(
                transcription_id=ids[0],
                profile="revisado",
                text="x",
                model="gpt-4o-mini",
                prompt_tokens=10,
                completion_tokens=5,
                cost_usd=0.0001,
                created_at=local_stamp(),
            )
        )
        session.commit()

    text = (await client.get("/api/v1/transcriptions/export.csv", headers=auth)).content.decode(
        "utf-8-sig"
    )
    header = text.splitlines()[0].split(";")
    assert "text_cost_usd" in header
    assert "total_cost_usd" in header
    assert "prompt_tokens" in header
    assert "completion_tokens" in header
    row = text.splitlines()[1].split(";")
    assert row[header.index("prompt_tokens")] == "10"
    assert row[header.index("text_cost_usd")] == "0.000100"


async def test_cost_per_entry_survives_an_unknown_model(client, auth, container):
    """Modelo fora da tabela cai na tarifa padrão, sem quebrar a listagem."""
    row = container.history.record(
        text="modelo estranho",
        duration_s=60.0,
        model="modelo-que-nao-existe",
        language="pt",
    )
    response = await client.get(f"/api/v1/transcriptions/{row.id}", headers=auth)
    assert response.json()["cost_usd"] > 0
