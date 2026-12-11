"""Estatísticas agregadas sobre o histórico."""

from __future__ import annotations

import math
from datetime import datetime, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, sessionmaker

from vb_typer.core.config import AppSettings
from vb_typer.core.timeutil import local_stamp, normalize_bound, parse_local_stamp
from vb_typer.db.models import Transcription, TranscriptionVersion
from vb_typer.domain.enums import Granularity
from vb_typer.domain.pricing import cost_usd

MAX_BUCKETS = 5000


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S")


def _week_start_index(week_start: str) -> int:
    return 0 if week_start == "monday" else 6


def _floor(moment: datetime, granularity: Granularity, week_start: str) -> datetime:
    base = moment.replace(minute=0, second=0, microsecond=0)
    if granularity is Granularity.HOUR:
        return base
    base = base.replace(hour=0)
    if granularity is Granularity.DAY:
        return base
    if granularity is Granularity.WEEK:
        delta = (base.weekday() - _week_start_index(week_start)) % 7
        return base - timedelta(days=delta)
    return base.replace(day=1)


def _advance(moment: datetime, granularity: Granularity) -> datetime:
    if granularity is Granularity.HOUR:
        return moment + timedelta(hours=1)
    if granularity is Granularity.DAY:
        return moment + timedelta(days=1)
    if granularity is Granularity.WEEK:
        return moment + timedelta(days=7)
    if moment.month == 12:
        return moment.replace(year=moment.year + 1, month=1)
    return moment.replace(month=moment.month + 1)


def _key(moment: datetime, granularity: Granularity) -> str:
    if granularity is Granularity.HOUR:
        return moment.strftime("%Y-%m-%d %H")
    if granularity is Granularity.MONTH:
        return moment.strftime("%Y-%m")
    return moment.strftime("%Y-%m-%d")


def _label(moment: datetime, granularity: Granularity) -> str:
    if granularity is Granularity.HOUR:
        return moment.strftime("%H:00")
    if granularity is Granularity.MONTH:
        return moment.strftime("%m/%Y")
    return moment.strftime("%d/%m")


