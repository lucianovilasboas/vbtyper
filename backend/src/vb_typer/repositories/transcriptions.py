"""Repositório de transcrições (acesso SQL)."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from vb_typer.db.models import Device, Transcription, TranscriptionVersion


@dataclass(frozen=True)
class TranscriptionFilter:
    date_from: str | None = None
    date_to: str | None = None
    model: str | None = None
    inserted: bool | None = None
    search: str | None = None
    # Aparelho de origem; ``"none"`` filtra os ditados sem origem conhecida.
    device: str | None = None


def _apply(stmt, filters: TranscriptionFilter):
    if filters.date_from:
        stmt = stmt.where(Transcription.created_at >= filters.date_from)
    if filters.date_to:
        stmt = stmt.where(Transcription.created_at <= filters.date_to)
    if filters.model:
        stmt = stmt.where(Transcription.model == filters.model)
    if filters.inserted is not None:
        stmt = stmt.where(Transcription.inserted.is_(filters.inserted))
    if filters.search:
        pattern = f"%{filters.search}%"
        stmt = stmt.where(
            or_(Transcription.text.ilike(pattern), Transcription.error.ilike(pattern))
        )
    if filters.device == "none":
        stmt = stmt.where(Transcription.device_id.is_(None))
    elif filters.device:
        stmt = stmt.where(Transcription.device_id == filters.device)
    return stmt


class TranscriptionRepository:
    def version_totals(self, session: Session, ids: list[int]) -> dict[int, tuple[float, int, int]]:
        """Custo e tokens das versões por transcrição — uma consulta por página."""
        if not ids:
            return {}
        rows = session.execute(
            select(
                TranscriptionVersion.transcription_id,
                func.coalesce(func.sum(TranscriptionVersion.cost_usd), 0.0),
                func.coalesce(func.sum(TranscriptionVersion.prompt_tokens), 0),
                func.coalesce(func.sum(TranscriptionVersion.completion_tokens), 0),
            )
            .where(TranscriptionVersion.transcription_id.in_(ids))
            .group_by(TranscriptionVersion.transcription_id)
        ).all()
        return {
            int(transcription_id): (float(cost), int(prompt), int(completion))
            for transcription_id, cost, prompt, completion in rows
        }

    def list(
        self, session: Session, filters: TranscriptionFilter, limit: int, offset: int
    ) -> tuple[list[Transcription], int]:
        base = _apply(select(Transcription), filters)
        total = session.scalar(_apply(select(func.count(Transcription.id)), filters)) or 0
        items = list(
            session.scalars(
                base.order_by(Transcription.id.desc()).limit(limit).offset(offset)
            ).all()
        )
        # O custo do ajuste não mora na transcrição; a lista o traz junto sem N+1.
        totals = self.version_totals(session, [item.id for item in items])
        for item in items:
            cost, prompt, completion = totals.get(item.id, (0.0, 0, 0))
            item.text_cost_usd = cost
            item.prompt_tokens = prompt
            item.completion_tokens = completion
        self.attach_device_names(session, items)
        return items, int(total)

    def attach_device_names(self, session: Session, items: list[Transcription]) -> None:
        """Preenche ``device_name`` na página com uma consulta só."""
        ids = {item.device_id for item in items if item.device_id}
        names: dict[str, str] = {}
        if ids:
            names = dict(
                session.execute(select(Device.id, Device.name).where(Device.id.in_(ids))).all()
            )
        for item in items:
            item.device_name = names.get(item.device_id or "")

    def all(self, session: Session, filters: TranscriptionFilter) -> list[Transcription]:
        stmt = _apply(select(Transcription), filters).order_by(Transcription.id.asc())
        return list(session.scalars(stmt).all())

    def get(self, session: Session, transcription_id: int) -> Transcription | None:
        return session.get(Transcription, transcription_id)

    def add(self, session: Session, transcription: Transcription) -> Transcription:
        session.add(transcription)
        session.flush()
        return transcription

    def delete(self, session: Session, transcription: Transcription) -> None:
        session.delete(transcription)

    def find_legacy(self, session: Session, source: str, legacy_id: int) -> Transcription | None:
        return session.scalar(
            select(Transcription).where(
                Transcription.legacy_source == source,
                Transcription.legacy_id == legacy_id,
            )
        )
