# routes/api.py
"""
GateKeeper AI API routes.

Provides authenticated APIs for QR/pass/vehicle verification, number-plate
detection, alerts, and real database statistics.

This module never records an entry merely because a verification succeeds,
and it never operates physical gate hardware.
"""

import base64
import binascii
import logging
import os
import threading
from datetime import date, datetime, time, timedelta, timezone
from functools import wraps

import cv2
import numpy as np
from flask import Blueprint, current_app, jsonify, request
from flask_login import current_user
from sqlalchemy import func, inspect, or_, update
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import HTTPException, RequestEntityTooLarge

from database.database import db
from database.models import GateLog, User

from services.verification import (
    verify_qr_pass,
    verify_manual_pass,
    verify_vehicle_number,
    verify_anpr_result,
)
from services.qr_service import decode_qr_image
from services.alert_service import get_recent_alerts


api = Blueprint("api", __name__, url_prefix="/api")

logger = logging.getLogger(__name__)

MAX_IMAGE_SIZE = 5 * 1024 * 1024
MAX_QR_PAYLOAD_LENGTH = 8192
MAX_PASS_NUMBER_LENGTH = 128
MAX_VEHICLE_NUMBER_LENGTH = 32
MAX_ALERT_LIMIT = 50
DEFAULT_ALERT_LIMIT = 10

# Lazy, process-local pipeline cache. The AI package is not initialized at
# import time, so importing this module will not initialize EasyOCR.
_pipeline = None
_pipeline_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Consistent API responses
# ---------------------------------------------------------------------------

def _response(
    success,
    message,
    data=None,
    decision=None,
    status=200,
):
    """Return the same JSON envelope for success and error responses."""
    return jsonify({
        "success": bool(success),
        "decision": decision,
        "message": str(message),
        "data": data if isinstance(data, dict) else {},
    }), status


def _allow(message, data=None):
    return _response(True, message, data=data, decision="ALLOW", status=200)


def _deny(message, data=None, status=200):
    return _response(
        False,
        message,
        data=data,
        decision="DENY",
        status=status,
    )


def _review(message, data=None, status=200):
    return _response(
        False,
        message,
        data=data,
        decision="REVIEW_REQUIRED",
        status=status,
    )


def _bad_request(message):
    return _response(
        False,
        message,
        data={},
        decision=None,
        status=400,
    )


def _unauthorized(message="Authentication is required."):
    return _response(
        False,
        message,
        data={},
        decision=None,
        status=401,
    )


def _forbidden(message="You do not have permission to access this endpoint."):
    return _response(
        False,
        message,
        data={},
        decision=None,
        status=403,
    )


def _too_large(message="Uploaded image exceeds the 5 MB limit."):
    return _response(
        False,
        message,
        data={},
        decision=None,
        status=413,
    )


def _server_error(message="The request could not be completed."):
    return _response(
        False,
        message,
        data={},
        decision=None,
        status=500,
    )


# ---------------------------------------------------------------------------
# Authentication and request validation
# ---------------------------------------------------------------------------

def _normalized_role():
    """Return the current user's role in a normalized form."""
    role = getattr(current_user, "role", "")
    if role is None:
        return ""
    return str(role).strip().lower()


def _is_authorized_staff(permission=None):
    """
    Only authenticated administrators and guards may use the API.

    Role checks are intentionally performed here even when Flask-Login is
    enabled, so authentication alone does not grant staff access.
    """
    if not getattr(current_user, "is_authenticated", False):
        return False
    role = _normalized_role()
    if role not in {"admin", "guard"}:
        return False
    return role == "admin" or not permission or current_user.has_permission(permission)


def _staff_api(permission=None):
    """Require login and an admin/guard role with JSON API responses."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if not getattr(current_user, "is_authenticated", False):
                return _unauthorized()

            if not _is_authorized_staff(permission):
                return _forbidden()

            if _normalized_role() == "guard":
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                for field, boundary in (
                    ("valid_from", current_user.valid_from),
                    ("valid_until", current_user.valid_until),
                ):
                    if boundary is not None and boundary.tzinfo is not None:
                        boundary = boundary.astimezone(timezone.utc).replace(tzinfo=None)
                    if field == "valid_from" and boundary is not None and now < boundary:
                        return _forbidden("This guard account is not yet valid.")
                    if field == "valid_until" and boundary is not None and now >= boundary:
                        return _forbidden("This guard account has expired.")
            return view(*args, **kwargs)
        return wrapped
    return decorator


def _consume_guard_scan():
    """Atomically enforce a guard's configured lifetime scan allowance."""
    if _normalized_role() != "guard" or current_user.max_scans is None:
        return True
    result = db.session.execute(
        update(User)
        .where(
            User.id == current_user.id,
            User.scan_count < User.max_scans,
        )
        .values(scan_count=User.scan_count + 1)
    )
    db.session.commit()
    return result.rowcount == 1


