# routes/guard.py

import logging
import secrets
from datetime import date, datetime, time, timedelta

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from database.database import db
from database.models import GateLog, Pass, Vehicle, Blacklist, Alert
from utils.decorators import staff_required

from services.verification import (
    verify_qr_pass,
    verify_manual_pass,
    verify_vehicle_number,
)
from services.log_service import (
    record_entry,
    record_exit,
    get_recent_logs,
    get_today_statistics,
)
from services.alert_service import (
    get_recent_alerts,
    create_alert,
)
from services.pass_service import reserve_pass_entry
from utils.decorators import module_required


guard = Blueprint("guard", __name__, url_prefix="/guard")

logger = logging.getLogger(__name__)

VALID_VERIFICATION_METHODS = {"QR", "MANUAL", "ANPR"}

# Keep individual form submissions idempotent within the browser session.
# Database constraints and service-level transaction checks should also be
# used where available to prevent duplicate gate logs across sessions.


# ---------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------

def _now():
    """Return the current application-local naive datetime."""
    return datetime.now()


def _today_bounds():
    today = date.today()
    start = datetime.combine(today, time.min)
    return start, start + timedelta(days=1)


def _column(model, *names):
    """Return the first available mapped column among candidate names."""
    for name in names:
        if hasattr(model, name):
            return getattr(model, name)
    return None


def _normalize_vehicle_number(value):
    """Normalize a vehicle registration number without inventing a number."""
    if not value:
        return ""

    value = str(value).strip().upper()
    return "".join(value.split())


def _is_staff():
    """Check the authenticated user's staff role."""
    role = str(getattr(current_user, "role", "") or "").strip().lower()
    return role in {"admin", "guard", "staff"}


def _truthy_form_value(value):
    return str(value or "").strip().lower() in {
        "1", "true", "yes", "on", "confirmed"
    }


def _explicit_confirmation():
    """Require a real confirmation field in the submitted POST."""
    return any(
        _truthy_form_value(request.form.get(name))
        for name in (
            "confirm",
            "confirmed",
            "confirm_entry",
            "confirm_exit",
            "authorize",
        )
    )


def _safe_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _call_verification(service, **kwargs):
    """
    Invoke a verification service while accommodating common keyword
    signatures. A verification exception always fails closed.

    The service is expected to return a result describing whether access
    is authorized. Exceptions must never result in an ALLOW decision.
    """
    try:
        return service(**kwargs)
    except TypeError:
        # Some project service versions use positional parameters. Fall
        # back only to a defined positional call, never to a fabricated pass.
        try:
            if service is verify_qr_pass:
                return service(
                    kwargs.get("qr_payload") or kwargs.get("payload") or ""
                )

            if service is verify_manual_pass:
                return service(
                    kwargs.get("pass_code") or kwargs.get("pass_number") or ""
                )

            if service is verify_vehicle_number:
                return service(
                    kwargs.get("vehicle_number") or ""
                )

        except Exception:
            logger.exception("Verification service failed.")
            return None

        logger.exception("Unsupported verification service signature.")
        return None

    except Exception:
        logger.exception("Verification service failed.")
        return None


def _result_value(result, *keys):
    """Read a field from a verification result without assuming its shape."""
    if isinstance(result, dict):
        for key in keys:
            if key in result:
                return result[key]

    for key in keys:
        if hasattr(result, key):
            return getattr(result, key)

    return None


def _verification_allowed(result):
    """
    Interpret a verification result conservatively.

    Only explicit authorization values are accepted. A plain string such
    as 'ALLOW' is supported, but missing or ambiguous results are denied.
    """
    if isinstance(result, bool):
        return result

    if isinstance(result, str):
        return result.strip().upper() in {
            "ALLOW", "ALLOWED", "VALID", "APPROVED", "AUTHORIZED", "SUCCESS"
        }

    value = _result_value(
        result,
        "allowed",
        "is_valid",
        "valid",
        "authorized",
        "success",
        "verified",
    )

    if isinstance(value, bool):
        return value

    if isinstance(value, str):
        return value.strip().lower() in {
            "true", "yes", "1", "allow", "allowed", "valid",
            "approved", "authorized", "success",
        }

    status = _result_value(result, "status", "decision", "result")

    if isinstance(status, str):
        return status.strip().upper() in {
            "ALLOW", "ALLOWED", "VALID", "APPROVED", "AUTHORIZED", "SUCCESS"
        }

    return False


def _verification_message(result, default):
    message = _result_value(
        result,
        "message",
        "reason",
        "error",
        "detail",
    )

    if isinstance(message, str) and message.strip():
        return message.strip()[:500]

    return default


