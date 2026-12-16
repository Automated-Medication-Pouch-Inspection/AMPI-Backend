"""Store a resumable inspection feed per pharmacy."""

import sqlalchemy as sa
from alembic import op

revision = "0003_inspection_feed"
down_revision = "0002_session_pharmacy"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "pharmacies",
        sa.Column("inspection_seq", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "inspection_sessions", sa.Column("pattern_confirmed_at", sa.DateTime(timezone=True))
    )
    op.create_table(
        "inspection_feed_events",
        sa.Column(
            "pharmacy_id",
            sa.Uuid(),
            sa.ForeignKey("pharmacies.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("seq", sa.BigInteger(), primary_key=True),
        sa.Column("payload", sa.JSON(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("inspection_feed_events")
    op.drop_column("inspection_sessions", "pattern_confirmed_at")
    op.drop_column("pharmacies", "inspection_seq")