def _json_object():
    """Parse and validate a JSON object request body."""
    if not request.is_json:
        return None, _bad_request("Content-Type must be application/json.")

    try:
        payload = request.get_json(silent=False)
    except HTTPException:
        return None, _bad_request("Request body contains invalid JSON.")
    except Exception:
        return None, _bad_request("Request body contains invalid JSON.")

    if not isinstance(payload, dict):
        return None, _bad_request("JSON request body must be an object.")

    return payload, None


def _clean_string(value, field_name, max_length, required=True):
    """Validate a request string without accepting arbitrary objects."""
    if value is None:
        if required:
            return None, f"{field_name} is required."
        return "", None

    if not isinstance(value, str):
        return None, f"{field_name} must be a string."

    value = value.strip()

    if required and not value:
        return None, f"{field_name} is required."

    if len(value) > max_length:
        return None, f"{field_name} exceeds the maximum allowed length."

    if "\x00" in value:
        return None, f"{field_name} contains invalid characters."

    return value, None


def _decision_from_result(result):
    """
    Normalize a trusted verification-service result.

    Client-provided decision values are never passed into this function.
    Unknown, ambiguous, or malformed results require manual review.
    """
    if isinstance(result, bool):
        return "ALLOW" if result else "DENY"

    if isinstance(result, str):
        normalized = result.strip().upper()
        if normalized in {"ALLOW", "AUTHORIZED", "APPROVED", "VALID", "SUCCESS"}:
            return "ALLOW"
        if normalized in {"DENY", "DENIED", "BLOCKED", "BLACKLISTED", "INVALID", "REJECTED", "FAILED"}:
            return "DENY"
        if normalized in {"REVIEW_REQUIRED", "REVIEW", "UNKNOWN", "UNCERTAIN", "PENDING"}:
            return "REVIEW_REQUIRED"
        return "REVIEW_REQUIRED"

    if isinstance(result, dict):
        # Prefer an explicit decision from the verification service.
        for key in ("decision", "status", "result"):
            value = result.get(key)
            if isinstance(value, str):
                normalized = value.strip().upper()
                if normalized in {
                    "ALLOW", "AUTHORIZED", "APPROVED", "VALID", "SUCCESS"
                }:
                    return "ALLOW"
                if normalized in {
                    "DENY", "DENIED", "BLOCKED", "BLACKLISTED",
                    "INVALID", "REJECTED", "FAILED"
                }:
                    return "DENY"
                if normalized in {
                    "REVIEW_REQUIRED", "REVIEW", "UNKNOWN", "UNCERTAIN",
                    "PENDING"
                }:
                    return "REVIEW_REQUIRED"

        # Support common boolean fields returned by existing service layers.
        for key in ("authorized", "valid", "verified", "allowed", "success"):
            if key in result and isinstance(result[key], bool):
                return "ALLOW" if result[key] else "DENY"

        # A result with an explicit error but no recognized decision fails
        # closed rather than assuming authorization.
        return "REVIEW_REQUIRED"

    if isinstance(result, (tuple, list)) and result:
        return _decision_from_result(result[0])

    return "REVIEW_REQUIRED"


def _safe_result_data(result):
    """Expose a conservative subset of a verification result."""
    if isinstance(result, dict):
        allowed_keys = {
            "message",
            "reason",
            "status",
            "decision",
            "vehicle_number",
            "plate_number",
            "confidence",
            "verification_method",
            "pass_number",
            "pass_id",
            "pass_status",
            "pass_gate",
            "valid_from",
            "valid_until",
            "visitor_id",
            "visitor_name",
            "vehicle_id",
        }

        safe = {}
        for key in allowed_keys:
            if key not in result:
                continue

            value = result[key]
            if value is None or isinstance(value, (str, int, float, bool)):
                safe[key] = value

        # Never expose raw image data, tokens, internal exception strings,
        # full model objects, or arbitrary nested service output.
        return safe

    if isinstance(result, (tuple, list)) and result:
        return _safe_result_data(result[0])

    return {}