def _verification_identity(result):
    """Extract optional pass, vehicle, or visitor identifiers from a result."""
    return {
        "pass_id": _result_value(result, "pass_id", "id"),
        "visitor_id": _result_value(result, "visitor_id"),
        "vehicle_id": _result_value(result, "vehicle_id"),
        "vehicle_number": _result_value(
            result, "vehicle_number", "normalized_vehicle_number"
        ),
        "pass_code": _result_value(
            result, "pass_code", "pass_number", "code"
        ),
    }


def _current_gate():
    requested_gate = (request.form.get("gate") or request.args.get("gate") or "").strip()
    role = str(getattr(current_user, "role", "") or "").strip().lower()
    assigned_gate = (getattr(current_user, "assigned_gate", None) or "").strip()
    if role == "guard" and assigned_gate:
        if requested_gate and requested_gate.casefold() != assigned_gate.casefold():
            abort(403, description="This account is not assigned to the requested gate.")
        return assigned_gate[:100]

    gate = (
        requested_gate
        or current_app.config.get("DEFAULT_GATE")
        or ""
    ).strip()

    if not gate:
        return ""

    return gate[:100]


def _recent_log_records(limit=10):
    try:
        records = get_recent_logs(limit=limit)
        return records or []
    except TypeError:
        try:
            records = get_recent_logs(limit)
            return records or []
        except Exception:
            logger.exception("Could not retrieve recent gate logs.")
            return []
    except Exception:
        logger.exception("Could not retrieve recent gate logs.")
        return []


def _recent_alert_records(limit=10):
    try:
        records = get_recent_alerts(limit=limit)
        return records or []
    except TypeError:
        try:
            records = get_recent_alerts(limit)
            return records or []
        except Exception:
            logger.exception("Could not retrieve recent alerts.")
            return []
    except Exception:
        logger.exception("Could not retrieve recent alerts.")
        return []


def _today_statistics():
    """Use the existing statistics service and normalize its result."""
    try:
        stats = get_today_statistics()

        if isinstance(stats, dict):
            return stats

        if stats is not None:
            return {
                "entries": getattr(stats, "entries", 0),
                "exits": getattr(stats, "exits", 0),
                "denied": getattr(stats, "denied", 0),
            }

    except Exception:
        logger.exception("Could not retrieve today's gate statistics.")

    return _database_today_statistics()


def _database_today_statistics():
    """Calculate today's actual entry, exit, and denial counts from logs."""
    start, end = _today_bounds()

    action_column = _column(GateLog, "action")
    timestamp_column = _column(
        GateLog, "created", "created_at", "entry_time", "timestamp"
    )
    status_column = _column(GateLog, "status")

    query = GateLog.query

    if timestamp_column is not None:
        query = query.filter(timestamp_column >= start, timestamp_column < end)

    records = query.all()

    entries = 0
    exits = 0
    denied = 0

    for record in records:
        action = str(getattr(record, "action", "") or "").strip().lower()
        status = str(getattr(record, "status", "") or "").strip().lower()

        if action in {"entry", "enter", "check_in", "check-in", "in"}:
            entries += 1

        elif action in {"exit", "leave", "check_out", "check-out", "out"}:
            exits += 1

        if status in {"denied", "rejected", "blocked", "invalid", "failed"}:
            denied += 1

    return {
        "entries": entries,
        "exits": exits,
        "denied": denied,
    }


def _create_security_alert(title, message, severity="high"):
    """
    Create an alert using the existing service.

    The alert service is responsible for mapping these values to the
    project's existing Alert schema.
    """
    try:
        try:
            return create_alert(
                title=title,
                message=message,
                severity=severity,
            )
        except TypeError:
            try:
                return create_alert(title, message, severity)
            except TypeError:
                return create_alert(message)

    except Exception:
        db.session.rollback()
        logger.exception("Could not create a security alert.")
        return None


def _record_denied_attempt(message, gate, method, vehicle_number=None):
    """
    Record a denied attempt and create a security alert.

    A denial must not call record_entry or open any physical gate.
    """
    try:
        # If the log service exposes a dedicated denial operation, it should
        # be used by the application. This route only uses existing services.
        logger.warning(
            "Access denied: gate=%s method=%s vehicle=%s reason=%s user=%s",
            gate,
            method,
            vehicle_number or "",
            message,
            getattr(current_user, "id", None),
        )

        _create_security_alert(
            title="Gate access denied",
            message=(
                f"Gate: {gate or 'unspecified'}; "
                f"Method: {method or 'unspecified'}; "
                f"Vehicle: {vehicle_number or 'unspecified'}; "
                f"Reason: {message}"
            ),
            severity="high",
        )

    except Exception:
        logger.exception("Failed while handling a denied access attempt.")


