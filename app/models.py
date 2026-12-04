from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def new_id() -> str:
    return str(uuid4())


class Plant(Base):
    __tablename__ = "plants"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    departments: Mapped[list["Department"]] = relationship(back_populates="plant")


class Department(Base):
    __tablename__ = "departments"
    __table_args__ = (UniqueConstraint("plant_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    plant_id: Mapped[int] = mapped_column(ForeignKey("plants.id"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    plant: Mapped[Plant] = relationship(back_populates="departments")


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(160))
    password_hash: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(32), index=True)
    email: Mapped[str | None] = mapped_column(String(254))
    plant_id: Mapped[int | None] = mapped_column(ForeignKey("plants.id"), index=True)
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"), index=True)
    notification_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Machine(Base):
    __tablename__ = "machines"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    machine_number: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    sr_no: Mapped[int | None] = mapped_column(Integer)
    year_of_commissioning: Mapped[str | None] = mapped_column(String(32))
    plant_id: Mapped[int] = mapped_column(ForeignKey("plants.id"), index=True)
    department_id: Mapped[int | None] = mapped_column(ForeignKey("departments.id"), index=True)
    manufacturer: Mapped[str | None] = mapped_column(String(160))
    model: Mapped[str | None] = mapped_column(String(160))
    serial_number: Mapped[str | None] = mapped_column(String(160))
    location: Mapped[str | None] = mapped_column(String(160))
    ranking: Mapped[str | None] = mapped_column(String(16))
    criticality: Mapped[str] = mapped_column(String(24), default="medium")
    status: Mapped[str] = mapped_column(String(24), default="operational")
    qr_token: Mapped[str] = mapped_column(String(64), unique=True, index=True, default=lambda: uuid4().hex)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))


class Phenomenon(Base):
    __tablename__ = "phenomena"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Breakdown(Base):
    __tablename__ = "breakdowns"
    __table_args__ = (
        CheckConstraint("priority IN ('low', 'medium', 'high', 'critical')", name="ck_breakdown_priority"),
        CheckConstraint(
            "status IN ('open', 'acknowledged', 'in_progress', 'restored', 'closed')",
            name="ck_breakdown_status",
        ),
        CheckConstraint(
            "classification IS NULL OR classification IN ('small', 'unplanned')",
            name="ck_breakdown_classification",
        ),
        Index("ix_breakdowns_machine_reported", "machine_id", "reported_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    ticket_number: Mapped[str] = mapped_column(String(40), unique=True, index=True)
    machine_id: Mapped[str] = mapped_column(ForeignKey("machines.id"), index=True)
    phenomenon_id: Mapped[int] = mapped_column(ForeignKey("phenomena.id"))
    reported_by_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    assigned_to_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(100), unique=True)
    priority: Mapped[str] = mapped_column(String(24), index=True)
    description: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(24), default="open", index=True)
    classification: Mapped[str | None] = mapped_column(String(24), index=True)
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))

    machine: Mapped[Machine] = relationship()
    phenomenon: Mapped[Phenomenon] = relationship()
    reporter: Mapped[User] = relationship(foreign_keys=[reported_by_id])
    assigned_to: Mapped[User | None] = relationship(foreign_keys=[assigned_to_id])
    closure: Mapped["BreakdownClosure | None"] = relationship(back_populates="breakdown", uselist=False)


class BreakdownEvent(Base):
    __tablename__ = "breakdown_events"
    __table_args__ = (Index("ix_breakdown_events_ticket_time", "breakdown_id", "occurred_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    breakdown_id: Mapped[str] = mapped_column(ForeignKey("breakdowns.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    event_type: Mapped[str] = mapped_column(String(32))
    previous_status: Mapped[str | None] = mapped_column(String(24))
    new_status: Mapped[str | None] = mapped_column(String(24))
    notes: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    user: Mapped[User] = relationship()


class BreakdownClosure(Base):
    __tablename__ = "breakdown_closures"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    breakdown_id: Mapped[str] = mapped_column(ForeignKey("breakdowns.id"), unique=True)
    confirmed_reason: Mapped[str] = mapped_column(Text)
    root_cause: Mapped[str] = mapped_column(Text)
    corrective_action: Mapped[str] = mapped_column(Text)
    preventive_action: Mapped[str | None] = mapped_column(Text)
    discipline: Mapped[str] = mapped_column(String(32))
    handover_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    remarks: Mapped[str | None] = mapped_column(Text)
    breakdown: Mapped[Breakdown] = relationship(back_populates="closure")


class Attendance(Base):
    __tablename__ = "attendances"
    __table_args__ = (Index("ix_attendances_ticket_time", "breakdown_id", "attended_at"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    breakdown_id: Mapped[str] = mapped_column(ForeignKey("breakdowns.id", ondelete="CASCADE"), index=True)
    technician_id: Mapped[str] = mapped_column(ForeignKey("users.id"))
    attended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)
    technician: Mapped[User] = relationship()


class SparePart(Base):
    __tablename__ = "spare_parts"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    part_number: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(160))
    unit: Mapped[str] = mapped_column(String(32), default="each")
    current_stock: Mapped[int] = mapped_column(Integer, default=0)
    minimum_stock: Mapped[int] = mapped_column(Integer, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class SpareConsumption(Base):
    __tablename__ = "spare_consumptions"
    __table_args__ = (UniqueConstraint("breakdown_id", "spare_part_id"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    breakdown_id: Mapped[str] = mapped_column(ForeignKey("breakdowns.id"), index=True)
    spare_part_id: Mapped[str] = mapped_column(ForeignKey("spare_parts.id"))
    quantity: Mapped[int] = mapped_column(Integer)
    unit: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    spare_part: Mapped[SparePart] = relationship()


class SpareStockTransaction(Base):
    __tablename__ = "spare_stock_transactions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    spare_part_id: Mapped[str] = mapped_column(ForeignKey("spare_parts.id"), index=True)
    breakdown_id: Mapped[str | None] = mapped_column(ForeignKey("breakdowns.id"), index=True)
    actor_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"))
    quantity_delta: Mapped[int] = mapped_column(Integer)
    reason: Mapped[str] = mapped_column(String(80))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    breakdown_id: Mapped[str] = mapped_column(ForeignKey("breakdowns.id"), index=True)
    recipient_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    channel: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(24))
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)
    recipient: Mapped[User] = relationship()
    breakdown: Mapped[Breakdown] = relationship()


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    actor_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    action: Mapped[str] = mapped_column(String(80), index=True)
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[str] = mapped_column(String(64), index=True)
    details: Mapped[str | None] = mapped_column(Text)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
