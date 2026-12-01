"""
GateKeeper AI
Database Models Module

Defines the database models for users, visitors, vehicles, passes,
gate logs, blacklists, and security alerts.

The SQLAlchemy instance is imported from database/database.py.
No additional SQLAlchemy instance or Flask application is created here.
"""

import json
from datetime import datetime, timezone

from flask_login import UserMixin
from sqlalchemy import CheckConstraint, Index, UniqueConstraint

from database.database import db


def utc_now():
    """Return the current UTC time as a timezone-aware datetime."""
    return datetime.now(timezone.utc)


class User(UserMixin, db.Model):
    """Admin and security guard accounts."""

    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    email = db.Column(
        db.String(255),
        unique=True,
        index=True,
        nullable=False,
    )
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False, index=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    assigned_gate = db.Column(db.String(100), nullable=True, default="Main Gate")
    permissions = db.Column(
        db.Text,
        nullable=False,
        default='["dashboard","visitor_management","vehicle_management",'
        '"qr_scanning","vehicle_verification","entry_recording",'
        '"exit_recording","alerts","reports","pass_verification"]',
    )
    valid_from = db.Column(db.DateTime(timezone=True), nullable=True)
    valid_until = db.Column(db.DateTime(timezone=True), nullable=True)
    max_scans = db.Column(db.Integer, nullable=True)
    scan_count = db.Column(db.Integer, nullable=False, default=0)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )

    __table_args__ = (
        CheckConstraint(
            "role IN ('admin', 'guard')",
            name="ck_users_valid_role",
        ),
    )

    def __repr__(self):
        return (
            f"<User id={self.id} "
            f"email={self.email!r} role={self.role!r}>"
        )

    def has_permission(self, permission):
        """Check a guard's configured module permission."""
        if self.role == "admin":
            return True
        try:
            allowed = json.loads(self.permissions or "[]")
        except (TypeError, ValueError):
            return False
        return isinstance(allowed, list) and permission in allowed


class Visitor(db.Model):
    """Visitor details registered at the gate."""

    __tablename__ = "visitors"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, index=True)
    phone = db.Column(db.String(20), nullable=False, index=True)
    email = db.Column(db.String(255), nullable=True, index=True)
    purpose = db.Column(db.String(255), nullable=False)
    photo = db.Column(db.String(500), nullable=True)
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )

    passes = db.relationship(
        "Pass",
        back_populates="visitor",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    gate_logs = db.relationship(
        "GateLog",
        back_populates="visitor",
        passive_deletes=True,
    )

    def __repr__(self):
        return f"<Visitor id={self.id} name={self.name!r}>"


class Vehicle(db.Model):
    """Vehicles registered or tracked by the gate system."""

    __tablename__ = "vehicles"

    id = db.Column(db.Integer, primary_key=True)
    vehicle_number = db.Column(
        db.String(20),
        nullable=False,
        index=True,
    )
    owner_name = db.Column(db.String(120), nullable=False)
    vehicle_type = db.Column(db.String(50), nullable=False)
    status = db.Column(
        db.String(20),
        nullable=False,
        default="active",
        index=True,
    )
    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'inactive', 'blacklisted')",
            name="ck_vehicles_valid_status",
        ),
        Index(
            "ix_vehicles_number_status",
            "vehicle_number",
            "status",
        ),
    )

    passes = db.relationship(
        "Pass",
        back_populates="vehicle",
        passive_deletes=True,
    )

    gate_logs = db.relationship(
        "GateLog",
        back_populates="vehicle",
        passive_deletes=True,
    )

    def __repr__(self):
        return (
            f"<Vehicle id={self.id} "
            f"vehicle_number={self.vehicle_number!r}>"
        )


class Pass(db.Model):
    """Digital gate passes issued to visitors."""

    __tablename__ = "passes"

    id = db.Column(db.Integer, primary_key=True)
    pass_number = db.Column(
        db.String(100),
        unique=True,
        index=True,
        nullable=False,
    )

    visitor_id = db.Column(
        db.Integer,
        db.ForeignKey("visitors.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )

    vehicle_id = db.Column(
        db.Integer,
        db.ForeignKey("vehicles.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    qr_code = db.Column(db.String(500), nullable=True)
    entry_limit = db.Column(db.Integer, nullable=True, default=1)
    entries_used = db.Column(db.Integer, nullable=False, default=0)
    scan_limit = db.Column(db.Integer, nullable=True)
    scans_used = db.Column(db.Integer, nullable=False, default=0)
    gate = db.Column(db.String(100), nullable=True)
    title = db.Column(db.String(120), nullable=False, default="VISITOR PASS")
    institution_name = db.Column(db.String(150), nullable=True)
    theme = db.Column(db.String(20), nullable=False, default="blue")
    layout = db.Column(db.String(20), nullable=False, default="standard")
    security_instructions = db.Column(db.String(500), nullable=True)
    footer = db.Column(db.String(200), nullable=True)

    valid_from = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        index=True,
    )

    valid_until = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        index=True,
    )

    status = db.Column(
        db.String(20),
        nullable=False,
        default="active",
        index=True,
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'expired', 'revoked', 'used')",
            name="ck_passes_valid_status",
        ),
        Index(
            "ix_passes_status_validity",
            "status",
            "valid_from",
            "valid_until",
        ),
    )

    visitor = db.relationship(
        "Visitor",
        back_populates="passes",
    )

    vehicle = db.relationship(
        "Vehicle",
        back_populates="passes",
    )

    def __repr__(self):
        return (
            f"<Pass id={self.id} "
            f"pass_number={self.pass_number!r} "
            f"status={self.status!r}>"
        )