def _render_entry(**extra_context):
    context = {
        "verification_result": None,
        "verification": None,
        "authorized": False,
        "gate": _current_gate(),
        "verification_method": (
            request.form.get("verification_method")
            or request.args.get("verification_method")
            or "QR"
        ).strip().upper(),
        "result_message": None,
        "errors": [],
    }
    context.update(extra_context)
    return render_template("guard/entry.html", **context)


def _render_exit(**extra_context):
    context = {
        "verification_result": None,
        "verification": None,
        "authorized": False,
        "gate": _current_gate(),
        "result_message": None,
        "errors": [],
    }
    context.update(extra_context)
    return render_template("guard/exit.html", **context)


def _render_scan_qr(**extra_context):
    context = {
        "verification_result": None,
        "verification": None,
        "authorized": False,
        "result_message": None,
        "errors": [],
    }
    context.update(extra_context)
    return render_template("guard/scan_qr.html", **context)


def _render_vehicle_check(**extra_context):
    context = {
        "verification_result": None,
        "verification": None,
        "authorized": False,
        "vehicle_number": "",
        "result_message": None,
        "errors": [],
    }
    context.update(extra_context)
    return render_template("guard/vehicle_check.html", **context)


def _form_payload():
    return (
        request.form.get("qr_payload")
        or request.form.get("qr_data")
        or request.form.get("qr_code")
        or request.form.get("payload")
        or ""
    ).strip()


def _form_pass_code():
    return (
        request.form.get("pass_code")
        or request.form.get("pass_number")
        or request.form.get("manual_pass")
        or request.form.get("pass_id")
        or ""
    ).strip()


def _submitted_method():
    method = (
        request.form.get("verification_method")
        or request.form.get("method")
        or ""
    ).strip().upper()

    return method if method in VALID_VERIFICATION_METHODS else ""


def _get_entry_id_from_result(result):
    """Read a pass identifier from a verification result if available."""
    identity = _verification_identity(result)
    return _safe_int(identity.get("pass_id"))


def _find_pass_by_id(pass_id):
    if pass_id is None or not hasattr(Pass, "id"):
        return None

    return db.session.get(Pass, pass_id)


def _pass_is_currently_valid(pass_record):
    """
    Independently verify pass status and validity dates before recording entry.

    Unknown status values and expired passes are rejected. A pass without
    a mapped status field is not accepted by this function.
    """
    if pass_record is None or not hasattr(Pass, "status"):
        return False

    status = str(getattr(pass_record, "status", "") or "").strip().lower()

    if status not in {"active", "approved", "valid"}:
        return False

    now = _now()
    today = date.today()

    start_column_names = (
        "valid_from",
        "valid_from_date",
        "start_date",
        "validity_start",
    )
    end_column_names = (
        "valid_until",
        "valid_to",
        "valid_until_date",
        "end_date",
        "expiry_date",
        "expires_at",
        "validity_end",
    )

    for name in start_column_names:
        if not hasattr(pass_record, name):
            continue

        value = getattr(pass_record, name)

        if value is None:
            continue

        if isinstance(value, datetime) and value > now:
            return False

        if isinstance(value, date) and not isinstance(value, datetime):
            if value > today:
                return False

        break

    for name in end_column_names:
        if not hasattr(pass_record, name):
            continue

        value = getattr(pass_record, name)

        if value is None:
            continue

        if isinstance(value, datetime) and value < now:
            return False

        if isinstance(value, date) and not isinstance(value, datetime):
            if value < today:
                return False

        break

    return True


def _vehicle_is_blacklisted(vehicle_number):
    """Return True if an active blacklist record matches the vehicle."""
    normalized = _normalize_vehicle_number(vehicle_number)

    if not normalized:
        return False

    if not hasattr(Blacklist, "vehicle_number"):
        return False

    query = Blacklist.query.filter(
        func.upper(func.replace(func.trim(Blacklist.vehicle_number), " ", ""))
        == normalized
    )

    if hasattr(Blacklist, "status"):
        query = query.filter(
            func.lower(func.trim(Blacklist.status)) == "active"
        )
    else:
        # Without an explicit status, a blacklist record cannot be assumed
        # inactive; fail closed.
        return query.first() is not None

    return query.first() is not None