def _result_message(result, fallback):
    if isinstance(result, dict):
        for key in ("message", "reason"):
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                # Do not return long or multiline internal error details.
                cleaned = " ".join(value.split())
                if len(cleaned) <= 240:
                    return cleaned
    return fallback


# ---------------------------------------------------------------------------
# Image validation and AI pipeline
# ---------------------------------------------------------------------------

def _get_pipeline():
    """Initialize the vehicle detection pipeline only when first needed."""
    global _pipeline

    if _pipeline is not None:
        return _pipeline

    with _pipeline_lock:
        if _pipeline is not None:
            return _pipeline

        from ai.detection import VehicleDetectionPipeline

        _pipeline = VehicleDetectionPipeline()
        return _pipeline


def _read_uploaded_image():
    """
    Read one multipart image upload, enforce size limits, and validate bytes.

    Returns:
        (frame, error_response)
    """
    if not request.mimetype or request.mimetype.lower() != "multipart/form-data":
        return None, _bad_request(
            "Content-Type must be multipart/form-data with an image file."
        )

    uploaded = request.files.get("image") or request.files.get("file")
    if uploaded is None:
        return None, _bad_request("An image file is required.")

    if not uploaded.filename:
        return None, _bad_request("The uploaded image has no filename.")

    # Content-Type and extension are not trusted as proof that bytes are an
    # image. The actual data must decode successfully with OpenCV.
    try:
        raw = uploaded.stream.read(MAX_IMAGE_SIZE + 1)
    except RequestEntityTooLarge:
        return None, _too_large()
    except Exception:
        return None, _bad_request("Unable to read the uploaded image.")

    if not raw:
        return None, _bad_request("The uploaded image is empty.")

    if len(raw) > MAX_IMAGE_SIZE:
        return None, _too_large()

    try:
        encoded = np.frombuffer(raw, dtype=np.uint8)
        frame = cv2.imdecode(encoded, cv2.IMREAD_COLOR)
    except (cv2.error, ValueError, TypeError):
        frame = None

    if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
        return None, _bad_request("The uploaded file is not a valid image.")

    if len(frame.shape) != 3 or frame.shape[2] != 3:
        return None, _bad_request("The uploaded image has an unsupported format.")

    height, width = frame.shape[:2]
    if width < 2 or height < 2:
        return None, _bad_request("The uploaded image dimensions are invalid.")

    # Guard against unreasonable decoded dimensions and memory consumption.
    if width * height > 25_000_000:
        return None, _bad_request("The uploaded image dimensions are too large.")

    return frame, None


def _json_safe(value, depth=0):
    """Convert AI output to JSON-safe, bounded data without exposing images."""
    if depth > 5:
        return None

    if value is None or isinstance(value, (str, bool, int)):
        if isinstance(value, str):
            return value[:500]
        return value

    if isinstance(value, float):
        if not np.isfinite(value):
            return None
        return value

    if isinstance(value, np.generic):
        return _json_safe(value.item(), depth + 1)

    if isinstance(value, np.ndarray):
        # Large arrays often contain frames or image tensors; do not serialize
        # them to the client.
        if value.size > 100:
            return None
        return _json_safe(value.tolist(), depth + 1)

    if isinstance(value, dict):
        output = {}
        blocked = {
            "frame", "image", "image_data", "raw_image", "crop",
            "crops", "tensor", "embedding", "debug_image", "annotated_frame",
        }
        for key, item in list(value.items())[:100]:
            key_string = str(key)[:80]
            if key_string.lower() in blocked:
                continue
            output[key_string] = _json_safe(item, depth + 1)
        return output

    if isinstance(value, (list, tuple)):
        return [_json_safe(item, depth + 1) for item in value[:100]]

    # Objects such as NumPy image views, model instances, and exceptions are
    # deliberately not serialized.
    return None


def _run_detection(frame):
    """Run the actual detection pipeline on the decoded uploaded frame."""
    pipeline = _get_pipeline()
    if not hasattr(pipeline, "process_frame"):
        raise RuntimeError("Detection pipeline is not configured correctly.")

    result = pipeline.process_frame(frame)
    if result is None:
        return None

    return result


