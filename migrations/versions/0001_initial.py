"""Create pharmacy accounts and inspection records."""

import sqlalchemy as sa
from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "accounts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("email", sa.String(320), unique=True, nullable=False),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "pharmacies",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
    )
    op.create_table(
        "pharmacy_memberships",
        sa.Column("account_id", sa.Uuid(), sa.ForeignKey("accounts.id"), primary_key=True),
        sa.Column("pharmacy_id", sa.Uuid(), sa.ForeignKey("pharmacies.id"), primary_key=True),
        sa.Column("role", sa.String(24), nullable=False),
        sa.CheckConstraint("role IN ('pharmacist', 'manager')", name="ck_membership_role"),
    )
    op.create_table(
        "login_sessions",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("account_id", sa.Uuid(), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_login_sessions_account_id", "login_sessions", ["account_id"])
    op.create_index("ix_login_sessions_expires_at", "login_sessions", ["expires_at"])
    op.create_table(
        "devices",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("pharmacy_id", sa.Uuid(), sa.ForeignKey("pharmacies.id"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.UniqueConstraint("pharmacy_id", "name", name="uq_device_pharmacy_name"),
    )
    op.create_table(
        "inspection_sessions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("device_id", sa.Uuid(), sa.ForeignKey("devices.id"), nullable=False),
        sa.Column("started_by", sa.Uuid(), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("pattern", sa.JSON(none_as_null=True)),
    )
    op.create_index(
        "uq_inspection_open_device",
        "inspection_sessions",
        ["device_id"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_index(
        "ix_inspection_device_started", "inspection_sessions", ["device_id", "started_at", "id"]
    )
    op.create_table(
        "pouches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("session_id", sa.Uuid(), sa.ForeignKey("inspection_sessions.id"), nullable=False),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("detected_count", sa.Integer()),
        sa.Column("expected_count", sa.Integer()),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.Column("review_decision", sa.String(24)),
        sa.UniqueConstraint("session_id", "sequence_number", name="uq_pouch_session_sequence"),
        sa.CheckConstraint("sequence_number > 0", name="ck_pouch_positive_sequence"),
        sa.CheckConstraint("detected_count >= 0", name="ck_pouch_nonnegative_count"),
        sa.CheckConstraint(
            "status IN ('learning', 'match', 'anomaly', 'unreadable', 'pattern_unconfirmed')",
            name="ck_pouch_status",
        ),
    )
    op.create_index("ix_pouches_received", "pouches", ["received_at", "id"])
    op.create_table(
        "pouch_reviews",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("pouch_id", sa.Uuid(), sa.ForeignKey("pouches.id"), nullable=False),
        sa.Column("reviewer_id", sa.Uuid(), sa.ForeignKey("accounts.id"), nullable=False),
        sa.Column("decision", sa.String(24), nullable=False),
        sa.Column("action_completed", sa.Boolean(), nullable=False),
        sa.Column("note", sa.String(1000)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "decision IN ('confirmed_error', 'false_alarm', 'unverifiable')",
            name="ck_pouch_review_decision",
        ),
        sa.CheckConstraint(
            "NOT action_completed OR decision = 'confirmed_error'",
            name="ck_pouch_review_action",
        ),
    )
    op.create_index("ix_pouch_reviews_history", "pouch_reviews", ["pouch_id", "created_at", "id"])


def downgrade() -> None:
    for table in (
        "pouch_reviews",
        "pouches",
        "inspection_sessions",
        "devices",
        "login_sessions",
        "pharmacy_memberships",
        "pharmacies",
        "accounts",
    ):
        op.drop_table(table)
