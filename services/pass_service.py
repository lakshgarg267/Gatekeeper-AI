"""
GateKeeper AI - Pass Management Service.

Provides secure gate pass creation, QR token management, validity checking,
revocation, expiration, and database retrieval.

Database transactions are managed by this service. Flask routes, camera
initialization, OCR processing, and access-control decisions based on
external verification are intentionally handled elsewhere.
"""

from __future__ import annotations

import logging
import secrets
from datetime import datetime, timezone
from typing import Any

from flask import current_app, has_app_context
from sqlalchemy import case, func, or_, update
from sqlalchemy.exc import SQLAlchemyError

from database.database import db
from database.models import Blacklist, Pass, Vehicle, Visitor
from services.qr_service import (
    delete_qr_code,
    generate_qr_code,
    generate_qr_token,
)

logger = logging.getLogger(__name__)

PASS_STATUS_ACTIVE = "active"
PASS_STATUS_EXPIRED = "expired"
PASS_STATUS_REVOKED = "revoked"
PASS_STATUS_USED = "used"

VEHICLE_STATUS_ACTIVE = "active"
VEHICLE_STATUS_INACTIVE = "inactive"
VEHICLE_STATUS_BLACKLISTED = "blacklisted"

BLACKLIST_STATUS_ACTIVE = "active"

DATETIME_FORMAT_ERROR = (
    "Datetime must be a datetime object or a valid ISO 8601 string."
)


def _parse_datetime(value: datetime | str, field_name: str) -> datetime:
    """
    Parse a datetime object or ISO 8601 string into a naive datetime.

    The database models use naive datetimes. Aware values are converted to
    UTC and stripped of timezone information so all stored and compared
    values follow the same convention.
    """
    if isinstance(value, str):
        normalized = value.strip()

        if not normalized:
            raise ValueError(f"{field_name} cannot be empty.")

        try:
            parsed = datetime.fromisoformat(
                normalized.replace("Z", "+00:00")
            )
        except ValueError as exc:
            raise ValueError(
                f"{field_name}: {DATETIME_FORMAT_ERROR}"
            ) from exc

    elif isinstance(value, datetime):
        parsed = value

    else:
        raise ValueError(f"{field_name}: {DATETIME_FORMAT_ERROR}")

    if parsed.tzinfo is not None and parsed.utcoffset() is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)

    return parsed