def _extract_plate_text(detection_result):
    """Extract a plausible plate string from structured pipeline output."""
    candidates = []

    def visit(value, depth=0):
        if depth > 5:
            return

        if isinstance(value, dict):
            for key, item in value.items():
                key_lower = str(key).lower()
                if key_lower in {
                    "plate_number", "vehicle_number", "license_plate",
                    "license_plate_text", "plate_text", "text", "number_plate",
                }:
                    if isinstance(item, str):
                        candidates.append(item)
                elif isinstance(item, (dict, list, tuple)):
                    visit(item, depth + 1)

        elif isinstance(value, (list, tuple)):
            for item in value[:100]:
                if isinstance(item, (dict, list, tuple)):
                    visit(item, depth + 1)

    visit(detection_result)

    for candidate in candidates:
        cleaned = "".join(ch for ch in candidate.upper() if ch.isalnum())
        if 4 <= len(cleaned) <= MAX_VEHICLE_NUMBER_LENGTH:
            return candidate.strip()

    return None


# ---------------------------------------------------------------------------
# Verification endpoints
# ---------------------------------------------------------------------------

@api.route("/verify-qr", methods=["POST"])
@_staff_api("pass_verification")
def verify_qr():
    """
    Verify a QR payload supplied as JSON or decode a QR code from an image.

    Image requests must upload a multipart file under `image` or `file`.
    Successful verification only returns a decision; it does not create an
    entry log or activate physical hardware.
    """
    try:
        if request.mimetype and request.mimetype.lower() == "multipart/form-data":
            frame, error = _read_uploaded_image()
            if error:
                return error

            try:
                decoded = decode_qr_image(frame)
            except Exception:
                logger.exception("QR image decoding failed.")
                return _review(
                    "The QR code could not be decoded. Manual verification is required.",
                    data={},
                )

            if not isinstance(decoded, str) or not decoded.strip():
                return _deny("No readable QR code was found.", data={})

            qr_payload, validation_error = _clean_string(
                decoded,
                "QR payload",
                MAX_QR_PAYLOAD_LENGTH,
            )
            if validation_error:
                return _bad_request(validation_error)

        else:
            payload, error = _json_object()
            if error:
                return error

            qr_payload, validation_error = _clean_string(
                payload.get("qr_payload", payload.get("payload")),
                "qr_payload",
                MAX_QR_PAYLOAD_LENGTH,
            )
            if validation_error:
                return _bad_request(validation_error)

        if not _consume_guard_scan():
            return _forbidden("This guard account has reached its scan limit.")

        gate = (
            getattr(current_user, "assigned_gate", None)
            or current_app.config.get("DEFAULT_GATE")
        )
        result = verify_qr_pass(
            qr_payload,
            gate=gate,
            consume_scan=True,
        )
        decision = _decision_from_result(result)
        data = _safe_result_data(result)
        message = _result_message(result, "QR verification completed.")

        if decision == "ALLOW":
            return _allow(message, data)
        if decision == "DENY":
            return _deny(message, data)
        return _review(
            message if message != "QR verification completed."
            else "QR verification is inconclusive. Manual review is required.",
            data,
        )

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error during QR verification.")
        return _server_error()
    except Exception:
        logger.exception("Unexpected error during QR verification.")
        return _server_error()


@api.route("/verify-pass", methods=["POST"])
@_staff_api("pass_verification")
def verify_pass():
    """Verify a manual pass number without recording an entry."""
    try:
        payload, error = _json_object()
        if error:
            return error

        pass_number, validation_error = _clean_string(
            payload.get("pass_number"),
            "pass_number",
            MAX_PASS_NUMBER_LENGTH,
        )
        if validation_error:
            return _bad_request(validation_error)

        result = verify_manual_pass(
            pass_number,
            gate=(
                getattr(current_user, "assigned_gate", None)
                or current_app.config.get("DEFAULT_GATE")
            ),
        )
        decision = _decision_from_result(result)
        data = _safe_result_data(result)
        message = _result_message(result, "Pass verification completed.")

        if decision == "ALLOW":
            return _allow(message, data)
        if decision == "DENY":
            return _deny(message, data)
        return _review(
            message if message != "Pass verification completed."
            else "Pass verification is inconclusive. Manual review is required.",
            data,
        )

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error during manual pass verification.")
        return _server_error()
    except Exception:
        logger.exception("Unexpected error during manual pass verification.")
        return _server_error()


