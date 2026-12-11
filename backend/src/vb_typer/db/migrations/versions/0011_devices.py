"""Dispositivos: origem de cada ditado e presença por aparelho.

`transcriptions.device_id` e `jobs.device_id` ficam nulos nos registros
anteriores a esta migração (e nos importados do 1.x): a origem deles não é
inventada. A tabela `devices` guarda nome, plataforma e a última vez que o
aparelho falou com a API.

Revision ID: 0011_devices
Revises: 0010_delivery_tools
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0011_devices"
down_revision: str | None = "0010_delivery_tools"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "devices",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("name", sa.String(length=80), nullable=False, server_default=""),
        sa.Column("platform", sa.String(length=20), nullable=False, server_default=""),
        sa.Column("client_version", sa.String(length=20), nullable=False, server_default=""),
        sa.Column("first_seen", sa.String(length=19), nullable=False),
        sa.Column("last_seen", sa.String(length=19), nullable=False),
        sa.Column("archived_at", sa.String(length=19)),
        sa.Column("created_at", sa.String(length=19), nullable=False),
        sa.Column("updated_at", sa.String(length=19), nullable=False),
    )
    op.create_index("ix_devices_last_seen", "devices", ["last_seen"])

    op.add_column("transcriptions", sa.Column("device_id", sa.String(length=64)))
    op.create_index("ix_transcriptions_device_id", "transcriptions", ["device_id"])

    op.add_column("jobs", sa.Column("device_id", sa.String(length=64)))
    op.create_index("ix_jobs_device_id", "jobs", ["device_id"])


def downgrade() -> None:
    op.drop_index("ix_jobs_device_id", table_name="jobs")
    op.drop_column("jobs", "device_id")
    op.drop_index("ix_transcriptions_device_id", table_name="transcriptions")
    op.drop_column("transcriptions", "device_id")
    op.drop_index("ix_devices_last_seen", table_name="devices")
    op.drop_table("devices")