def _vehicle_record_is_allowed(vehicle_number):
    """
    Check the vehicle's own registration status in addition to pass
    verification. Vehicle existence alone never grants entry.
    """
    normalized = _normalize_vehicle_number(vehicle_number)

    if not normalized:
        return False, "A valid vehicle registration number is required."

    if _vehicle_is_blacklisted(normalized):
        return False, "This vehicle is on the active security blacklist."

    if not hasattr(Vehicle, "vehicle_number"):
        return False, "Vehicle verification is unavailable."

    vehicle = Vehicle.query.filter(
        func.upper(
            func.replace(func.trim(Vehicle.vehicle_number), " ", "")
        ) == normalized
    ).first()

    if vehicle is None:
        return False, "Vehicle registration could not be verified."

    status = str(getattr(vehicle, "status", "") or "").strip().lower()

    if status != "active":
        return False, "This vehicle is not active."

    return True, "Vehicle registration is active."


def _find_active_entry(gate=None, vehicle_number=None, pass_id=None):
    """
    Find an existing unmatched entry log.

    An entry is considered active only if its entry time exists and its exit
    time is absent, when those fields exist in the current model.
    """
    entry_column = _column(GateLog, "entry_time", "created", "created_at")
    exit_column = _column(GateLog, "exit_time")
    action_column = _column(GateLog, "action")

    if entry_column is None or exit_column is None:
        return None

    query = GateLog.query.filter(
        entry_column.isnot(None),
        exit_column.is_(None),
    )

    if action_column is not None:
        query = query.filter(
            func.lower(func.trim(action_column)).in_(
                ("entry", "enter", "check_in", "check-in", "in")
            )
        )

    if gate and hasattr(GateLog, "gate"):
        query = query.filter(GateLog.gate == gate)

    if vehicle_number and hasattr(GateLog, "vehicle_number"):
        normalized = _normalize_vehicle_number(vehicle_number)
        query = query.filter(
            func.upper(
                func.replace(func.trim(GateLog.vehicle_number), " ", "")
            ) == normalized
        )

    if pass_id is not None and hasattr(GateLog, "pass_id"):
        query = query.filter(GateLog.pass_id == pass_id)

    return query.order_by(entry_column.desc()).first()


def _submission_token(action):
    """Create or retrieve a per-session submission token."""
    key = f"guard_{action}_submission_token"

    token = session.get(key)

    if not token:
        token = secrets.token_urlsafe(24)
        session[key] = token

    return token


def _consume_submission_token(action):
    """
    Reject a repeated POST using the same session token.

    This is a supplementary guard, not a substitute for database-level
    idempotency or a unique constraint.
    """
    key = f"guard_{action}_submission_token"
    submitted = (
        request.form.get("submission_token")
        or request.form.get("idempotency_token")
        or ""
    ).strip()

    expected = session.get(key)

    if not submitted or not expected:
        return False

    if not secrets.compare_digest(submitted, expected):
        return False

    session.pop(key, None)
    return True


# ---------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------

@guard.route("/dashboard", methods=["GET"])
@login_required
@staff_required
@module_required("dashboard")
def dashboard():
    """Display today's gate statistics, recent logs, and security alerts."""
    if not _is_staff():
        abort(403)

    stats = _today_statistics()

    if not isinstance(stats, dict):
        stats = {}

    entries = stats.get(
        "entries",
        stats.get("today_entries", stats.get("entry_count", 0)),
    )
    exits = stats.get(
        "exits",
        stats.get("today_exits", stats.get("exit_count", 0)),
    )
    denied = stats.get(
        "denied",
        stats.get("denied_count", stats.get("today_denied", 0)),
    )

    return render_template(
        "guard/dashboard.html",
        today_entries=entries or 0,
        today_exits=exits or 0,
        denied_count=denied or 0,
        today_denied=denied or 0,
        recent_logs=_recent_log_records(limit=10),
        alerts=_recent_alert_records(limit=10),
        recent_alerts=_recent_alert_records(limit=10),
        statistics=stats,
    )


# ---------------------------------------------------------------------
# QR scanning
# ---------------------------------------------------------------------

@guard.route("/scan-qr", methods=["GET"], endpoint="scan")
@guard.route("/scan-qr", methods=["GET"])
@login_required
@staff_required
@module_required("qr_scanning")
def scan_qr():
    """Render the QR scanning interface. Camera preview belongs to an API."""
    if not _is_staff():
        abort(403)

    return _render_scan_qr(
        submission_token=_submission_token("entry"),
        gate=_current_gate(),
    )


# ---------------------------------------------------------------------
# Vehicle verification
# ---------------------------------------------------------------------

