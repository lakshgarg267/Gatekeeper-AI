"""
services/log_service.py

Database-backed entry and exit logging for GateKeeper AI.

GateLog convention
------------------
Each GateLog row represents one audit event, and ``action`` identifies that
event as ENTRY or EXIT.

* ENTRY:
    Creates an ENTRY row. ``entry_time`` is populated only when status is
    ALLOWED; denied and pending attempts do not become successful entries.
* Successful EXIT:
    Creates an EXIT audit row with ``exit_time`` populated and links the
    matching active ENTRY logically through visitor/vehicle identifiers.
    The original ENTRY row is preserved and is not modified.
* Denied or pending EXIT:
    Creates an EXIT audit row without setting ``exit_time`` and never closes
    an existing ENTRY.

An active entry is an ALLOWED ENTRY row with a non-null ``entry_time`` for
which no later successful EXIT event matches its visitor/vehicle identity.
Statistics count ENTRY rows as entries and EXIT rows as exits. This ensures
an exit is not counted as a second entry. ``denied`` counts denied audit
events of either action.

Routes must complete guard confirmation and verification before calling
record_entry(..., status="ALLOWED") or record_exit(..., status="ALLOWED").
This service records the supplied decision; it does not independently
authorize entry or open a gate.
"""

from __future__ import annotations

import logging
import re
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

from sqlalchemy import and_, or_
from sqlalchemy.exc import SQLAlchemyError

from database.database import db
from database.models import GateLog


logger = logging.getLogger(__name__)

_VALID_ACTIONS = {"ENTRY", "EXIT"}
_VALID_STATUSES = {"ALLOWED", "DENIED", "PENDING"}
_VALID_VERIFICATION_METHODS = {"QR", "MANUAL", "ANPR"}
_DEFAULT_GATE = "Main Gate"
_MAX_LOG_LIMIT = 500


def _normalize_choice(value: Any, allowed: set[str], field_name: str) -> str:
    """Validate and normalize an action, status, or verification method."""
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string.")

    normalized = value.strip().upper()
    if normalized not in allowed:
        choices = ", ".join(sorted(allowed))
        raise ValueError(f"Invalid {field_name}. Allowed values: {choices}.")

    return normalized


def _normalize_optional_id(value: Any, field_name: str) -> int | None:
    """Validate optional database identifiers without accepting booleans."""
    if value is None:
        return None

    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be a positive integer or None.")

    try:
        normalized = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(
            f"{field_name} must be a positive integer or None."
        ) from exc

    if normalized <= 0 or str(value).strip() != str(normalized):
        raise ValueError(f"{field_name} must be a positive integer or None.")

    return normalized


def _normalize_vehicle_number(value: Any) -> str | None:
    """Normalize a vehicle registration for comparisons and storage."""
    if value is None:
        return None

    if not isinstance(value, str):
        raise ValueError("vehicle_number must be a string or None.")

    normalized = re.sub(r"[^A-Z0-9]", "", value.upper().strip())
    return normalized or None


def _normalize_gate(value: Any) -> str:
    """Validate the gate label."""
    if value is None:
        return _DEFAULT_GATE

    if not isinstance(value, str) or not value.strip():
        raise ValueError("gate must be a non-empty string.")

    return value.strip()


def _utc_now() -> datetime:
    """
    Return a naive UTC datetime for compatibility with common SQLite models.

    The project should use this same naive-UTC convention for GateLog
    timestamps throughout the application.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _as_naive_utc(value: datetime) -> datetime:
    """Normalize an aware or naive datetime to the service's UTC convention."""
    if value.tzinfo is None:
        return value

    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _serialize_log(log: GateLog) -> dict[str, Any]:
    """Convert a GateLog ORM object into a JSON-friendly dictionary."""
    def format_datetime(value: datetime | None) -> str | None:
        return value.isoformat(timespec="seconds") if value is not None else None

    return {
        "id": log.id,
        "visitor_id": log.visitor_id,
        "vehicle_id": log.vehicle_id,
        "vehicle_number": log.vehicle_number,
        "gate": log.gate,
        "action": log.action,
        "entry_time": format_datetime(log.entry_time),
        "exit_time": format_datetime(log.exit_time),
        "verification_method": log.verification_method,
        "status": log.status,
        "created_at": format_datetime(log.created_at),
    }


