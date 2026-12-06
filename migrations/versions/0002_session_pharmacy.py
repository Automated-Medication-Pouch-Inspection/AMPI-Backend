"""Store the selected pharmacy for browser sessions."""

import sqlalchemy as sa
from alembic import op

revision = "0002_session_pharmacy"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("login_sessions", sa.Column("selected_pharmacy_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_login_sessions_selected_pharmacy",
        "login_sessions",
        "pharmacies",
        ["selected_pharmacy_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_login_sessions_selected_pharmacy", "login_sessions", type_="foreignkey")
    op.drop_column("login_sessions", "selected_pharmacy_id")
