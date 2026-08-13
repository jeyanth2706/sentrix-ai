"""event value chain: track provenance and notification delivery state

Adds the two things the production event chain needs that the initial schema
had no place for:

1. ``tracks.event_id`` — provenance from a searchable track back to the event
   that produced it. UNIQUE, because that uniqueness *is* the idempotency
   guarantee: a store-and-forward replay from a reconnecting edge node cannot
   index the same person twice and inflate a count.

2. Delivery state on ``notifications`` — status, provider, attempt count,
   retry schedule and a unique dedupe key. Without these a notification row
   can only say "this alert exists", not "did the customer actually get it,
   and if not, why not". In a security product that difference matters.

Indexes added: exactly one (``ix_notifications_dispatch``), which serves the
delivery worker's claim query ``WHERE status = 'queued' AND next_retry_at <=
now()``. Without it that query degrades to a full scan of the highest-growth
notification table on every worker tick.

Both changes are additive and nullable, so the downgrade is a clean drop with
no data reshaping. Batch mode is used for SQLite (tests), which cannot ALTER
TABLE ADD CONSTRAINT.

Revision ID: b7c14e2f9a03
Revises: aa38bff1b1cb
Create Date: 2026-08-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.core.database import GUID, UTCDateTime

revision: str = "b7c14e2f9a03"
down_revision: str | None = "aa38bff1b1cb"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ---------------------------------------------------------- tracks
    with op.batch_alter_table("tracks") as batch:
        batch.add_column(sa.Column("event_id", GUID(), nullable=True))
        batch.create_unique_constraint("uq_tracks_event", ["event_id"])
        batch.create_foreign_key(
            "fk_tracks_event", "events", ["event_id"], ["id"], ondelete="CASCADE"
        )

    # --------------------------------------------------- notifications
    with op.batch_alter_table("notifications") as batch:
        # server_default fills existing rows; the model default takes over for
        # new inserts, so the column can be NOT NULL from the start.
        batch.add_column(
            sa.Column(
                "status",
                sa.String(length=24),
                nullable=False,
                server_default="queued",
            )
        )
        batch.add_column(sa.Column("provider", sa.String(length=32), nullable=True))
        batch.add_column(
            sa.Column(
                "attempts",
                sa.SmallInteger(),
                nullable=False,
                server_default="0",
            )
        )
        batch.add_column(sa.Column("last_attempt_at", UTCDateTime(), nullable=True))
        batch.add_column(sa.Column("next_retry_at", UTCDateTime(), nullable=True))
        batch.add_column(sa.Column("dedupe_key", sa.String(length=160), nullable=True))
        batch.create_unique_constraint("uq_notifications_dedupe", ["dedupe_key"])

    op.create_index(
        "ix_notifications_dispatch",
        "notifications",
        ["status", "next_retry_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_notifications_dispatch", table_name="notifications")

    with op.batch_alter_table("notifications") as batch:
        batch.drop_constraint("uq_notifications_dedupe", type_="unique")
        batch.drop_column("dedupe_key")
        batch.drop_column("next_retry_at")
        batch.drop_column("last_attempt_at")
        batch.drop_column("attempts")
        batch.drop_column("provider")
        batch.drop_column("status")

    with op.batch_alter_table("tracks") as batch:
        batch.drop_constraint("fk_tracks_event", type_="foreignkey")
        batch.drop_constraint("uq_tracks_event", type_="unique")
        batch.drop_column("event_id")