@api.route("/detect-plate", methods=["POST"])
@_staff_api("vehicle_verification")
def detect_plate():
    """
    Run the vehicle detection pipeline against an uploaded image.

    The detection output is passed to the existing ANPR verification service.
    The client cannot supply a trusted authorization decision.
    """
    try:
        frame, error = _read_uploaded_image()
        if error:
            return error

        try:
            detection_result = _run_detection(frame)
        except Exception:
            logger.exception("Vehicle detection pipeline failed.")
            return _review(
                "Vehicle detection is temporarily unavailable. Manual review is required.",
                data={},
            )

        if detection_result is None:
            return _review(
                "No reliable vehicle detection result was produced.",
                data={},
            )

        plate_text = _extract_plate_text(detection_result)
        safe_detection = _json_safe(detection_result)
        data = {
            "detection": safe_detection if isinstance(safe_detection, dict) else {
                "result": safe_detection
            }
        }

        if not plate_text:
            return _review(
                "No reliable number plate text was detected. Manual review is required.",
                data,
            )

        data["vehicle_number"] = plate_text

        try:
            verification_result = verify_anpr_result(
                detection_result,
                gate=(
                    getattr(current_user, "assigned_gate", None)
                    or current_app.config.get("DEFAULT_GATE")
                ),
            )
        except Exception:
            logger.exception("ANPR verification service failed.")
            return _review(
                "A plate was detected, but authorization could not be verified.",
                data,
            )

        decision = _decision_from_result(verification_result)
        service_data = _safe_result_data(verification_result)
        data.update(service_data)

        message = _result_message(
            verification_result,
            "Number plate detection and verification completed.",
        )

        if decision == "ALLOW":
            return _allow(message, data)
        if decision == "DENY":
            return _deny(message, data)
        return _review(
            message if message != "Number plate detection and verification completed."
            else "The detected plate requires manual review.",
            data,
        )

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error during plate detection.")
        return _server_error()
    except Exception:
        logger.exception("Unexpected error during plate detection.")
        return _server_error()


@api.route("/verify-vehicle", methods=["POST"])
@_staff_api("vehicle_verification")
def verify_vehicle():
    """Verify a vehicle number using the existing verification service."""
    try:
        payload, error = _json_object()
        if error:
            return error

        vehicle_number, validation_error = _clean_string(
            payload.get("vehicle_number", payload.get("plate_number")),
            "vehicle_number",
            MAX_VEHICLE_NUMBER_LENGTH,
        )
        if validation_error:
            return _bad_request(validation_error)

        confidence = payload.get("confidence")
        if confidence is not None:
            if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
                return _bad_request("confidence must be a number between 0 and 1.")
            confidence = float(confidence)
            if not np.isfinite(confidence) or not 0 <= confidence <= 1:
                return _bad_request("confidence must be a number between 0 and 1.")

        pass_number = payload.get("pass_number")
        if pass_number is not None:
            pass_number, validation_error = _clean_string(
                pass_number,
                "pass_number",
                MAX_PASS_NUMBER_LENGTH,
                required=False,
            )
            if validation_error:
                return _bad_request(validation_error)

        # Only pass the explicitly supported service arguments. Do not accept
        # a client-supplied `decision`, `authorized`, or `verified` field.
        result = verify_vehicle_number(
            vehicle_number,
            confidence=confidence,
            pass_number=pass_number or None,
            gate=(
                getattr(current_user, "assigned_gate", None)
                or current_app.config.get("DEFAULT_GATE")
            ),
        )

        decision = _decision_from_result(result)
        data = _safe_result_data(result)
        message = _result_message(result, "Vehicle verification completed.")

        if decision == "ALLOW":
            return _allow(message, data)
        if decision == "DENY":
            return _deny(message, data)
        return _review(
            message if message != "Vehicle verification completed."
            else "Vehicle verification is inconclusive. Manual review is required.",
            data,
        )

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error during vehicle verification.")
        return _server_error()
    except Exception:
        logger.exception("Unexpected error during vehicle verification.")
        return _server_error()


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------