def _now_naive_utc() -> datetime:
    """Return the current UTC time as a naive datetime."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _get_current_time() -> datetime:
    """
    Return the application's current naive UTC time.

    The helper intentionally avoids introducing a dependency on a particular
    Flask configuration setting.
    """
    return _now_naive_utc()


def _normalize_status(value: Any) -> str:
    """Normalize a model status for case-insensitive comparison."""
    if value is None:
        return ""

    return str(value).strip().lower()


def _vehicle_is_blacklisted(vehicle: Vehicle) -> bool:
    """
    Check vehicle status and active blacklist records.

    A vehicle is considered blacklisted if its own status indicates this
    condition or a matching active blacklist record exists.
    """
    vehicle_number = getattr(vehicle, "vehicle_number", None)

    if _normalize_status(getattr(vehicle, "status", None)) == (
        VEHICLE_STATUS_BLACKLISTED
    ):
        return True

    if not vehicle_number:
        return False

    query = Blacklist.query.filter(
        db.func.lower(Blacklist.vehicle_number)
        == str(vehicle_number).strip().lower()
    )

    # The model's status field is used without assuming additional columns.
    active_records = query.all()

    for record in active_records:
        status = _normalize_status(getattr(record, "status", None))

        # Treat explicitly active records as active. If a legacy record has
        # no status, fail closed rather than issuing a pass for that vehicle.
        if status == BLACKLIST_STATUS_ACTIVE or not status:
            return True

    return False


def _get_qr_output_dir() -> str | None:
    """Read the configured QR output directory when Flask context exists."""
    if not has_app_context():
        return None

    configured = current_app.config.get("QR_CODE_FOLDER")

    if not configured:
        return None

    return str(configured)


def _rollback_safely() -> None:
    """Attempt to roll back the current database transaction."""
    try:
        db.session.rollback()
    except Exception:
        logger.exception("Failed to roll back the pass database transaction.")


def generate_pass_number() -> str:
    """
    Generate a readable, unpredictable pass identifier.

    Returns:
        An identifier such as GK-A1B2C3D4E5F60718.
    """
    return f"GK-{secrets.token_hex(8).upper()}"


def create_pass(
    visitor_id: int,
    valid_from: datetime | str,
    valid_until: datetime | str,
    vehicle_id: int | None = None,
    pass_number: str | None = None,
    entry_limit: int | None = 1,
    scan_limit: int | None = None,
    gate: str | None = None,
    title: str = "VISITOR PASS",
    institution_name: str | None = None,
    theme: str = "blue",
    layout: str = "standard",
    security_instructions: str | None = None,
    footer: str | None = None,
) -> dict[str, Any]:
    """
    Create a gate pass and its associated secure QR image.

    The QR token is generated independently of the readable pass number and
    stored in Pass.qr_code. The QR image contains only the versioned token
    payload; it does not contain visitor details or authorization decisions.

    Args:
        visitor_id: Existing visitor database ID.
        valid_from: Pass start datetime or ISO 8601 string.
        valid_until: Pass end datetime or ISO 8601 string.
        vehicle_id: Optional existing vehicle database ID.

    Returns:
        A dictionary with success, message, pass_id, pass_number, and qr_path.
    """
    result: dict[str, Any] = {
        "success": False,
        "message": "Pass creation failed.",
        "pass_id": None,
        "pass_number": None,
        "qr_path": None,
    }

    qr_path: str | None = None
    transaction_committed = False

    try:
        if isinstance(visitor_id, bool) or not isinstance(visitor_id, int):
            result["message"] = "Invalid visitor ID."
            return result

        if visitor_id <= 0:
            result["message"] = "Invalid visitor ID."
            return result

        if vehicle_id is not None:
            if (
                isinstance(vehicle_id, bool)
                or not isinstance(vehicle_id, int)
                or vehicle_id <= 0
            ):
                result["message"] = "Invalid vehicle ID."
                return result

        start_time = _parse_datetime(valid_from, "valid_from")
        end_time = _parse_datetime(valid_until, "valid_until")

        if end_time <= start_time:
            result["message"] = (
                "Pass expiration time must be later than its start time."
            )
            return result

        for field_name, limit in (
            ("entry_limit", entry_limit),
            ("scan_limit", scan_limit),
        ):
            if limit is not None and (
                isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
            ):
                result["message"] = f"{field_name} must be a positive integer or unlimited."
                return result

        if pass_number is not None:
            if not isinstance(pass_number, str):
                result["message"] = "Pass number must be text."
                return result
            pass_number = pass_number.strip()
            if not pass_number or len(pass_number) > 100:
                result["message"] = "Pass number must contain 1 to 100 characters."
                return result
            if not all(char.isalnum() or char in "-_" for char in pass_number):
                result["message"] = "Pass number may contain only letters, numbers, hyphens, and underscores."
                return result
            if Pass.query.filter_by(pass_number=pass_number).first():
                result["message"] = "That pass number is already in use."
                return result

        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 120:
            result["message"] = "Pass title is required and must be at most 120 characters."
            return result

        if theme not in {"blue", "green", "purple", "dark"}:
            result["message"] = "Select a supported pass theme."
            return result
        if layout not in {"standard", "compact"}:
            result["message"] = "Select a supported pass layout."
            return result
        for field_name, value, max_length in (
            ("gate", gate, 100),
            ("institution_name", institution_name, 150),
            ("security_instructions", security_instructions, 500),
            ("footer", footer, 200),
        ):
            if value is not None and (
                not isinstance(value, str) or len(value.strip()) > max_length
            ):
                result["message"] = f"{field_name} must be at most {max_length} characters."
                return result

        visitor = db.session.get(Visitor, visitor_id)

        if visitor is None:
            result["message"] = "Visitor not found."
            return result

        vehicle: Vehicle | None = None

        if vehicle_id is not None:
            vehicle = db.session.get(Vehicle, vehicle_id)

            if vehicle is None:
                result["message"] = "Vehicle not found."
                return result

            vehicle_status = _normalize_status(
                getattr(vehicle, "status", None)
            )

            if vehicle_status != VEHICLE_STATUS_ACTIVE:
                result["message"] = (
                    "Pass cannot be created for an inactive or "
                    "blacklisted vehicle."
                )
                return result

            if _vehicle_is_blacklisted(vehicle):
                result["message"] = (
                    "Pass cannot be created for a blacklisted vehicle."
                )
                return result

        pass_number = (pass_number or "").strip() or generate_pass_number()
        qr_token = generate_qr_token()

        # Pass.qr_code must support the full token generated by
        # secrets.token_urlsafe(32), which is 43 characters long.
        # Ensure the database column is sufficiently wide (at least 43
        # characters); never truncate or weaken the token to fit the column.
        #
        # Some databases, including SQLite, do not enforce VARCHAR length
        # limits. Schema compatibility must still be checked in the model.

        pass_obj = Pass(
            pass_number=pass_number,
            visitor_id=visitor_id,
            vehicle_id=vehicle_id,
            qr_code=qr_token,
            valid_from=start_time,
            valid_until=end_time,
            status=PASS_STATUS_ACTIVE,
            entry_limit=entry_limit,
            entries_used=0,
            scan_limit=scan_limit,
            scans_used=0,
            gate=gate.strip() if gate else None,
            title=title.strip(),
            institution_name=institution_name.strip() if institution_name else None,
            theme=theme,
            layout=layout,
            security_instructions=(
                security_instructions.strip() if security_instructions else None
            ),
            footer=footer.strip() if footer else None,
        )

        db.session.add(pass_obj)
        db.session.flush()

        qr_result = generate_qr_code(
            pass_number=pass_number,
            token=qr_token,
            output_dir=_get_qr_output_dir(),
        )

        if not isinstance(qr_result, dict) or not qr_result.get("success"):
            qr_message = (
                qr_result.get("message", "QR generation failed.")
                if isinstance(qr_result, dict)
                else "QR generation returned an invalid result."
            )

            _rollback_safely()
            result["message"] = (
                f"Pass creation failed because QR generation failed: "
                f"{qr_message}"
            )
            return result

        qr_path = qr_result.get("file_path")

        if not isinstance(qr_path, str) or not qr_path.strip():
            _rollback_safely()
            result["message"] = (
                "Pass creation failed because the QR image path was missing."
            )
            return result

        db.session.commit()
        transaction_committed = True

        result.update(
            {
                "success": True,
                "message": "Pass created successfully.",
                "pass_id": pass_obj.id,
                "pass_number": pass_obj.pass_number,
                "qr_path": qr_path,
            }
        )

        return result

    except (TypeError, ValueError) as exc:
        _rollback_safely()
        result["message"] = str(exc)
        return result

    except SQLAlchemyError:
        _rollback_safely()
        logger.exception("Database error while creating a gate pass.")
        result["message"] = "Database error while creating the pass."
        return result

    except Exception:
        _rollback_safely()
        logger.exception("Unexpected error while creating a gate pass.")
        result["message"] = "Unexpected error while creating the pass."
        return result

    finally:
        # A generated QR file must not remain after a failed transaction.
        if qr_path and not transaction_committed:
            try:
                if pass_number:
                    delete_qr_code(
                        pass_number,
                        output_dir=_get_qr_output_dir(),
                    )
            except Exception:
                logger.exception(
                    "Failed to clean up QR image after pass creation failure."
                )


def get_pass(pass_id: int) -> Pass | None:
    """
    Retrieve a pass by its database primary key.

    Args:
        pass_id: Pass primary key.

    Returns:
        The matching Pass object or None.
    """
    try:
        if isinstance(pass_id, bool) or not isinstance(pass_id, int):
            return None

        if pass_id <= 0:
            return None

        return db.session.get(Pass, pass_id)

    except SQLAlchemyError:
        logger.exception("Database error while retrieving pass ID %s.", pass_id)
        return None


def get_pass_by_number(pass_number: str) -> Pass | None:
    """
    Retrieve a pass using its readable pass number.

    The pass number is an identifier, not an authorization secret.
    """
    try:
        if not isinstance(pass_number, str) or not pass_number.strip():
            return None

        return Pass.query.filter_by(
            pass_number=pass_number.strip()
        ).first()

    except SQLAlchemyError:
        logger.exception("Database error while retrieving a pass by number.")
        return None


def check_pass_validity(
    pass_obj: Pass | None,
    at_time: datetime | str | None = None,
) -> dict[str, Any]:
    """
    Check pass status, validity window, and linked vehicle restrictions.

    Args:
        pass_obj: Pass database object to validate.
        at_time: Optional datetime object or ISO 8601 timestamp.

    Returns:
        A dictionary containing valid and reason.

    This check does not mark a pass as used and does not replace the
    verification service's complete authorization and audit workflow.
    """
    def invalid(reason: str) -> dict[str, Any]:
        return {"valid": False, "reason": reason}

    if pass_obj is None:
        return invalid("Pass not found.")

    try:
        status = _normalize_status(getattr(pass_obj, "status", None))

        if status == PASS_STATUS_REVOKED:
            return invalid("Pass has been revoked.")

        if status == PASS_STATUS_USED:
            return invalid("Pass has already been used.")

        if status == PASS_STATUS_EXPIRED:
            return invalid("Pass has expired.")

        if status != PASS_STATUS_ACTIVE:
            return invalid("Pass status is not active.")

        raw_start = getattr(pass_obj, "valid_from", None)
        raw_end = getattr(pass_obj, "valid_until", None)

        if raw_start is None or raw_end is None:
            return invalid("Pass validity window is incomplete.")

        start_time = _parse_datetime(raw_start, "valid_from")
        end_time = _parse_datetime(raw_end, "valid_until")

        if end_time <= start_time:
            return invalid("Pass validity window is invalid.")

        current_time = (
            _get_current_time()
            if at_time is None
            else _parse_datetime(at_time, "at_time")
        )

        if current_time < start_time:
            return invalid("Pass is not yet valid.")

        if current_time >= end_time:
            return invalid("Pass has expired.")

        entry_limit = getattr(pass_obj, "entry_limit", None)
        entries_used = getattr(pass_obj, "entries_used", 0) or 0
        if entry_limit is not None and entries_used >= entry_limit:
            return invalid("Pass entry limit has been exceeded.")

        vehicle_id = getattr(pass_obj, "vehicle_id", None)

        if vehicle_id is not None:
            vehicle = db.session.get(Vehicle, vehicle_id)

            if vehicle is None:
                return invalid("Linked vehicle was not found.")

            vehicle_status = _normalize_status(
                getattr(vehicle, "status", None)
            )

            if vehicle_status != VEHICLE_STATUS_ACTIVE:
                return invalid("Linked vehicle is inactive or blacklisted.")

            if _vehicle_is_blacklisted(vehicle):
                return invalid("Linked vehicle is blacklisted.")

        return {
            "valid": True,
            "reason": "Pass is active and within its validity window.",
        }

    except (TypeError, ValueError) as exc:
        return invalid(f"Invalid pass validity data: {exc}")

    except SQLAlchemyError:
        logger.exception("Database error while checking pass validity.")
        return invalid("Unable to verify pass validity due to a database error.")

    except Exception:
        logger.exception("Unexpected error while checking pass validity.")
        return invalid("Unable to verify pass validity.")


def revoke_pass(pass_id: int) -> dict[str, Any]:
    """
    Revoke an active pass and commit the status change.

    Args:
        pass_id: Database primary key of the pass.

    Returns:
        A dictionary containing success and message.
    """
    result = {
        "success": False,
        "message": "Pass revocation failed.",
    }

    try:
        if isinstance(pass_id, bool) or not isinstance(pass_id, int):
            result["message"] = "Invalid pass ID."
            return result

        if pass_id <= 0:
            result["message"] = "Invalid pass ID."
            return result

        pass_obj = db.session.get(Pass, pass_id)

        if pass_obj is None:
            result["message"] = "Pass not found."
            return result

        status = _normalize_status(getattr(pass_obj, "status", None))

        if status == PASS_STATUS_REVOKED:
            result.update(
                {
                    "success": True,
                    "message": "Pass is already revoked.",
                    "pass_number": pass_obj.pass_number,
                }
            )
            return result

        if status == PASS_STATUS_USED:
            result["message"] = "A used pass cannot be revoked."
            return result

        if status == PASS_STATUS_EXPIRED:
            result["message"] = "An expired pass cannot be revoked."
            return result

        if status != PASS_STATUS_ACTIVE:
            result["message"] = "Pass is not in a revocable state."
            return result

        pass_obj.status = PASS_STATUS_REVOKED
        db.session.commit()

        result.update(
            {
                "success": True,
                "message": "Pass revoked successfully.",
                "pass_number": pass_obj.pass_number,
            }
        )
        return result

    except SQLAlchemyError:
        _rollback_safely()
        logger.exception("Database error while revoking pass ID %s.", pass_id)
        result["message"] = "Database error while revoking the pass."
        return result

    except Exception:
        _rollback_safely()
        logger.exception("Unexpected error while revoking pass ID %s.", pass_id)
        result["message"] = "Unexpected error while revoking the pass."
        return result


def list_passes(
    status: str | None = None,
    visitor_id: int | None = None,
) -> list[Pass]:
    """
    List passes, newest first, with optional status and visitor filters.

    Returns:
        A list of Pass database records. Returns an empty list on database
        errors or invalid filter arguments.
    """
    try:
        query = Pass.query

        if status is not None:
            if not isinstance(status, str) or not status.strip():
                return []

            query = query.filter(
                db.func.lower(Pass.status) == status.strip().lower()
            )

        if visitor_id is not None:
            if (
                isinstance(visitor_id, bool)
                or not isinstance(visitor_id, int)
                or visitor_id <= 0
            ):
                return []

            query = query.filter_by(visitor_id=visitor_id)

        return query.order_by(Pass.created_at.desc(), Pass.id.desc()).all()

    except SQLAlchemyError:
        logger.exception("Database error while listing passes.")
        return []

    except Exception:
        logger.exception("Unexpected error while listing passes.")
        return []


def expire_outdated_passes() -> int:
    """
    Mark active passes whose validity window has elapsed as expired.

    Returns:
        Number of records changed. Returns zero if the operation fails.
    """
    try:
        current_time = _get_current_time()

        expired_count = (
            Pass.query.filter(
                db.func.lower(Pass.status) == PASS_STATUS_ACTIVE,
                Pass.valid_until <= current_time,
            ).update(
                {Pass.status: PASS_STATUS_EXPIRED},
                synchronize_session="fetch",
            )
        )

        db.session.commit()
        return int(expired_count)

    except SQLAlchemyError:
        _rollback_safely()
        logger.exception("Database error while expiring outdated passes.")
        return 0
    except Exception:
        _rollback_safely()
        logger.exception("Unexpected error while expiring outdated passes.")
        return 0


def consume_pass_scan(pass_id: int) -> bool:
    """Atomically count one valid QR scan without exceeding its scan limit."""
    try:
        result = db.session.execute(
            update(Pass)
            .where(
                Pass.id == pass_id,
                Pass.status == PASS_STATUS_ACTIVE,
                or_(
                    Pass.scan_limit.is_(None),
                    func.coalesce(Pass.scans_used, 0) < Pass.scan_limit,
                ),
            )
            .values(scans_used=func.coalesce(Pass.scans_used, 0) + 1)
        )
        db.session.commit()
        return result.rowcount == 1
    except SQLAlchemyError:
        _rollback_safely()
        logger.exception("Database error while recording pass scan.")
        return False


def reserve_pass_entry(pass_id: int) -> bool:
    """Reserve one entry within the current transaction, enforcing its limit."""
    try:
        used = func.coalesce(Pass.entries_used, 0) + 1
        result = db.session.execute(
            update(Pass)
            .where(
                Pass.id == pass_id,
                Pass.status == PASS_STATUS_ACTIVE,
                or_(
                    Pass.entry_limit.is_(None),
                    func.coalesce(Pass.entries_used, 0) < Pass.entry_limit,
                ),
            )
            .values(
                entries_used=used,
                status=case(
                    (
                        Pass.entry_limit.isnot(None)
                        & (used >= Pass.entry_limit),
                        PASS_STATUS_USED,
                    ),
                    else_=Pass.status,
                ),
            )
        )
        db.session.expire_all()
        return result.rowcount == 1
    except SQLAlchemyError:
        _rollback_safely()
        logger.exception("Database error while reserving pass entry.")
        return False
    except Exception:
        _rollback_safely()
        logger.exception("Unexpected error while reserving pass entry.")
        return False