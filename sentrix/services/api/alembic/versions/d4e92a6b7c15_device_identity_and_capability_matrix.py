"""device brand lineage and tri-state capability matrix

Two gaps this closes.

**Brand.** ``devices.manufacturer`` held one string, which forced a choice
between what the customer bought and what the hardware reported. For rebadged
units — a large share of the Indian market — those differ, and overwriting the
customer's brand means their dashboard shows equipment they never purchased.
Splitting into ``brand_purchased`` / ``brand_detected`` / existing
``oem_lineage`` lets all three be true at once, with
``identification_confidence`` and ``identification_evidence`` recording how
the conclusion was reached.

**Capabilities.** ``caps_declared`` / ``caps_effective`` are flat lists, so a
capability is either present or absent — there is no way to say "never
tested". That ambiguity pushes toward treating untested as unsupported, which
understates hardware. ``caps_matrix`` stores the tri-state verdict per
product feature along with the evidence behind it.

Additive only: five nullable columns on an existing table, no backfill, no
default rewrite of existing rows. Existing devices read as unknown identity
and unprobed capabilities, which is accurate — they were onboarded before
anything recorded otherwise.

Revision ID: d4e92a6b7c15
Revises: c3d81f5a4b21
Create Date: 2026-08-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.core.database import JSONBType

revision: str = "d4e92a6b7c15"
down_revision: str | None = "c3d81f5a4b21"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_COLUMNS = (
    "caps_matrix",
    "brand_purchased",
    "brand_detected",
    "identification_confidence",
    "identification_evidence",
)


def upgrade() -> None:
    # Batch mode so the same migration runs on SQLite (tests, edge dev) as on
    # Postgres, matching the convention set by the event-value-chain revision.
    with op.batch_alter_table("devices") as batch:
        batch.add_column(sa.Column("caps_matrix", JSONBType, nullable=True))
        batch.add_column(sa.Column("brand_purchased", sa.String(64), nullable=True))
        batch.add_column(sa.Column("brand_detected", sa.String(64), nullable=True))
        batch.add_column(sa.Column("identification_confidence", sa.Float(), nullable=True))
        batch.add_column(sa.Column("identification_evidence", JSONBType, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("devices") as batch:
        for col in reversed(_COLUMNS):
            batch.drop_column(col)