class GateLog(db.Model):
    """Records visitor and vehicle entry and exit activity."""

    __tablename__ = "gate_logs"

    id = db.Column(db.Integer, primary_key=True)

    visitor_id = db.Column(
        db.Integer,
        db.ForeignKey("visitors.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    vehicle_id = db.Column(
        db.Integer,
        db.ForeignKey("vehicles.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    pass_id = db.Column(db.Integer, nullable=True, index=True)
    user_id = db.Column(db.Integer, nullable=True, index=True)
    reason = db.Column(db.String(500), nullable=True)

    vehicle_number = db.Column(db.String(20), nullable=True, index=True)
    gate = db.Column(db.String(100), nullable=False)

    action = db.Column(db.String(10), nullable=False, index=True)

    entry_time = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
        index=True,
    )

    exit_time = db.Column(
        db.DateTime(timezone=True),
        nullable=True,
        index=True,
    )

    verification_method = db.Column(
        db.String(20),
        nullable=False,
        default="MANUAL",
    )

    status = db.Column(
        db.String(30),
        nullable=False,
        default="approved",
        index=True,
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )

    __table_args__ = (
        CheckConstraint(
            "UPPER(action) IN ('ENTRY', 'EXIT')",
            name="ck_gate_logs_valid_action",
        ),
        CheckConstraint(
            "UPPER(verification_method) IN ('QR', 'MANUAL', 'ANPR')",
            name="ck_gate_logs_valid_verification",
        ),
        Index(
            "ix_gate_logs_action_created",
            "action",
            "created_at",
        ),
    )

    visitor = db.relationship(
        "Visitor",
        back_populates="gate_logs",
    )

    vehicle = db.relationship(
        "Vehicle",
        back_populates="gate_logs",
    )

    def __repr__(self):
        return (
            f"<GateLog id={self.id} "
            f"action={self.action!r} "
            f"vehicle_number={self.vehicle_number!r}>"
        )


class Blacklist(db.Model):
    """Vehicles or persons flagged for security purposes."""

    __tablename__ = "blacklists"

    id = db.Column(db.Integer, primary_key=True)

    vehicle_number = db.Column(
        db.String(20),
        nullable=False,
        index=True,
    )

    person_name = db.Column(
        db.String(120),
        nullable=True,
        index=True,
    )

    reason = db.Column(db.Text, nullable=False)

    status = db.Column(
        db.String(20),
        nullable=False,
        default="active",
        index=True,
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'inactive')",
            name="ck_blacklists_valid_status",
        ),
        Index(
            "ix_blacklists_vehicle_status",
            "vehicle_number",
            "status",
        ),
    )

    def __repr__(self):
        return (
            f"<Blacklist id={self.id} "
            f"vehicle_number={self.vehicle_number!r} "
            f"status={self.status!r}>"
        )


class Alert(db.Model):
    """Security alerts generated by the gate management system."""

    __tablename__ = "alerts"

    id = db.Column(db.Integer, primary_key=True)

    alert_type = db.Column(
        db.String(50),
        nullable=False,
        default="SYSTEM",
        index=True,
    )

    title = db.Column(db.String(150), nullable=False)
    message = db.Column(db.Text, nullable=False)

    severity = db.Column(
        db.String(20),
        nullable=False,
        default="medium",
        index=True,
    )

    vehicle_number = db.Column(
        db.String(20),
        nullable=True,
        index=True,
    )

    visitor_name = db.Column(
        db.String(120),
        nullable=True,
        index=True,
    )

    is_read = db.Column(
        db.Boolean,
        nullable=False,
        default=False,
        index=True,
    )

    created_at = db.Column(
        db.DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        index=True,
    )

    __table_args__ = (
        CheckConstraint(
            "UPPER(alert_type) IN ("
            "'BLACKLISTED_VEHICLE', "
            "'UNKNOWN_VEHICLE', "
            "'EXPIRED_PASS', "
            "'INVALID_QR', "
            "'SYSTEM'"
            ")",
            name="ck_alerts_valid_type",
        ),
        CheckConstraint(
            "LOWER(severity) IN ('low', 'medium', 'high', 'critical')",
            name="ck_alerts_valid_severity",
        ),
        Index(
            "ix_alerts_read_created",
            "is_read",
            "created_at",
        ),
    )

    def __repr__(self):
        return (
            f"<Alert id={self.id} "
            f"alert_type={self.alert_type!r} "
            f"severity={self.severity!r} "
            f"is_read={self.is_read}>"
        )