@guard.route("/vehicle-check", methods=["GET"], endpoint="verify_vehicle")
@guard.route("/vehicle-check", methods=["GET"])
@login_required
@staff_required
@module_required("vehicle_verification")
def vehicle_check():
    """Render the manual vehicle verification interface."""
    if not _is_staff():
        abort(403)

    vehicle_number = (request.args.get("vehicle_number") or "").strip()

    return _render_vehicle_check(
        vehicle_number=vehicle_number,
        submission_token=_submission_token("vehicle_check"),
    )


# ---------------------------------------------------------------------
# Entry authorization
# ---------------------------------------------------------------------

@guard.route("/entry", methods=["GET", "POST"])
@login_required
@staff_required
@module_required("entry_recording")
def entry():
    """
    Verify and record vehicle/person entry.

    POST re-runs server-side verification. A previous preview or browser
    result is never treated as authorization. Explicit confirmation is
    required before the entry service is called.
    """
    if not _is_staff():
        abort(403)

    if request.method == "GET":
        return _render_entry(
            submission_token=_submission_token("entry"),
            gate=_current_gate(),
        )

    method = _submitted_method()
    gate = _current_gate()
    vehicle_number = _normalize_vehicle_number(
        request.form.get("vehicle_number")
    )
    qr_payload = _form_payload()
    pass_code = _form_pass_code()

    if not method:
        flash("Select a valid verification method.", "danger")
        return _render_entry(
            authorized=False,
            result_message="Unsupported verification method.",
            errors=["Choose QR, MANUAL, or ANPR verification."],
            submission_token=_submission_token("entry"),
        ), 400

    if not gate:
        flash("Gate identification is required.", "danger")
        return _render_entry(
            authorized=False,
            result_message="Gate identification is required.",
            errors=["Enter or select a gate."],
            submission_token=_submission_token("entry"),
        ), 400

    if method == "QR" and not qr_payload:
        flash("QR payload is required.", "danger")
        return _render_entry(
            authorized=False,
            result_message="QR payload is required.",
            errors=["Scan or submit a valid QR pass payload."],
            submission_token=_submission_token("entry"),
        ), 400

    if method == "MANUAL" and not pass_code:
        flash("Pass code is required.", "danger")
        return _render_entry(
            authorized=False,
            result_message="Pass code is required.",
            errors=["Enter the digital pass code."],
            submission_token=_submission_token("entry"),
        ), 400

    if method == "ANPR" and not vehicle_number:
        flash("Vehicle number is required.", "danger")
        return _render_entry(
            authorized=False,
            result_message="Vehicle number is required.",
            errors=["Submit the recognized registration number."],
            submission_token=_submission_token("entry"),
        ), 400

    if not _explicit_confirmation():
        flash(
            "Confirm the entry only after checking the person, pass, and gate.",
            "warning",
        )

        return _render_entry(
            authorized=False,
            result_message="Entry has not been recorded. Explicit confirmation is required.",
            verification_method=method,
            vehicle_number=vehicle_number,
            gate=gate,
            submission_token=_submission_token("entry"),
        ), 400

    if not _consume_submission_token("entry"):
        flash(
            "This entry submission is missing a valid token or has already "
            "been submitted. Refresh the page and verify again.",
            "warning",
        )

        return _render_entry(
            authorized=False,
            result_message="Duplicate or invalid submission.",
            verification_method=method,
            vehicle_number=vehicle_number,
            gate=gate,
            submission_token=_submission_token("entry"),
        ), 409

    # Re-run verification using submitted data only.
    if method == "QR":
        result = _call_verification(
            verify_qr_pass,
            qr_payload=qr_payload,
            payload=qr_payload,
            gate=gate,
        )

    elif method == "MANUAL":
        result = _call_verification(
            verify_manual_pass,
            pass_code=pass_code,
            pass_number=pass_code,
            gate=gate,
        )

    else:
        result = _call_verification(
            verify_vehicle_number,
            vehicle_number=vehicle_number,
            gate=gate,
        )

    allowed = _verification_allowed(result)
    message = _verification_message(
        result,
        "Authorization could not be verified.",
    )

    identity = _verification_identity(result)

    if not vehicle_number and identity.get("vehicle_number"):
        vehicle_number = _normalize_vehicle_number(
            identity["vehicle_number"]
        )

    # Pass-based authorization requires a real current pass record whenever
    # the verification result identifies one. No pass is fabricated.
    if method in {"QR", "MANUAL"}:
        pass_id = _get_entry_id_from_result(result)

        if pass_id is not None:
            pass_record = _find_pass_by_id(pass_id)

            if not _pass_is_currently_valid(pass_record):
                allowed = False
                message = "The digital pass is expired, inactive, or invalid."
        elif allowed:
            # A positive-looking result without a resolvable pass identifier
            # is insufficient unless the verification service explicitly
            # supplies a real pass object.
            pass_object = _result_value(result, "pass", "pass_record")

            if pass_object is None or not _pass_is_currently_valid(pass_object):
                allowed = False
                message = "The verification result does not identify a valid pass."

    # ANPR identifies a vehicle; it does not by itself prove permission to
    # enter. Require a positive service authorization and active registration.
    if method == "ANPR":
        vehicle_allowed, vehicle_message = _vehicle_record_is_allowed(
            vehicle_number
        )

        if not vehicle_allowed:
            allowed = False
            message = vehicle_message

    elif vehicle_number:
        # If a vehicle is associated with a pass, its security restrictions
        # still apply.
        vehicle_allowed, vehicle_message = _vehicle_record_is_allowed(
            vehicle_number
        )

        if not vehicle_allowed:
            allowed = False
            message = vehicle_message

    if not allowed:
        _record_denied_attempt(
            message=message,
            gate=gate,
            method=method,
            vehicle_number=vehicle_number,
        )

        flash(message, "danger")

        return _render_entry(
            authorized=False,
            verification_result=result,
            verification=result,
            result_message=message,
            verification_method=method,
            vehicle_number=vehicle_number,
            gate=gate,
            submission_token=_submission_token("entry"),
        ), 403

    # Avoid recording a second active entry for the same pass/vehicle.
    pass_id = _get_entry_id_from_result(result)

    existing_entry = _find_active_entry(
        gate=gate,
        vehicle_number=vehicle_number or None,
        pass_id=pass_id,
    )

    if existing_entry is not None:
        message = "An active entry already exists for this identity at this gate."

        flash(message, "warning")

        return _render_entry(
            authorized=False,
            verification_result=result,
            verification=result,
            result_message=message,
            verification_method=method,
            vehicle_number=vehicle_number,
            gate=gate,
            submission_token=_submission_token("entry"),
        ), 409

    try:
        # Re-check blacklist immediately before writing the entry log.
        if vehicle_number and _vehicle_is_blacklisted(vehicle_number):
            message = "Entry denied: the vehicle is actively blacklisted."

            _record_denied_attempt(
                message=message,
                gate=gate,
                method=method,
                vehicle_number=vehicle_number,
            )

            flash(message, "danger")

            return _render_entry(
                authorized=False,
                verification_result=result,
                verification=result,
                result_message=message,
                verification_method=method,
                vehicle_number=vehicle_number,
                gate=gate,
                submission_token=_submission_token("entry"),
            ), 403

        entry_kwargs = {
            "gate": gate,
            "verification_method": method,
            "vehicle_number": vehicle_number or None,
            "pass_id": pass_id,
            "visitor_id": _safe_int(identity.get("visitor_id")),
            "vehicle_id": _safe_int(identity.get("vehicle_id")),
            "user_id": getattr(current_user, "id", None),
        }

        if pass_id is not None and not reserve_pass_entry(pass_id):
            db.session.rollback()
            message = "Pass entry limit has been exceeded."
            _record_denied_attempt(
                message=message,
                gate=gate,
                method=method,
                vehicle_number=vehicle_number,
            )
            return _render_entry(
                authorized=False,
                verification_result=result,
                verification=result,
                result_message=message,
                verification_method=method,
                vehicle_number=vehicle_number,
                gate=gate,
                submission_token=_submission_token("entry"),
            ), 403

        try:
            entry_result = record_entry(**entry_kwargs)
        except TypeError:
            # Compatibility with service implementations that accept a
            # positional signature. If neither call matches, fail closed.
            entry_result = record_entry(
                gate,
                method,
                vehicle_number or None,
                pass_id,
            )

        if isinstance(entry_result, dict) and entry_result.get("success") is False:
            db.session.rollback()
            raise RuntimeError(entry_result.get("message", "Entry could not be recorded."))

        db.session.commit()

        flash("Entry recorded successfully.", "success")

        return _render_entry(
            authorized=True,
            verification_result=result,
            verification=result,
            result_message="Entry recorded successfully.",
            verification_method=method,
            vehicle_number=vehicle_number,
            gate=gate,
            submission_token=_submission_token("entry"),
        )

    except IntegrityError:
        db.session.rollback()

        logger.warning(
            "Duplicate or conflicting entry submission at gate %s.",
            gate,
            exc_info=True,
        )

        flash(
            "The entry could not be recorded because a duplicate or conflicting "
            "record exists.",
            "warning",
        )

        return _render_entry(
            authorized=False,
            verification_result=result,
            verification=result,
            result_message="Duplicate or conflicting entry.",
            verification_method=method,
            vehicle_number=vehicle_number,
            gate=gate,
            submission_token=_submission_token("entry"),
        ), 409

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while recording entry.")

        flash("A database error prevented entry recording.", "danger")

        return _render_entry(
            authorized=False,
            verification_result=result,
            verification=result,
            result_message="Database error while recording entry.",
            verification_method=method,
            vehicle_number=vehicle_number,
            gate=gate,
            submission_token=_submission_token("entry"),
        ), 500

    except Exception:
        db.session.rollback()
        logger.exception("Entry recording service failed.")

        flash("Entry could not be recorded. Please verify and try again.", "danger")

        return _render_entry(
            authorized=False,
            verification_result=result,
            verification=result,
            result_message="Entry recording failed.",
            verification_method=method,
            vehicle_number=vehicle_number,
            gate=gate,
            submission_token=_submission_token("entry"),
        ), 500


