"""
GateKeeper AI - Alert Management Service.

Provides database-backed security alert creation, retrieval, filtering,
unread counts, and read-status management.

Supports blacklist violations, unknown vehicles, expired passes, invalid QR
codes, and system events. Duplicate alerts are suppressed within a short
time window where practical.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func
from sqlalchemy.exc import SQLAlchemyError

from database.database import db
from database.models import Alert

logger = logging.getLogger(__name__)

ALERT_TYPES = frozenset(
    {
        "BLACKLISTED_VEHICLE",
        "UNKNOWN_VEHICLE",
        "EXPIRED_PASS",
        "INVALID_QR",
        "SYSTEM",
    }
)

SEVERITIES = frozenset({"critical", "high", "medium", "low"})

DEFAULT_RECENT_LIMIT = 20
DEFAULT_UNREAD_LIMIT = 50
MAX_ALERT_LIMIT = 500

# Suppress identical alerts created within this interval.
DUPLICATE_WINDOW_SECONDS = 30


def _normalize_alert_type(alert_type: str) -> str:
    """Validate and normalize an alert type."""
    if not isinstance(alert_type, str):
        raise ValueError("alert_type must be a string.")

    normalized = alert_type.strip().upper()

    if normalized not in ALERT_TYPES:
        raise ValueError(
            f"Unsupported alert type. Allowed types: {', '.join(sorted(ALERT_TYPES))}."
        )

    return normalized


def _normalize_severity(severity: str) -> str:
    """Validate and normalize an alert severity."""
    if not isinstance(severity, str):
        raise ValueError("severity must be a string.")

    normalized = severity.strip().lower()

    if normalized not in SEVERITIES:
        raise ValueError(
            f"Unsupported severity. Allowed values: {', '.join(sorted(SEVERITIES))}."
        )

    return normalized


def _normalize_limit(limit: int, default: int) -> int:
    """Validate a result limit and cap it to a safe maximum."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError("limit must be an integer.")

    if limit <= 0:
        return default

    return min(limit, MAX_ALERT_LIMIT)


