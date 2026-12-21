from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID, uuid4

from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class Role(StrEnum):
    PHARMACIST = "pharmacist"
    MANAGER = "manager"


class PouchStatus(StrEnum):
    LEARNING = "learning"
    MATCH = "match"
    ANOMALY = "anomaly"
    UNREADABLE = "unreadable"
    PATTERN_UNCONFIRMED = "pattern_unconfirmed"


class ReviewDecision(StrEnum):
    CONFIRMED_ERROR = "confirmed_error"
    FALSE_ALARM = "false_alarm"
    UNVERIFIABLE = "unverifiable"


class PouchErrorType(StrEnum):
    MISSING = "missing"
    EXTRA = "extra"
    WRONG_DRUG = "wrong-drug"
    FOREIGN = "foreign"
    PACKAGING = "packaging"
    OTHER = "other"


class Account(Base):
    __tablename__ = "accounts"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    display_name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True)


class Pharmacy(Base):
    __tablename__ = "pharmacies"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str] = mapped_column(String(120))
    inspection_seq: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))


class InspectionFeedEvent(Base):
    __tablename__ = "inspection_feed_events"

    pharmacy_id: Mapped[UUID] = mapped_column(
        ForeignKey("pharmacies.id", ondelete="CASCADE"), primary_key=True
    )
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)


class Membership(Base):
    __tablename__ = "pharmacy_memberships"
    __table_args__ = (
        CheckConstraint("role IN ('pharmacist', 'manager')", name="ck_membership_role"),
    )

    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), primary_key=True)
    pharmacy_id: Mapped[UUID] = mapped_column(ForeignKey("pharmacies.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(24))


class LoginSession(Base):
    __tablename__ = "login_sessions"

    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    account_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    selected_pharmacy_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("pharmacies.id", ondelete="SET NULL")
    )


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (
        UniqueConstraint("pharmacy_id", "name", name="uq_device_pharmacy_name"),
        Index("ix_devices_pharmacy_heartbeat", "pharmacy_id", "heartbeat_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    pharmacy_id: Mapped[UUID] = mapped_column(ForeignKey("pharmacies.id"))
    name: Mapped[str] = mapped_column(String(120))
    edge_token_hash: Mapped[str | None] = mapped_column(String(64))
    telemetry: Mapped[dict | None] = mapped_column(JSON(none_as_null=True))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    heartbeat_expired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    offline_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    desired_camera_id: Mapped[str | None] = mapped_column(String(160))


class InspectionSession(Base):
    __tablename__ = "inspection_sessions"
    __table_args__ = (
        Index(
            "uq_inspection_open_device",
            "device_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
            sqlite_where=text("ended_at IS NULL"),
        ),
        Index("ix_inspection_device_started", "device_id", "started_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    device_id: Mapped[UUID] = mapped_column(ForeignKey("devices.id"))
    started_by: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pattern: Mapped[list[int] | None] = mapped_column(JSON(none_as_null=True))
    pattern_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Pouch(Base):
    __tablename__ = "pouches"
    __table_args__ = (
        UniqueConstraint("session_id", "sequence_number", name="uq_pouch_session_sequence"),
        CheckConstraint("sequence_number > 0", name="ck_pouch_positive_sequence"),
        CheckConstraint("detected_count >= 0", name="ck_pouch_nonnegative_count"),
        CheckConstraint(
            "status IN ('learning', 'match', 'anomaly', 'unreadable', 'pattern_unconfirmed')",
            name="ck_pouch_status",
        ),
        Index("ix_pouches_received", "received_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    session_id: Mapped[UUID] = mapped_column(ForeignKey("inspection_sessions.id"))
    sequence_number: Mapped[int]
    detected_count: Mapped[int | None]
    expected_count: Mapped[int | None]
    status: Mapped[str] = mapped_column(String(24))
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unreadable_reason: Mapped[str | None] = mapped_column(String(32))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_decision: Mapped[str | None] = mapped_column(String(24))


pouch_capture_time = func.coalesce(Pouch.captured_at, Pouch.received_at)
Index("ix_pouches_capture_time", pouch_capture_time, Pouch.id)


class PouchImage(Base):
    __tablename__ = "pouch_images"
    __table_args__ = (
        CheckConstraint("view IN ('top', 'bottom')", name="ck_pouch_image_view"),
        CheckConstraint(
            "masking_status IN ('ok', 'failed', 'unknown')", name="ck_pouch_image_masking"
        ),
        CheckConstraint(
            "(masking_status = 'ok') = (content IS NOT NULL)", name="ck_pouch_image_content"
        ),
    )

    pouch_id: Mapped[UUID] = mapped_column(
        ForeignKey("pouches.id", ondelete="CASCADE"), primary_key=True
    )
    view: Mapped[str] = mapped_column(String(6), primary_key=True)
    masking_status: Mapped[str] = mapped_column(String(7))
    detected_count: Mapped[int | None]
    detections: Mapped[list[dict]] = mapped_column(JSON)
    content: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)


class PouchReview(Base):
    __tablename__ = "pouch_reviews"
    __table_args__ = (
        Index("ix_pouch_reviews_history", "pouch_id", "created_at", "id"),
        UniqueConstraint(
            "pouch_id", "reviewer_id", "idempotency_key", name="uq_pouch_review_request"
        ),
        CheckConstraint(
            "decision IN ('confirmed_error', 'false_alarm', 'unverifiable')",
            name="ck_pouch_review_decision",
        ),
        CheckConstraint(
            "NOT action_completed OR decision = 'confirmed_error'",
            name="ck_pouch_review_action",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    pouch_id: Mapped[UUID] = mapped_column(ForeignKey("pouches.id"))
    reviewer_id: Mapped[UUID] = mapped_column(ForeignKey("accounts.id"))
    decision: Mapped[str] = mapped_column(String(24))
    action_completed: Mapped[bool] = mapped_column(default=False)
    note: Mapped[str | None] = mapped_column(String(1000))
    error_type: Mapped[str | None] = mapped_column(String(24))
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    request_version: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
