"""Store error categories and request identity for browser judgments."""

import sqlalchemy as sa
from alembic import op

revision = "0004_review_contract"
down_revision = "0003_inspection_feed"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("pouch_reviews", sa.Column("error_type", sa.String(24)))
    op.add_column("pouch_reviews", sa.Column("idempotency_key", sa.String(128)))
    op.add_column("pouch_reviews", sa.Column("request_version", sa.Integer()))
    op.create_unique_constraint(
        "uq_pouch_review_request", "pouch_reviews", ["pouch_id", "reviewer_id", "idempotency_key"]
    )


def downgrade() -> None:
    op.drop_constraint("uq_pouch_review_request", "pouch_reviews", type_="unique")
    op.drop_column("pouch_reviews", "request_version")
    op.drop_column("pouch_reviews", "idempotency_key")
    op.drop_column("pouch_reviews", "error_type")
