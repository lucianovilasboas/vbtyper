"""Esquemas dos aparelhos conectados."""

from __future__ import annotations

from pydantic import BaseModel, Field

from vb_typer.schemas.common import IsoStamp


class DeviceRead(BaseModel):
    id: str
    name: str
    platform: str
    client_version: str
    first_seen: IsoStamp
    last_seen: IsoStamp
    # Visto nos últimos ``DeviceService.ONLINE_WINDOW_S`` segundos.
    online: bool
    dictations: int
    seconds: float
    words: int
    prompt_tokens: int
    completion_tokens: int
    audio_cost_usd: float
    text_cost_usd: float
    cost_usd: float


class DevicePage(BaseModel):
    items: list[DeviceRead]
    total: int
    online: int


class DeviceRename(BaseModel):
    name: str = Field(min_length=1, max_length=80)
