"""edge command queue for edge-executed discovery

The heartbeat has always been documented as the command channel, but the
commands it returned were recomputed from telemetry on each poll and never
stored. That works for advisory backpressure hints, which are safe to lose
and regenerated 15 seconds later, and fails for work that must actually
happen: a discovery scan issued while a node is restarting simply vanished,
and nothing recorded whether the node ever ran it.

``edge_commands`` is the durable half of that channel. Postgres rather than
the Redis shared store on purpose — deployed Redis runs ``allkeys-lru`` and
may evict any key, while an installer standing in a shop waiting on a scan
needs the request to survive, and the result to stay auditable afterwards.

Indexes added: three, each serving a query that exists.
  * ``ix_edge_commands_dispatch`` — the heartbeat claim
    (``node_id``, ``status``, ``created_at``), on the hottest path in the
    system: every node, every 15 seconds.
  * ``ix_edge_commands_job`` — folding results into the polled discovery job.
  * ``ix_edge_commands_org`` — tenant-scoped operator listings.

Purely additive: one new table, no existing table altered, so the downgrade
is a clean drop.

Revision ID: c3d81f5a4b21
Revises: b7c14e2f9a03
Create Date: 2026-08-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

from app.core.database import GUID, JSONBType, UTCDateTime

revision: str = "c3d81f5a4b21"
down_revision: str | None = "b7c14e2f9a03"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "edge_commands",
        sa.Column("id", GUID(), primary_key=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.Column(
            "org_id",
            GUID(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("site_id", GUID(), nullable=False),
        sa.Column(
            "node_id",
            GUID(),
            sa.ForeignKey("edge_nodes.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("payload", JSONBType, nullable=True),
        sa.Column("result", JSONBType, nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("job_id", GUID(), nullable=True),
        sa.Column("requested_by", GUID(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("dispatched_at", UTCDateTime(), nullable=True),
        sa.Column("completed_at", UTCDateTime(), nullable=True),
        # NOT NULL: a command with no expiry could execute long after the
        # installer left the site.
        sa.Column("expires_at", UTCDateTime(), nullable=False),
    )

    op.create_index(
        "ix_edge_commands_dispatch",
        "edge_commands",
        ["node_id", "status", "created_at"],
        unique=False,
    )
    op.create_index("ix_edge_commands_job", "edge_commands", ["job_id"], unique=False)
    op.create_index("ix_edge_commands_org", "edge_commands", ["org_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_edge_commands_org", table_name="edge_commands")
    op.drop_index("ix_edge_commands_job", table_name="edge_commands")
    op.drop_index("ix_edge_commands_dispatch", table_name="edge_commands")
    op.drop_table("edge_commands")