def _result(
    success: bool,
    message: str,
    log: GateLog | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Build a consistent service response."""
    response: dict[str, Any] = {
        "success": success,
        "message": message,
        "log": _serialize_log(log) if log is not None else None,
    }
    response.update(extra)
    return response


def _same_identity_filter(
    visitor_id: int | None,
    vehicle_id: int | None,
    vehicle_number: str | None,
):
    """
    Build an identity filter for matching an EXIT to an ENTRY.

    Matching uses the strongest available identifiers. If both visitor_id
    and vehicle_id are supplied, both must match. Vehicle number is used
    when a vehicle ID is unavailable.
    """
    conditions = []

    if visitor_id is not None:
        conditions.append(GateLog.visitor_id == visitor_id)

    if vehicle_id is not None:
        conditions.append(GateLog.vehicle_id == vehicle_id)
    elif vehicle_number is not None:
        # Historical records may contain spaces or punctuation. SQL-side
        # matching is exact; normalized matching is performed after query
        # when necessary.
        conditions.append(GateLog.vehicle_number.isnot(None))

    if not conditions:
        return None

    return and_(*conditions)


def _entry_matches_identity(
    entry: GateLog,
    visitor_id: int | None,
    vehicle_id: int | None,
    vehicle_number: str | None,
) -> bool:
    """Check whether an ENTRY belongs to the supplied EXIT identity."""
    if visitor_id is not None and entry.visitor_id != visitor_id:
        return False

    if vehicle_id is not None:
        if entry.vehicle_id != vehicle_id:
            return False
    elif vehicle_number is not None:
        if _normalize_vehicle_number(entry.vehicle_number) != vehicle_number:
            return False

    return True


def _is_entry_closed(entry: GateLog) -> bool:
    """
    Determine whether a successful EXIT already closes this ENTRY.

    A later EXIT must be successful, have an exit timestamp, and match the
    available visitor/vehicle identity. Entries without any identity cannot
    safely be associated with an EXIT and are treated as active until they
    are explicitly resolved.
    """
    query = GateLog.query.filter(
        GateLog.action == "EXIT",
        GateLog.status == "ALLOWED",
        GateLog.exit_time.isnot(None),
    )

    if entry.visitor_id is not None:
        query = query.filter(GateLog.visitor_id == entry.visitor_id)

    if entry.vehicle_id is not None:
        query = query.filter(GateLog.vehicle_id == entry.vehicle_id)
    elif entry.vehicle_number:
        # Keep this broad query for legacy vehicle-number formatting; compare
        # normalized numbers in Python below.
        query = query.filter(GateLog.vehicle_number.isnot(None))

    if entry.visitor_id is None and entry.vehicle_id is None and not entry.vehicle_number:
        return False

    entry_time = entry.entry_time or entry.created_at
    candidates = query.all()

    for exit_log in candidates:
        exit_time = exit_log.exit_time or exit_log.created_at
        if entry_time is not None and exit_time is not None:
            if _as_naive_utc(exit_time) < _as_naive_utc(entry_time):
                continue

        if entry.visitor_id is not None and exit_log.visitor_id != entry.visitor_id:
            continue

        if entry.vehicle_id is not None:
            if exit_log.vehicle_id != entry.vehicle_id:
                continue
        elif entry.vehicle_number:
            if (
                _normalize_vehicle_number(exit_log.vehicle_number)
                != _normalize_vehicle_number(entry.vehicle_number)
            ):
                continue

        return True

    return False


def _find_active_entry(
    visitor_id: int | None,
    vehicle_id: int | None,
    vehicle_number: str | None,
) -> GateLog | None:
    """Find the newest active allowed ENTRY matching the supplied identity."""
    if visitor_id is None and vehicle_id is None and vehicle_number is None:
        return None

    query = GateLog.query.filter(
        GateLog.action == "ENTRY",
        GateLog.status == "ALLOWED",
        GateLog.entry_time.isnot(None),
    )

    if visitor_id is not None:
        query = query.filter(GateLog.visitor_id == visitor_id)

    if vehicle_id is not None:
        query = query.filter(GateLog.vehicle_id == vehicle_id)
    elif vehicle_number is not None:
        query = query.filter(GateLog.vehicle_number.isnot(None))

    candidates = query.order_by(
        GateLog.entry_time.desc(),
        GateLog.id.desc(),
    ).all()

    for entry in candidates:
        if not _entry_matches_identity(
            entry, visitor_id, vehicle_id, vehicle_number
        ):
            continue

        if not _is_entry_closed(entry):
            return entry

    return None


def _find_recent_duplicate(
    action: str,
    visitor_id: int | None,
    vehicle_id: int | None,
    vehicle_number: str | None,
    gate: str,
    verification_method: str,
    status: str,
    now: datetime,
) -> GateLog | None:
    """
    Detect an identical submission within a short window.

    Only identical action, identity, gate, method, and status combinations
    are suppressed. This is best-effort duplicate protection; production
    clients should also use request IDs or database-level idempotency keys
    if strict exactly-once behavior is required.
    """
    cutoff = now - timedelta(seconds=5)

    query = GateLog.query.filter(
        GateLog.action == action,
        GateLog.gate == gate,
        GateLog.verification_method == verification_method,
        GateLog.status == status,
        GateLog.created_at >= cutoff,
    )

    if visitor_id is not None:
        query = query.filter(GateLog.visitor_id == visitor_id)
    else:
        query = query.filter(GateLog.visitor_id.is_(None))

    if vehicle_id is not None:
        query = query.filter(GateLog.vehicle_id == vehicle_id)
    else:
        query = query.filter(GateLog.vehicle_id.is_(None))

    candidates = query.order_by(GateLog.created_at.desc()).all()

    for candidate in candidates:
        if _normalize_vehicle_number(candidate.vehicle_number) == vehicle_number:
            return candidate

    return None


def _record_event(
    action: str,
    visitor_id: int | None,
    vehicle_id: int | None,
    vehicle_number: str | None,
    gate: str,
    verification_method: str,
    status: str,
    pass_id: int | None = None,
    user_id: int | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Validate, deduplicate, and persist one audit event."""
    try:
        action = _normalize_choice(action, _VALID_ACTIONS, "action")
        status = _normalize_choice(status, _VALID_STATUSES, "status")
        verification_method = _normalize_choice(
            verification_method,
            _VALID_VERIFICATION_METHODS,
            "verification_method",
        )
        visitor_id = _normalize_optional_id(visitor_id, "visitor_id")
        vehicle_id = _normalize_optional_id(vehicle_id, "vehicle_id")
        pass_id = _normalize_optional_id(pass_id, "pass_id")
        user_id = _normalize_optional_id(user_id, "user_id")
        vehicle_number = _normalize_vehicle_number(vehicle_number)
        gate = _normalize_gate(gate)
        if reason is not None:
            if not isinstance(reason, str):
                raise ValueError("reason must be a string or None.")
            reason = reason.strip()[:500] or None
    except ValueError as exc:
        return _result(False, str(exc))

    now = _utc_now()

    try:
        duplicate = _find_recent_duplicate(
            action=action,
            visitor_id=visitor_id,
            vehicle_id=vehicle_id,
            vehicle_number=vehicle_number,
            gate=gate,
            verification_method=verification_method,
            status=status,
            now=now,
        )
        if duplicate is not None:
            return _result(
                True,
                "Duplicate submission detected; existing log returned.",
                duplicate,
                duplicate=True,
            )

        if action == "EXIT" and status == "ALLOWED":
            active_entry = _find_active_entry(
                visitor_id=visitor_id,
                vehicle_id=vehicle_id,
                vehicle_number=vehicle_number,
            )
            if active_entry is None:
                # Do not falsely record a successful exit when no active
                # allowed entry can be matched. Preserve an audit record as
                # DENIED, since there is no valid active entry to close.
                status = "DENIED"
                log = GateLog(
                    visitor_id=visitor_id,
                    vehicle_id=vehicle_id,
                    vehicle_number=vehicle_number,
                    pass_id=pass_id,
                    user_id=user_id,
                    reason=reason,
                    gate=gate,
                    action="EXIT",
                    entry_time=None,
                    exit_time=None,
                    verification_method=verification_method,
                    status=status,
                    created_at=now,
                )
                db.session.add(log)
                db.session.commit()
                return _result(
                    False,
                    "No matching active entry found; exit recorded as denied.",
                    log,
                )

            # Store the exit as its own event. Do not alter the historical
            # ENTRY row; active-entry reports derive closure from EXIT logs.
            log = GateLog(
                visitor_id=(
                    visitor_id if visitor_id is not None else active_entry.visitor_id
                ),
                vehicle_id=(
                    vehicle_id if vehicle_id is not None else active_entry.vehicle_id
                ),
                vehicle_number=(
                    vehicle_number
                    if vehicle_number is not None
                    else active_entry.vehicle_number
                ),
                pass_id=pass_id if pass_id is not None else active_entry.pass_id,
                user_id=user_id,
                reason=reason,
                gate=gate,
                action="EXIT",
                entry_time=None,
                exit_time=now,
                verification_method=verification_method,
                status="ALLOWED",
                created_at=now,
            )
        else:
            # A successful ENTRY gets entry_time. A denied or pending attempt
            # is still audited, but is not considered a successful entry.
            log = GateLog(
                visitor_id=visitor_id,
                vehicle_id=vehicle_id,
                vehicle_number=vehicle_number,
                pass_id=pass_id,
                user_id=user_id,
                reason=reason,
                gate=gate,
                action=action,
                entry_time=now if action == "ENTRY" and status == "ALLOWED" else None,
                exit_time=None,
                verification_method=verification_method,
                status=status,
                created_at=now,
            )

        db.session.add(log)
        db.session.commit()

        message = (
            f"{action.title()} recorded successfully."
            if status == "ALLOWED"
            else f"{action.title()} attempt recorded with status {status}."
        )
        return _result(True, message, log)

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while recording %s log.", action)
        return _result(False, "Database error while recording gate log.")
    except Exception:
        db.session.rollback()
        logger.exception("Unexpected error while recording %s log.", action)
        return _result(False, "Unexpected error while recording gate log.")


def record_entry(
    visitor_id=None,
    vehicle_id=None,
    vehicle_number=None,
    gate="Main Gate",
    verification_method="MANUAL",
    status="ALLOWED",
    pass_id=None,
    user_id=None,
    reason=None,
) -> dict:
    """
    Record an ENTRY audit event.

    IMPORTANT: the route layer must perform verification and guard
    confirmation before supplying status="ALLOWED".
    """
    return _record_event(
        action="ENTRY",
        visitor_id=visitor_id,
        vehicle_id=vehicle_id,
        vehicle_number=vehicle_number,
        gate=gate,
        verification_method=verification_method,
        status=status,
        pass_id=pass_id,
        user_id=user_id,
        reason=reason,
    )


def record_exit(
    visitor_id=None,
    vehicle_id=None,
    vehicle_number=None,
    gate="Main Gate",
    verification_method="MANUAL",
    status="ALLOWED",
    pass_id=None,
    user_id=None,
    reason=None,
) -> dict:
    """
    Record an EXIT audit event.

    A successful EXIT is accepted only when a matching active allowed ENTRY
    exists. Denied/pending exits are recorded without closing an entry.
    """
    return _record_event(
        action="EXIT",
        visitor_id=visitor_id,
        vehicle_id=vehicle_id,
        vehicle_number=vehicle_number,
        gate=gate,
        verification_method=verification_method,
        status=status,
        pass_id=pass_id,
        user_id=user_id,
        reason=reason,
    )


def get_recent_logs(limit=50) -> list:
    """Return the newest gate logs as serialized dictionaries."""
    try:
        try:
            limit = int(limit)
        except (TypeError, ValueError, OverflowError):
            limit = 50

        limit = max(1, min(limit, _MAX_LOG_LIMIT))
        logs = GateLog.query.order_by(
            GateLog.created_at.desc(),
            GateLog.id.desc(),
        ).limit(limit).all()

        return [_serialize_log(log) for log in logs]

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while retrieving recent gate logs.")
        return []
    except Exception:
        logger.exception("Unexpected error while retrieving recent gate logs.")
        return []


def get_logs(
    start_date=None,
    end_date=None,
    action=None,
    gate=None,
    status=None,
) -> list:
    """
    Retrieve logs using optional date and field filters.

    ``start_date`` and ``end_date`` may be ``date`` or ``datetime`` objects
    or ISO-formatted strings. Date-only end values include the entire day.
    """
    try:
        query = GateLog.query

        if start_date is not None:
            start_value = _parse_datetime_filter(start_date, is_end=False)
            query = query.filter(GateLog.created_at >= start_value)

        if end_date is not None:
            end_value = _parse_datetime_filter(end_date, is_end=True)
            query = query.filter(GateLog.created_at <= end_value)

        if action is not None:
            action_value = _normalize_choice(
                action, _VALID_ACTIONS, "action"
            )
            query = query.filter(GateLog.action == action_value)

        if gate is not None:
            gate_value = _normalize_gate(gate)
            query = query.filter(GateLog.gate == gate_value)

        if status is not None:
            status_value = _normalize_choice(
                status, _VALID_STATUSES, "status"
            )
            query = query.filter(GateLog.status == status_value)

        logs = query.order_by(
            GateLog.created_at.desc(),
            GateLog.id.desc(),
        ).all()

        return [_serialize_log(log) for log in logs]

    except ValueError as exc:
        logger.warning("Invalid gate-log filter: %s", exc)
        return []
    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while filtering gate logs.")
        return []
    except Exception:
        logger.exception("Unexpected error while filtering gate logs.")
        return []


def _parse_datetime_filter(value: Any, is_end: bool) -> datetime:
    """Parse and normalize a date/datetime/string filter."""
    if isinstance(value, datetime):
        return _as_naive_utc(value)

    if isinstance(value, date):
        boundary_time = time.max if is_end else time.min
        return datetime.combine(value, boundary_time)

    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError("Date filters cannot be empty.")

        try:
            if len(raw) == 10:
                parsed_date = date.fromisoformat(raw)
                boundary_time = time.max if is_end else time.min
                return datetime.combine(parsed_date, boundary_time)

            parsed_datetime = datetime.fromisoformat(
                raw.replace("Z", "+00:00")
            )
            return _as_naive_utc(parsed_datetime)
        except ValueError as exc:
            raise ValueError(
                "Date filters must be date/datetime objects or ISO strings."
            ) from exc

    raise ValueError(
        "Date filters must be date/datetime objects or ISO strings."
    )


def get_today_statistics() -> dict:
    """
    Return today's event counts.

    ``entries`` counts ENTRY audit rows, ``exits`` counts EXIT audit rows,
    and ``denied`` counts denied audit rows across both actions. Exit events
    are not counted as entries.
    """
    today = _utc_now().date()
    start = datetime.combine(today, time.min)
    end = start + timedelta(days=1)

    try:
        entries = GateLog.query.filter(
            GateLog.action == "ENTRY",
            GateLog.created_at >= start,
            GateLog.created_at < end,
        ).count()

        exits = GateLog.query.filter(
            GateLog.action == "EXIT",
            GateLog.created_at >= start,
            GateLog.created_at < end,
        ).count()

        denied = GateLog.query.filter(
            GateLog.status == "DENIED",
            GateLog.created_at >= start,
            GateLog.created_at < end,
        ).count()

        return {
            "entries": entries,
            "exits": exits,
            "denied": denied,
        }

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while calculating gate statistics.")
        return {"entries": 0, "exits": 0, "denied": 0}
    except Exception:
        logger.exception("Unexpected error while calculating gate statistics.")
        return {"entries": 0, "exits": 0, "denied": 0}


def get_active_entries() -> list:
    """
    Return ALLOWED ENTRY records that have not been matched by an EXIT.

    The returned records are the original ENTRY rows. EXIT events remain
    separate audit records, preserving historical logs and report semantics.
    """
    try:
        entries = GateLog.query.filter(
            GateLog.action == "ENTRY",
            GateLog.status == "ALLOWED",
            GateLog.entry_time.isnot(None),
        ).order_by(
            GateLog.entry_time.desc(),
            GateLog.id.desc(),
        ).all()

        active = [
            entry for entry in entries
            if not _is_entry_closed(entry)
        ]

        return [_serialize_log(entry) for entry in active]

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while retrieving active entries.")
        return []
    except Exception:
        logger.exception("Unexpected error while retrieving active entries.")
        return []