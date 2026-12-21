"""Store Edge credentials, connection status and camera selection."""

import sqlalchemy as sa
from alembic import op

revision = "0006_edge_devices"
down_revision = "0005_pouch_images"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("devices", sa.Column("edge_token_hash", sa.String(64)))
    op.add_column("devices", sa.Column("telemetry", sa.JSON(none_as_null=True)))
    op.add_column("devices", sa.Column("heartbeat_at", sa.DateTime(timezone=True)))
    op.add_column("devices", sa.Column("heartbeat_expired_at", sa.DateTime(timezone=True)))
    op.add_column("devices", sa.Column("offline_since", sa.DateTime(timezone=True)))
    op.add_column("devices", sa.Column("desired_camera_id", sa.String(160)))
    op.create_index("ix_devices_pharmacy_heartbeat", "devices", ["pharmacy_id", "heartbeat_at"])


def downgrade() -> None:
    op.drop_index("ix_devices_pharmacy_heartbeat", table_name="devices")
    op.drop_column("devices", "desired_camera_id")
    op.drop_column("devices", "offline_since")
    op.drop_column("devices", "heartbeat_expired_at")
    op.drop_column("devices", "heartbeat_at")
    op.drop_column("devices", "telemetry")
    op.drop_column("devices", "edge_token_hash")