def _alert_public_record(alert):
    """
    Return a minimized alert representation.

    Do not serialize whole ORM models or expose tokens, personal documents,
    detailed visitor records, or internal metadata.
    """
    if isinstance(alert, dict):
        source = alert
        getter = source.get
    else:
        getter = lambda key, default=None: getattr(alert, key, default)

    allowed = {}

    for key in ("id", "title", "message", "type", "severity", "status", "gate"):
        value = getter(key)
        if value is None:
            continue

        if isinstance(value, (str, int, float, bool)):
            if isinstance(value, str):
                value = " ".join(value.split())[:300]
            allowed[key] = value

    for key in ("created_at", "created", "timestamp"):
        value = getter(key)
        if value is None:
            continue

        if isinstance(value, datetime):
            allowed["created_at"] = value.isoformat()
            break

        if isinstance(value, date):
            allowed["created_at"] = value.isoformat()
            break

        if isinstance(value, str):
            allowed["created_at"] = value[:64]
            break

    return allowed


@api.route("/alerts", methods=["GET"])
@_staff_api("alerts")
def alerts():
    """Return recent, minimized security alerts for authorized staff."""
    try:
        raw_limit = request.args.get("limit", str(DEFAULT_ALERT_LIMIT))
        try:
            limit = int(raw_limit)
        except (TypeError, ValueError):
            return _bad_request("limit must be an integer.")

        if not 1 <= limit <= MAX_ALERT_LIMIT:
            return _bad_request(
                f"limit must be between 1 and {MAX_ALERT_LIMIT}."
            )

        result = get_recent_alerts(limit=limit)

        if result is None:
            records = []
        elif isinstance(result, (list, tuple)):
            records = list(result)
        else:
            # Do not try to serialize an arbitrary object returned by a
            # service whose result shape is unknown.
            logger.warning("Alert service returned an unsupported result type.")
            records = []

        public_alerts = [_alert_public_record(item) for item in records[:limit]]

        return _response(
            True,
            "Recent alerts retrieved.",
            data={"alerts": public_alerts, "count": len(public_alerts)},
            decision=None,
            status=200,
        )

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while retrieving alerts.")
        return _server_error()
    except TypeError:
        # Support alert services that expose no limit keyword.
        try:
            result = get_recent_alerts()
            records = list(result) if isinstance(result, (list, tuple)) else []
            public_alerts = [
                _alert_public_record(item) for item in records[:limit]
            ]
            return _response(
                True,
                "Recent alerts retrieved.",
                data={"alerts": public_alerts, "count": len(public_alerts)},
                decision=None,
                status=200,
            )
        except Exception:
            logger.exception("Unable to retrieve recent alerts.")
            return _server_error()
    except Exception:
        logger.exception("Unexpected error while retrieving alerts.")
        return _server_error()


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------

def _model_column_names(model):
    """Return mapped database column names for a SQLAlchemy model."""
    try:
        return {column.key for column in inspect(model).columns}
    except Exception:
        return set()


def _first_existing_column(model, candidates):
    """Return the first candidate mapped on the model, if any."""
    available = _model_column_names(model)
    for name in candidates:
        if name in available:
            return getattr(model, name)
    return None


def _date_bounds():
    """Return local-day UTC-independent bounds for the current application day."""
    today = date.today()
    start = datetime.combine(today, time.min)
    end = start + timedelta(days=1)
    return start, end


def _count_today(column, start, end):
    if column is None:
        return None

    try:
        return int(
            db.session.query(func.count())
            .select_from(GateLog)
            .filter(column >= start, column < end)
            .scalar()
            or 0
        )
    except (SQLAlchemyError, TypeError, ValueError):
        return None


def _stats_count_by_action(action_column, start, end, action_values):
    """Count today's logs for a set of action labels."""
    if action_column is None:
        return None

    time_column = _first_existing_column(
        GateLog,
        ("entry_time", "created", "created_at", "timestamp"),
    )
    if time_column is None:
        return None

    try:
        query = db.session.query(func.count()).select_from(GateLog)
        query = query.filter(
            time_column >= start,
            time_column < end,
            func.lower(action_column).in_([v.lower() for v in action_values]),
        )
        return int(query.scalar() or 0)
    except (SQLAlchemyError, TypeError, ValueError):
        return None