class StatsService:
    def __init__(self, session_factory: sessionmaker[Session], settings: AppSettings) -> None:
        self.session_factory = session_factory
        self.settings = settings

    def first_stamp(self) -> str | None:
        """Data do ditado mais antigo: o início de "desde o começo"."""
        with self.session_factory() as session:
            return session.scalar(select(func.min(Transcription.created_at)))

    def bounds(
        self, date_from: str | None, date_to: str | None, default_days: int = 30
    ) -> tuple[str, str]:
        end = normalize_bound(date_to, upper=True) or local_stamp()
        default_start = _stamp(
            (parse_local_stamp(end) - timedelta(days=default_days - 1)).replace(
                hour=0, minute=0, second=0
            )
        )
        # "all" é o intervalo inteiro: sem ele, não haveria total geral.
        if (date_from or "").strip().lower() == "all":
            return self.first_stamp() or default_start, end
        start = normalize_bound(date_from)
        if start is None:
            start = default_start
        return start, end

    def summary(self, date_from: str, date_to: str) -> dict:
        window = (
            Transcription.created_at >= date_from,
            Transcription.created_at <= date_to,
        )
        with self.session_factory() as session:
            row = session.execute(
                select(
                    func.count(Transcription.id),
                    func.coalesce(func.sum(Transcription.duration_s), 0.0),
                    func.coalesce(func.sum(Transcription.audio_bytes), 0),
                    func.coalesce(func.sum(func.length(Transcription.text)), 0),
                    func.coalesce(func.sum(Transcription.words), 0),
                    func.coalesce(func.sum(case((Transcription.error.isnot(None), 1), else_=0)), 0),
                    func.coalesce(
                        func.sum(case((Transcription.inserted.is_(False), 1), else_=0)), 0
                    ),
                    func.coalesce(func.avg(func.nullif(Transcription.transcribe_ms, 0)), 0.0),
                    func.min(Transcription.created_at),
                    func.max(Transcription.created_at),
                    # Ditados com duração conhecida: a média ignora os de WebM/OGG
                    # antigos, que ficaram com 0 s (ver `_duration_or_hint`).
                    func.coalesce(func.sum(case((Transcription.duration_s > 0, 1), else_=0)), 0),
                ).where(*window)
            ).one()
            priced = session.execute(
                select(
                    Transcription.model,
                    func.coalesce(func.sum(Transcription.duration_s), 0.0),
                )
                .where(*window)
                .group_by(Transcription.model)
            ).all()
            # Segunda etapa (perfis de texto): os tokens e o custo dela vivem nas
            # versões. Sem este join o total ignorava todo o ajuste.
            text_row = session.execute(
                select(
                    func.coalesce(func.sum(TranscriptionVersion.prompt_tokens), 0),
                    func.coalesce(func.sum(TranscriptionVersion.completion_tokens), 0),
                    func.coalesce(func.sum(TranscriptionVersion.cost_usd), 0.0),
                )
                .join(Transcription, Transcription.id == TranscriptionVersion.transcription_id)
                .where(*window)
            ).one()

        total = int(row[0])
        audio_cost = sum(cost_usd(model, seconds) for model, seconds in priced)
        text_cost = float(text_row[2])
        return {
            "total": total,
            "seconds": float(row[1]),
            "bytes": int(row[2]),
            "chars": int(row[3]),
            "words": int(row[4]),
            "failures": int(row[5]),
            "not_inserted": int(row[6]),
            "avg_ms": float(row[7]),
            "first_at": row[8],
            "last_at": row[9],
            "no_duration": max(0, total - int(row[10])),
            "prompt_tokens": int(text_row[0]),
            "completion_tokens": int(text_row[1]),
            "audio_cost_usd": round(audio_cost, 6),
            "text_cost_usd": round(text_cost, 6),
            "cost_usd": round(audio_cost + text_cost, 6),
        }

    def series(self, date_from: str, date_to: str, granularity: Granularity) -> list[dict]:
        week_start = self.settings.week_start
        start = _floor(parse_local_stamp(date_from), granularity, week_start)
        end = _floor(parse_local_stamp(date_to), granularity, week_start)
        buckets: dict[str, dict] = {}
        cursor = start
        while cursor <= end:
            buckets[_key(cursor, granularity)] = {
                "bucket": _key(cursor, granularity),
                "label": _label(cursor, granularity),
                "count": 0,
                "seconds": 0.0,
                "words": 0,
            }
            if len(buckets) > MAX_BUCKETS:
                raise ValueError("Intervalo grande demais para essa granularidade.")
            cursor = _advance(cursor, granularity)

        with self.session_factory() as session:
            rows = session.execute(
                select(
                    Transcription.created_at,
                    Transcription.duration_s,
                    Transcription.words,
                ).where(
                    Transcription.created_at >= date_from,
                    Transcription.created_at <= date_to,
                )
            ).all()

        for created_at, duration_s, words in rows:
            key = _key(_floor(parse_local_stamp(created_at), granularity, week_start), granularity)
            bucket = buckets.get(key)
            if bucket is None:
                continue
            bucket["count"] += 1
            bucket["seconds"] += float(duration_s or 0.0)
            bucket["words"] += int(words or 0)
        return list(buckets.values())

    def hours_of_day(self, date_from: str, date_to: str) -> list[dict]:
        """Distribuição por hora do dia (0–23), inclusive as horas sem ditado."""
        buckets = {
            hour: {"hour": hour, "label": f"{hour:02d}h", "count": 0, "seconds": 0.0, "words": 0}
            for hour in range(24)
        }
        with self.session_factory() as session:
            rows = session.execute(
                select(
                    Transcription.created_at,
                    Transcription.duration_s,
                    Transcription.words,
                ).where(
                    Transcription.created_at >= date_from,
                    Transcription.created_at <= date_to,
                )
            ).all()

        for created_at, duration_s, words in rows:
            bucket = buckets.get(int(created_at[11:13]))
            if bucket is None:
                continue
            bucket["count"] += 1
            bucket["seconds"] += float(duration_s or 0.0)
            bucket["words"] += int(words or 0)
        return list(buckets.values())

    def insights(self, date_from: str, date_to: str) -> dict:
        summary = self.summary(date_from, date_to)
        # Hora do dia e dias ativos vêm de consultas diretas: montar séries
        # horárias aqui estourava MAX_BUCKETS em qualquer intervalo longo.
        hours = self.hours_of_day(date_from, date_to)
        with self.session_factory() as session:
            active_day_count = session.scalar(
                select(
                    func.count(func.distinct(func.substr(Transcription.created_at, 1, 10)))
                ).where(
                    Transcription.created_at >= date_from,
                    Transcription.created_at <= date_to,
                )
            )
            longest = session.execute(
                select(Transcription.text, Transcription.duration_s, Transcription.words)
                .where(
                    Transcription.created_at >= date_from,
                    Transcription.created_at <= date_to,
                )
                .order_by(Transcription.duration_s.desc())
                .limit(1)
            ).first()
            latencies = [
                row[0]
                for row in session.execute(
                    select(Transcription.transcribe_ms)
                    .where(
                        Transcription.transcribe_ms > 0,
                        Transcription.created_at >= date_from,
                        Transcription.created_at <= date_to,
                    )
                    .order_by(Transcription.transcribe_ms)
                ).all()
            ]

        minutes = summary["seconds"] / 60
        active_days = max(1, int(active_day_count or 0))
        peak = max(hours, key=lambda item: item["count"], default=None)
        # A UI sempre mostrou "HH:00"; manter o formato ao vir da hora do dia.
        peak_label = f"{peak['hour']:02d}:00" if peak and peak["count"] else "—"
        p95 = latencies[max(0, math.ceil(0.95 * len(latencies)) - 1)] if latencies else 0
        total = summary["total"]
        dated = max(0, total - summary["no_duration"])
        return {
            "words_per_minute": (summary["words"] / minutes) if minutes else 0.0,
            "dictations_per_active_day": (total / active_days) if active_days else 0.0,
            "average_duration": (summary["seconds"] / dated) if dated else 0.0,
            "peak_hour": peak_label,
            "peak_hour_count": peak["count"] if peak else 0,
            "api_average_ms": summary["avg_ms"],
            "api_p95_ms": p95,
            "longest": (
                {"text": longest[0], "duration_s": float(longest[1]), "words": int(longest[2])}
                if longest
                else None
            ),
            "failure_rate": (summary["failures"] / total) if total else 0.0,
        }