def _now_naive_utc() -> datetime:
    """Return the current UTC timestamp as a naive datetime."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _alert_to_dict(alert: Alert) -> dict[str, Any]:
    """Serialize an alert using only the existing model fields."""
    return {
        "id": alert.id,
        "alert_type": alert.alert_type,
        "title": alert.title,
        "message": alert.message,
        "severity": alert.severity,
        "vehicle_number": alert.vehicle_number,
        "visitor_name": alert.visitor_name,
        "is_read": alert.is_read,
        "created_at": alert.created_at,
    }


def _error_response(message: str) -> dict[str, Any]:
    """Build a consistent failed-operation response."""
    return {
        "success": False,
        "message": message,
        "alert": None,
    }


def create_alert(
    alert_type: str,
    title: str,
    message: str,
    severity: str = "medium",
    vehicle_number: str | None = None,
    visitor_name: str | None = None,
) -> dict[str, Any]:
    """
    Create and persist a security alert.

    Identical unread alerts with the same type, title, message, severity,
    vehicle number, and visitor name are suppressed when an equivalent alert
    already exists inside the configured duplicate window.

    Returns:
        A dictionary containing success, message, and alert.
    """
    try:
        normalized_type = _normalize_alert_type(alert_type)
        normalized_severity = _normalize_severity(severity)

        if not isinstance(title, str) or not title.strip():
            return _error_response("Alert title is required.")

        if not isinstance(message, str) or not message.strip():
            return _error_response("Alert message is required.")

        title = title.strip()
        message = message.strip()

        if vehicle_number is not None:
            if not isinstance(vehicle_number, str):
                return _error_response("vehicle_number must be a string or None.")
            vehicle_number = vehicle_number.strip() or None

        if visitor_name is not None:
            if not isinstance(visitor_name, str):
                return _error_response("visitor_name must be a string or None.")
            visitor_name = visitor_name.strip() or None

        now = _now_naive_utc()
        cutoff = now - timedelta(seconds=DUPLICATE_WINDOW_SECONDS)

        # Duplicate suppression is intentionally best-effort. Concurrent
        # requests can still race without a database uniqueness constraint.
        duplicate_query = Alert.query.filter(
            Alert.alert_type == normalized_type,
            Alert.title == title,
            Alert.message == message,
            Alert.severity == normalized_severity,
            Alert.is_read.is_(False),
            Alert.created_at >= cutoff,
        )

        if vehicle_number is None:
            duplicate_query = duplicate_query.filter(
                Alert.vehicle_number.is_(None)
            )
        else:
            duplicate_query = duplicate_query.filter(
                Alert.vehicle_number == vehicle_number
            )

        if visitor_name is None:
            duplicate_query = duplicate_query.filter(
                Alert.visitor_name.is_(None)
            )
        else:
            duplicate_query = duplicate_query.filter(
                Alert.visitor_name == visitor_name
            )

        duplicate = duplicate_query.order_by(
            Alert.created_at.desc(),
            Alert.id.desc(),
        ).first()

        if duplicate is not None:
            return {
                "success": True,
                "message": "An identical recent alert already exists.",
                "alert": _alert_to_dict(duplicate),
            }

        alert = Alert(
            alert_type=normalized_type,
            title=title,
            message=message,
            severity=normalized_severity,
            vehicle_number=vehicle_number,
            visitor_name=visitor_name,
            is_read=False,
        )

        db.session.add(alert)
        db.session.commit()

        return {
            "success": True,
            "message": "Alert created successfully.",
            "alert": _alert_to_dict(alert),
        }

    except ValueError as exc:
        return _error_response(str(exc))

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while creating a security alert.")
        return _error_response("Database error while creating the alert.")

    except Exception:
        db.session.rollback()
        logger.exception("Unexpected error while creating a security alert.")
        return _error_response("Unexpected error while creating the alert.")


def get_recent_alerts(limit: int = DEFAULT_RECENT_LIMIT) -> list[Alert]:
    """
    Retrieve the most recent alerts, newest first.

    Returns an empty list if the query fails or the limit is invalid.
    """
    try:
        safe_limit = _normalize_limit(limit, DEFAULT_RECENT_LIMIT)

        return (
            Alert.query.order_by(
                Alert.created_at.desc(),
                Alert.id.desc(),
            )
            .limit(safe_limit)
            .all()
        )

    except ValueError:
        logger.warning("Invalid limit supplied to get_recent_alerts.")
        return []

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while retrieving recent alerts.")
        return []

    except Exception:
        db.session.rollback()
        logger.exception("Unexpected error while retrieving recent alerts.")
        return []


def get_unread_alerts(limit: int = DEFAULT_UNREAD_LIMIT) -> list[Alert]:
    """
    Retrieve unread alerts, newest first.

    Returns an empty list if the query fails or the limit is invalid.
    """
    try:
        safe_limit = _normalize_limit(limit, DEFAULT_UNREAD_LIMIT)

        return (
            Alert.query.filter(Alert.is_read.is_(False))
            .order_by(
                Alert.created_at.desc(),
                Alert.id.desc(),
            )
            .limit(safe_limit)
            .all()
        )

    except ValueError:
        logger.warning("Invalid limit supplied to get_unread_alerts.")
        return []

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while retrieving unread alerts.")
        return []

    except Exception:
        db.session.rollback()
        logger.exception("Unexpected error while retrieving unread alerts.")
        return []


def count_unread_alerts() -> int:
    """Return the number of unread alerts."""
    try:
        return int(
            db.session.query(func.count(Alert.id))
            .filter(Alert.is_read.is_(False))
            .scalar()
            or 0
        )

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while counting unread alerts.")
        return 0

    except Exception:
        db.session.rollback()
        logger.exception("Unexpected error while counting unread alerts.")
        return 0


def mark_alert_read(alert_id: int) -> dict[str, Any]:
    """
    Mark one alert as read and commit the change.

    Returns:
        A dictionary containing success, message, and alert.
    """
    try:
        if isinstance(alert_id, bool) or not isinstance(alert_id, int):
            return _error_response("alert_id must be an integer.")

        if alert_id <= 0:
            return _error_response("alert_id must be positive.")

        alert = db.session.get(Alert, alert_id)

        if alert is None:
            return _error_response("Alert not found.")

        if alert.is_read:
            return {
                "success": True,
                "message": "Alert is already marked as read.",
                "alert": _alert_to_dict(alert),
            }

        alert.is_read = True
        db.session.commit()

        return {
            "success": True,
            "message": "Alert marked as read.",
            "alert": _alert_to_dict(alert),
        }

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while marking alert as read.")
        return _error_response("Database error while updating the alert.")

    except Exception:
        db.session.rollback()
        logger.exception("Unexpected error while marking alert as read.")
        return _error_response("Unexpected error while updating the alert.")


def mark_all_alerts_read() -> dict[str, Any]:
    """
    Mark all currently unread alerts as read.

    Returns:
        A dictionary containing success, message, and updated count.
    """
    try:
        updated_count = (
            Alert.query.filter(Alert.is_read.is_(False)).update(
                {Alert.is_read: True},
                synchronize_session="fetch",
            )
        )

        db.session.commit()

        return {
            "success": True,
            "message": "Unread alerts marked as read.",
            "updated_count": int(updated_count),
        }

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while marking all alerts as read.")
        return {
            "success": False,
            "message": "Database error while updating alerts.",
            "updated_count": 0,
        }

    except Exception:
        db.session.rollback()
        logger.exception("Unexpected error while marking all alerts as read.")
        return {
            "success": False,
            "message": "Unexpected error while updating alerts.",
            "updated_count": 0,
        }


def get_alerts_by_severity(severity: str) -> list[Alert]:
    """
    Retrieve alerts matching a severity, newest first.

    Valid severities are critical, high, medium, and low.
    """
    try:
        normalized_severity = _normalize_severity(severity)

        return (
            Alert.query.filter(
                func.lower(Alert.severity) == normalized_severity
            )
            .order_by(
                Alert.created_at.desc(),
                Alert.id.desc(),
            )
            .all()
        )

    except ValueError:
        logger.warning("Invalid severity supplied to get_alerts_by_severity.")
        return []

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while filtering alerts by severity.")
        return []

    except Exception:
        db.session.rollback()
        logger.exception("Unexpected error while filtering alerts by severity.")
        return []


def get_alerts_by_type(alert_type: str) -> list[Alert]:
    """
    Retrieve alerts matching an alert type, newest first.

    Valid types are BLACKLISTED_VEHICLE, UNKNOWN_VEHICLE, EXPIRED_PASS,
    INVALID_QR, and SYSTEM.
    """
    try:
        normalized_type = _normalize_alert_type(alert_type)

        return (
            Alert.query.filter(
                func.upper(Alert.alert_type) == normalized_type
            )
            .order_by(
                Alert.created_at.desc(),
                Alert.id.desc(),
            )
            .all()
        )

    except ValueError:
        logger.warning("Invalid alert type supplied to get_alerts_by_type.")
        return []

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while filtering alerts by type.")
        return []

    except Exception:
        db.session.rollback()
        logger.exception("Unexpected error while filtering alerts by type.")
        return []