def _stats_count_denied(status_column, start, end):
    """Count denied/blocked/rejected log records when the schema supports it."""
    if status_column is None:
        return None

    time_column = _first_existing_column(
        GateLog,
        ("created", "created_at", "entry_time", "timestamp"),
    )
    if time_column is None:
        return None

    try:
        return int(
            db.session.query(func.count())
            .select_from(GateLog)
            .filter(
                time_column >= start,
                time_column < end,
                func.lower(status_column).in_(
                    ["denied", "deny", "blocked", "rejected", "failed"]
                ),
            )
            .scalar()
            or 0
        )
    except (SQLAlchemyError, TypeError, ValueError):
        return None


@api.route("/stats", methods=["GET"])
@_staff_api("dashboard")
def stats():
    """
    Return statistics derived from actual GateLog rows.

    If the existing model does not expose a suitable column for a metric,
    that metric is returned as null instead of fabricating a value.
    """
    try:
        start, end = _date_bounds()

        entry_time = _first_existing_column(
            GateLog,
            ("entry_time", "created", "created_at", "timestamp"),
        )
        exit_time = _first_existing_column(
            GateLog,
            ("exit_time",),
        )
        action_column = _first_existing_column(
            GateLog,
            ("action",),
        )
        status_column = _first_existing_column(
            GateLog,
            ("status",),
        )

        entries = _stats_count_by_action(
            action_column,
            start,
            end,
            ("entry", "enter", "check_in", "check-in"),
        )

        exits = _stats_count_by_action(
            action_column,
            start,
            end,
            ("exit", "leave", "check_out", "check-out"),
        )

        if entries is None and entry_time is not None:
            # Count rows with a real entry timestamp. Only use this fallback
            # if action-based statistics cannot be computed.
            try:
                entries = int(
                    db.session.query(func.count())
                    .select_from(GateLog)
                    .filter(entry_time >= start, entry_time < end)
                    .scalar()
                    or 0
                )
            except (SQLAlchemyError, TypeError, ValueError):
                entries = None

        if exits is None and exit_time is not None:
            try:
                exits = int(
                    db.session.query(func.count())
                    .select_from(GateLog)
                    .filter(exit_time >= start, exit_time < end)
                    .scalar()
                    or 0
                )
            except (SQLAlchemyError, TypeError, ValueError):
                exits = None

        denied = _stats_count_denied(status_column, start, end)

        data = {
            "date": date.today().isoformat(),
            "entries_today": entries,
            "exits_today": exits,
            "denied_today": denied,
        }

        return _response(
            True,
            "Statistics retrieved from gate logs.",
            data=data,
            decision=None,
            status=200,
        )

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while retrieving statistics.")
        return _server_error()
    except Exception:
        logger.exception("Unexpected error while retrieving statistics.")
        return _server_error()


# ---------------------------------------------------------------------------
# JSON API error handlers
# ---------------------------------------------------------------------------

@api.errorhandler(RequestEntityTooLarge)
def handle_request_too_large(_error):
    return _too_large()


@api.errorhandler(400)
def handle_bad_request(_error):
    return _bad_request("The request is invalid.")


@api.errorhandler(401)
def handle_unauthorized(_error):
    return _unauthorized()


@api.errorhandler(403)
def handle_forbidden(_error):
    return _forbidden()


@api.errorhandler(413)
def handle_too_large(_error):
    return _too_large()


@api.errorhandler(500)
def handle_internal_error(_error):
    db.session.rollback()
    logger.exception("Unhandled API server error.")
    return _server_error()


@api.errorhandler(HTTPException)
def handle_http_exception(error):
    """Keep unexpected HTTP errors in the standard JSON envelope."""
    status = int(getattr(error, "code", 500) or 500)

    if status == 400:
        return _bad_request("The request is invalid.")
    if status == 401:
        return _unauthorized()
    if status == 403:
        return _forbidden()
    if status == 413:
        return _too_large()

    return _response(
        False,
        "The request could not be completed.",
        data={},
        decision=None,
        status=status if 400 <= status <= 599 else 500,
    )


@api.errorhandler(Exception)
def handle_unexpected_error(_error):
    """Prevent unhandled exceptions from leaking into API responses."""
    db.session.rollback()
    logger.exception("Unhandled exception in API blueprint.")
    return _server_error()