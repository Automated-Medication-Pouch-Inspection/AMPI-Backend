"""Store masked camera images and their capture evidence."""

import sqlalchemy as sa
from alembic import op

revision = "0005_pouch_images"
down_revision = "0004_review_contract"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pouches", sa.Column("captured_at", sa.DateTime(timezone=True)))
    op.add_column("pouches", sa.Column("unreadable_reason", sa.String(32)))
    op.create_index(
        "ix_pouches_capture_time", "pouches", [sa.text("COALESCE(captured_at, received_at)"), "id"]
    )
    op.create_table(
        "pouch_images",
        sa.Column(
            "pouch_id", sa.Uuid(), sa.ForeignKey("pouches.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("view", sa.String(6), primary_key=True),
        sa.Column("masking_status", sa.String(7), nullable=False),
        sa.Column("detected_count", sa.Integer()),
        sa.Column("detections", sa.JSON(), nullable=False),
        sa.Column("content", sa.LargeBinary()),
        sa.CheckConstraint("view IN ('top', 'bottom')", name="ck_pouch_image_view"),
        sa.CheckConstraint(
            "masking_status IN ('ok', 'failed', 'unknown')", name="ck_pouch_image_masking"
        ),
        sa.CheckConstraint(
            "(masking_status = 'ok') = (content IS NOT NULL)", name="ck_pouch_image_content"
        ),
    )


def downgrade() -> None:
    op.drop_table("pouch_images")
    op.drop_index("ix_pouches_capture_time", table_name="pouches")
    op.drop_column("pouches", "unreadable_reason")
    op.drop_column("pouches", "captured_at")