# ---------------------------------------------------------------------
# Exit processing
# ---------------------------------------------------------------------

@guard.route("/exit", methods=["GET", "POST"])
@login_required
@staff_required
@module_required("exit_recording")
def exit():
    """
    Record an exit only when an actual unmatched entry exists.

    Exit is never fabricated from a pass, a vehicle registration, or a
    browser-supplied ALLOW decision.
    """
    if not _is_staff():
        abort(403)

    if request.method == "GET":
        return _render_exit(
            submission_token=_submission_token("exit"),
            gate=_current_gate(),
        )

    gate = _current_gate()
    vehicle_number = _normalize_vehicle_number(
        request.form.get("vehicle_number")
    )
    pass_code = _form_pass_code()
    qr_payload = _form_payload()

    if not gate:
        flash("Gate identification is required.", "danger")
        return _render_exit(
            authorized=False,
            result_message="Gate identification is required.",
            errors=["Enter or select a gate."],
            submission_token=_submission_token("exit"),
        ), 400

    if not vehicle_number and not pass_code and not qr_payload:
        flash(
            "Provide the vehicle number, pass code, or QR payload to identify "
            "the existing entry.",
            "danger",
        )

        return _render_exit(
            authorized=False,
            result_message="Identity information is required.",
            errors=["Enter a vehicle number, pass code, or QR payload."],
            submission_token=_submission_token("exit"),
        ), 400

    if not _explicit_confirmation():
        flash("Explicit exit confirmation is required.", "warning")

        return _render_exit(
            authorized=False,
            result_message="Exit has not been recorded. Confirmation is required.",
            gate=gate,
            vehicle_number=vehicle_number,
            submission_token=_submission_token("exit"),
        ), 400

    if not _consume_submission_token("exit"):
        flash(
            "This exit submission is missing a valid token or has already "
            "been submitted. Refresh the page and verify again.",
            "warning",
        )

        return _render_exit(
            authorized=False,
            result_message="Duplicate or invalid submission.",
            gate=gate,
            vehicle_number=vehicle_number,
            submission_token=_submission_token("exit"),
        ), 409

    # Re-verify identity server-side before looking up an entry.
    result = None

    if qr_payload:
        result = _call_verification(
            verify_qr_pass,
            qr_payload=qr_payload,
            payload=qr_payload,
            gate=gate,
        )

    elif pass_code:
        result = _call_verification(
            verify_manual_pass,
            pass_code=pass_code,
            pass_number=pass_code,
            gate=gate,
        )

    elif vehicle_number:
        result = _call_verification(
            verify_vehicle_number,
            vehicle_number=vehicle_number,
            gate=gate,
        )

    identity = _verification_identity(result)
    verified_vehicle_number = _normalize_vehicle_number(
        identity.get("vehicle_number") or vehicle_number
    )
    pass_id = _get_entry_id_from_result(result)

    if not _verification_allowed(result):
        message = _verification_message(
            result,
            "Exit identity verification failed.",
        )

        _record_denied_attempt(
            message=message,
            gate=gate,
            method="EXIT",
            vehicle_number=verified_vehicle_number,
        )

        flash(message, "danger")

        return _render_exit(
            authorized=False,
            verification_result=result,
            verification=result,
            result_message=message,
            gate=gate,
            vehicle_number=verified_vehicle_number,
            submission_token=_submission_token("exit"),
        ), 403

    try:
        active_entry = _find_active_entry(
            gate=gate,
            vehicle_number=verified_vehicle_number or None,
            pass_id=pass_id,
        )

        # If the gate-specific search failed, permit a lookup across gates,
        # but only for the same verified identity.
        if active_entry is None:
            active_entry = _find_active_entry(
                gate=None,
                vehicle_number=verified_vehicle_number or None,
                pass_id=pass_id,
            )

        if active_entry is None:
            message = (
                "No existing active entry was found for this identity. "
                "Exit was not recorded."
            )

            flash(message, "danger")

            return _render_exit(
                authorized=False,
                verification_result=result,
                verification=result,
                result_message=message,
                gate=gate,
                vehicle_number=verified_vehicle_number,
                submission_token=_submission_token("exit"),
            ), 404

        # Prevent a vehicle or pass from being used to close an unrelated
        # active entry. At least one submitted identifier must match the log.
        logged_vehicle = _normalize_vehicle_number(
            getattr(active_entry, "vehicle_number", "") or ""
        )
        logged_pass_id = getattr(active_entry, "pass_id", None)

        if verified_vehicle_number and logged_vehicle:
            if verified_vehicle_number != logged_vehicle:
                abort(
                    403,
                    description="The submitted vehicle does not match the active entry.",
                )

        elif pass_id is not None and logged_pass_id is not None:
            if int(pass_id) != int(logged_pass_id):
                abort(
                    403,
                    description="The submitted pass does not match the active entry.",
                )

        elif not verified_vehicle_number and pass_id is None:
            flash(
                "The verified identity cannot be matched to an existing entry.",
                "danger",
            )

            return _render_exit(
                authorized=False,
                verification_result=result,
                verification=result,
                result_message="Identity mismatch.",
                gate=gate,
                submission_token=_submission_token("exit"),
            ), 403

        # Confirm it is still active immediately before recording exit.
        exit_column = _column(GateLog, "exit_time")

        if exit_column is None or getattr(active_entry, "exit_time", None) is not None:
            flash("This entry has already been closed.", "warning")

            return _render_exit(
                authorized=False,
                verification_result=result,
                verification=result,
                result_message="The entry is already closed.",
                gate=gate,
                vehicle_number=verified_vehicle_number,
                submission_token=_submission_token("exit"),
            ), 409

        try:
            record_exit(
                gate=gate,
                vehicle_number=verified_vehicle_number or None,
                pass_id=pass_id,
                visitor_id=_safe_int(identity.get("visitor_id")),
                vehicle_id=_safe_int(identity.get("vehicle_id")),
                user_id=getattr(current_user, "id", None),
            )
        except TypeError:
            record_exit(
                gate,
                verified_vehicle_number or None,
                pass_id,
            )

        db.session.commit()

        flash("Exit recorded successfully.", "success")

        return _render_exit(
            authorized=True,
            verification_result=result,
            verification=result,
            result_message="Exit recorded successfully.",
            gate=gate,
            vehicle_number=verified_vehicle_number,
            submission_token=_submission_token("exit"),
        )

    except IntegrityError:
        db.session.rollback()

        logger.warning(
            "Duplicate or conflicting exit submission at gate %s.",
            gate,
            exc_info=True,
        )

        flash(
            "The exit could not be recorded because the entry was updated "
            "or closed by another request.",
            "warning",
        )

        return _render_exit(
            authorized=False,
            verification_result=result,
            verification=result,
            result_message="Duplicate or conflicting exit.",
            gate=gate,
            vehicle_number=verified_vehicle_number,
            submission_token=_submission_token("exit"),
        ), 409

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while recording exit.")

        flash("A database error prevented exit recording.", "danger")

        return _render_exit(
            authorized=False,
            verification_result=result,
            verification=result,
            result_message="Database error while recording exit.",
            gate=gate,
            vehicle_number=verified_vehicle_number,
            submission_token=_submission_token("exit"),
        ), 500

    except Exception:
        db.session.rollback()
        logger.exception("Exit recording service failed.")

        flash("Exit could not be recorded. Please verify and try again.", "danger")

        return _render_exit(
            authorized=False,
            verification_result=result,
            verification=result,
            result_message="Exit recording failed.",
            gate=gate,
            vehicle_number=verified_vehicle_number,
            submission_token=_submission_token("exit"),
        ), 500


# ---------------------------------------------------------------------
# Security alerts
# ---------------------------------------------------------------------

@guard.route("/alerts", methods=["GET"])
@login_required
@staff_required
@module_required("alerts")
def alerts():
    """Display recent security alerts."""
    if not _is_staff():
        abort(403)

    alert_records = _recent_alert_records(limit=100)

    return render_template(
        "guard/alerts.html",
        alerts=alert_records,
        recent_alerts=alert_records,
    )