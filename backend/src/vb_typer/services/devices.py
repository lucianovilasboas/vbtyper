"""Aparelhos conectados: presença, uso e custo por dispositivo."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from vb_typer.core.timeutil import local_stamp, parse_local_stamp
from vb_typer.db.models import Device, Transcription, TranscriptionVersion
from vb_typer.domain.devices import DeviceClaim, clean_device_name
from vb_typer.domain.errors import DomainError, NotFoundError
from vb_typer.domain.pricing import cost_usd
from vb_typer.domain.releases import version_tuple

log = logging.getLogger(__name__)


class DeviceService:
    """Mantém a lista de aparelhos e separa o uso de cada um.

    ``touch`` é chamado em toda requisição autenticada com ``X-Device-Id``, mas
    grava no máximo uma vez a cada ``TOUCH_INTERVAL_S`` por aparelho: o cliente
    consulta ``/settings`` a cada 2 s e não pode transformar isso em escrita.
    """

    ONLINE_WINDOW_S = 120
    TOUCH_INTERVAL_S = 45

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self.session_factory = session_factory
        self._last_write: dict[str, float] = {}
        self._monotonic = time.monotonic

    # -- presença ----------------------------------------------------------

    def touch(self, claim: DeviceClaim | None) -> None:
        if claim is None:
            return
        current = self._monotonic()
        previous = self._last_write.get(claim.id)
        if previous is not None and current - previous < self.TOUCH_INTERVAL_S:
            return

        now = local_stamp()
        try:
            with self.session_factory() as session:
                device = session.get(Device, claim.id)
                if device is None:
                    session.add(
                        Device(
                            id=claim.id,
                            name=claim.name,
                            platform=claim.platform,
                            client_version=claim.version,
                            first_seen=now,
                            last_seen=now,
                            created_at=now,
                            updated_at=now,
                        )
                    )
                else:
                    device.last_seen = now
                    device.updated_at = now
                    # O nome escolhido na interface vence o que o cliente manda.
                    if not device.name:
                        device.name = claim.name
                    if claim.platform:
                        device.platform = claim.platform
                    if claim.version:
                        device.client_version = claim.version
                    device.archived_at = None
                session.commit()
        except IntegrityError:
            # Duas requisições do mesmo aparelho chegaram juntas: a outra criou.
            self._last_write.pop(claim.id, None)
        except Exception:  # noqa: BLE001 - presença nunca derruba o ditado
            log.warning("Falha ao registrar o aparelho %s", claim.id, exc_info=True)
            self._last_write.pop(claim.id, None)
            return

        self._last_write[claim.id] = current

    # -- leitura -----------------------------------------------------------

    def list(self) -> list[dict]:
        with self.session_factory() as session:
            devices = list(
                session.scalars(
                    select(Device)
                    .where(Device.archived_at.is_(None))
                    .order_by(Device.last_seen.desc())
                ).all()
            )
            usage = session.execute(
                select(
                    Transcription.device_id,
                    Transcription.model,
                    func.count(Transcription.id),
                    func.coalesce(func.sum(Transcription.duration_s), 0.0),
                    func.coalesce(func.sum(Transcription.words), 0),
                )
                .where(Transcription.device_id.isnot(None))
                .group_by(Transcription.device_id, Transcription.model)
            ).all()
            texts = session.execute(
                select(
                    Transcription.device_id,
                    func.coalesce(func.sum(TranscriptionVersion.cost_usd), 0.0),
                    func.coalesce(func.sum(TranscriptionVersion.prompt_tokens), 0),
                    func.coalesce(func.sum(TranscriptionVersion.completion_tokens), 0),
                )
                .join(Transcription, Transcription.id == TranscriptionVersion.transcription_id)
                .where(Transcription.device_id.isnot(None))
                .group_by(Transcription.device_id)
            ).all()

        totals: dict[str, dict] = {}

        def entry(device_id: str) -> dict:
            return totals.setdefault(
                device_id,
                {
                    "dictations": 0,
                    "seconds": 0.0,
                    "words": 0,
                    "audio_cost_usd": 0.0,
                    "text_cost_usd": 0.0,
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                },
            )

        for device_id, model, count, seconds, words in usage:
            item = entry(device_id)
            item["dictations"] += int(count or 0)
            item["seconds"] += float(seconds or 0.0)
            item["words"] += int(words or 0)
            item["audio_cost_usd"] += cost_usd(model, seconds)

        for device_id, text_cost, prompt, completion in texts:
            item = entry(device_id)
            item["text_cost_usd"] += float(text_cost or 0.0)
            item["prompt_tokens"] += int(prompt or 0)
            item["completion_tokens"] += int(completion or 0)

        threshold = datetime.now() - timedelta(seconds=self.ONLINE_WINDOW_S)
        result = []
        for device in devices:
            data = totals.get(device.id, {})
            audio_cost = float(data.get("audio_cost_usd", 0.0))
            text_cost = float(data.get("text_cost_usd", 0.0))
            result.append(
                {
                    "id": device.id,
                    "name": device.name or device.id[:12],
                    "platform": device.platform,
                    "client_version": device.client_version,
                    "first_seen": device.first_seen,
                    "last_seen": device.last_seen,
                    "online": parse_local_stamp(device.last_seen) >= threshold,
                    "dictations": int(data.get("dictations", 0)),
                    "seconds": float(data.get("seconds", 0.0)),
                    "words": int(data.get("words", 0)),
                    "prompt_tokens": int(data.get("prompt_tokens", 0)),
                    "completion_tokens": int(data.get("completion_tokens", 0)),
                    "audio_cost_usd": round(audio_cost, 6),
                    "text_cost_usd": round(text_cost, 6),
                    "cost_usd": round(audio_cost + text_cost, 6),
                }
            )
        return result

    def max_client_version(self) -> str:
        """A versão mais recente entre os aparelhos ("" quando não há nenhuma).

        É o que permite à web dizer "existe cliente novo" sem adivinhar: o
        desktop envia ``X-Client-Version`` em toda chamada.
        """
        with self.session_factory() as session:
            values = session.scalars(
                select(Device.client_version).where(
                    Device.client_version != "",
                    Device.archived_at.is_(None),
                )
            ).all()
        best = ""
        for value in values:
            if not best or version_tuple(value) > version_tuple(best):
                best = value
        return best

    # -- manutenção --------------------------------------------------------

    def rename(self, device_id: str, name: str) -> None:
        try:
            cleaned = clean_device_name(name)
        except ValueError as exc:
            raise DomainError(str(exc), code="invalid_name") from exc
        with self.session_factory() as session:
            device = session.get(Device, device_id)
            if device is None:
                raise NotFoundError("Aparelho não encontrado.")
            device.name = cleaned
            device.updated_at = local_stamp()
            session.commit()

    def archive(self, device_id: str) -> None:
        """Esconde da lista sem apagar: o histórico daquele aparelho continua."""
        with self.session_factory() as session:
            device = session.get(Device, device_id)
            if device is None:
                raise NotFoundError("Aparelho não encontrado.")
            now = local_stamp()
            device.archived_at = now
            device.updated_at = now
            session.commit()
