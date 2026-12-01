"""
GateKeeper AI - Server-Side Access Verification Service.

Verifies QR tokens, manual pass identifiers, registered vehicles, and ANPR
results against database records and current security restrictions.

Verification returns an authorization decision only. It never opens a
physical gate or writes gate activity logs.
"""

from __future__ import annotations

import logging
import math
import re
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from database.database import db
from database.models import Blacklist, Pass, Vehicle, Visitor
from services.pass_service import (
    check_pass_validity,
    consume_pass_scan,
    get_pass_by_number,
)
from services.qr_service import parse_qr_payload

logger = logging.getLogger(__name__)

ALLOW = "ALLOW"
DENY = "DENY"
REVIEW_REQUIRED = "REVIEW_REQUIRED"

ACTIVE = "active"
BLACKLISTED = "blacklisted"
MIN_ANPR_CONFIDENCE = 0.65


def _response(
    decision: str,
    message: str,
    pass_obj: Pass | None = None,
    visitor: Visitor | None = None,
    vehicle: Vehicle | None = None,
) -> dict[str, Any]:
    """Build a consistent verification response."""
    valid_from = getattr(pass_obj, "valid_from", None)
    valid_until = getattr(pass_obj, "valid_until", None)
    return {
        "success": decision == ALLOW,
        "decision": decision,
        "message": message,
        "pass_id": getattr(pass_obj, "id", None),
        "pass_number": getattr(pass_obj, "pass_number", None),
        "pass_status": getattr(pass_obj, "status", None),
        "pass_gate": getattr(pass_obj, "gate", None),
        "valid_from": valid_from.isoformat() if valid_from else None,
        "valid_until": valid_until.isoformat() if valid_until else None,
        "visitor_id": getattr(visitor, "id", None),
        "visitor_name": getattr(visitor, "name", None),
        "vehicle_id": getattr(vehicle, "id", None),
        "vehicle_number": getattr(vehicle, "vehicle_number", None),
    }


def normalize_vehicle_number(value: str) -> str:
    """
    Normalize a vehicle registration string.

    Uppercases the input and removes spaces and hyphens while retaining
    alphanumeric characters. Other punctuation is discarded.
    """
    if not isinstance(value, str):
        return ""

    return re.sub(r"[^A-Z0-9]", "", value.upper())


def _status(value: Any) -> str:
    """Normalize a database status value."""
    if value is None:
        return ""
    return str(value).strip().lower()


def _get_visitor(pass_obj: Pass) -> Visitor | None:
    """Retrieve the visitor linked to a pass."""
    visitor_id = getattr(pass_obj, "visitor_id", None)

    if visitor_id is None:
        return None

    return db.session.get(Visitor, visitor_id)


def _get_linked_vehicle(pass_obj: Pass) -> Vehicle | None:
    """Retrieve the vehicle linked to a pass, if any."""
    vehicle_id = getattr(pass_obj, "vehicle_id", None)

    if vehicle_id is None:
        return None

    return db.session.get(Vehicle, vehicle_id)


def _vehicle_is_blacklisted(vehicle: Vehicle) -> bool:
    """
    Check the vehicle status and active blacklist records.

    A matching blacklist record with no status is treated conservatively as
    active. Only explicitly inactive blacklist entries are ignored.
    """
    if _status(getattr(vehicle, "status", None)) == BLACKLISTED:
        return True

    vehicle_number = normalize_vehicle_number(
        getattr(vehicle, "vehicle_number", "") or ""
    )

    if not vehicle_number:
        return False

    records = Blacklist.query.all()

    for record in records:
        record_number = normalize_vehicle_number(
            getattr(record, "vehicle_number", "") or ""
        )

        if record_number != vehicle_number:
            continue

        record_status = _status(getattr(record, "status", None))

        if record_status != "inactive":
            return True

    return False


def _validate_vehicle(vehicle: Vehicle) -> tuple[bool, str]:
    """Validate that a vehicle is active and not blacklisted."""
    vehicle_status = _status(getattr(vehicle, "status", None))

    if vehicle_status == BLACKLISTED:
        return False, "Vehicle is blacklisted."

    if vehicle_status != ACTIVE:
        return False, "Vehicle is inactive or has an invalid status."

    if _vehicle_is_blacklisted(vehicle):
        return False, "Vehicle appears on the security blacklist."

    return True, "Vehicle is active and not blacklisted."


def _validate_pass(
    pass_obj: Pass,
    expected_vehicle: Vehicle | None = None,
    expected_gate: str | None = None,
) -> dict[str, Any]:
    """
    Apply common pass, visitor, and linked-vehicle authorization checks.

    If expected_vehicle is provided, the pass must explicitly link to that
    exact vehicle record.
    """
    visitor: Visitor | None = None
    vehicle: Vehicle | None = None

    try:
        validity = check_pass_validity(pass_obj)

        if not isinstance(validity, dict) or validity.get("valid") is not True:
            reason = (
                validity.get("reason", "Pass is not valid.")
                if isinstance(validity, dict)
                else "Unable to validate pass."
            )
            return _response(DENY, reason, pass_obj, visitor, vehicle)

        pass_gate = (getattr(pass_obj, "gate", None) or "").strip().casefold()
        if pass_gate and expected_gate and pass_gate != expected_gate.strip().casefold():
            return _response(
                DENY,
                "Pass is not valid for this gate.",
                pass_obj,
                visitor,
                vehicle,
            )

        visitor = _get_visitor(pass_obj)

        if visitor is None:
            return _response(
                DENY,
                "The pass references a missing visitor record.",
                pass_obj,
            )

        vehicle = _get_linked_vehicle(pass_obj)

        if getattr(pass_obj, "vehicle_id", None) is not None and vehicle is None:
            return _response(
                DENY,
                "The pass references a missing vehicle record.",
                pass_obj,
                visitor,
            )

        if vehicle is not None:
            vehicle_valid, vehicle_message = _validate_vehicle(vehicle)

            if not vehicle_valid:
                return _response(
                    DENY,
                    vehicle_message,
                    pass_obj,
                    visitor,
                    vehicle,
                )

        if expected_vehicle is not None:
            if vehicle is None:
                return _response(
                    DENY,
                    "The pass is not linked to a vehicle.",
                    pass_obj,
                    visitor,
                    vehicle,
                )

            if vehicle.id != expected_vehicle.id:
                return _response(
                    DENY,
                    "The pass is not authorized for the detected vehicle.",
                    pass_obj,
                    visitor,
                    vehicle,
                )

        return _response(
            ALLOW,
            "Pass is valid and security checks passed.",
            pass_obj,
            visitor,
            vehicle,
        )

    except SQLAlchemyError:
        logger.exception("Database error during pass authorization.")
        return _response(
            DENY,
            "Unable to verify pass authorization because of a database error.",
            pass_obj,
            visitor,
            vehicle,
        )

    except Exception:
        logger.exception("Unexpected error during pass authorization.")
        return _response(
            DENY,
            "An unexpected error occurred during pass verification.",
            pass_obj,
            visitor,
            vehicle,
        )


def verify_qr_pass(
    qr_payload: str,
    gate: str | None = None,
    consume_scan: bool = False,
) -> dict[str, Any]:
    """
    Verify a QR payload against its stored authorization token.

    The QR payload must contain the expected GKAI1 version prefix and a valid
    token. A readable pass number is never used as a substitute for the token.
    """
    try:
        parsed = parse_qr_payload(qr_payload)

        if not isinstance(parsed, dict) or parsed.get("success") is not True:
            message = (
                parsed.get("message", "Invalid QR payload.")
                if isinstance(parsed, dict)
                else "Invalid QR payload."
            )
            return _response(DENY, message)

        token = parsed.get("token")

        if not isinstance(token, str) or not token:
            return _response(DENY, "QR payload does not contain a valid token.")

        # Token matching is performed server-side. Never use pass_number as
        # the QR authorization secret.
        pass_obj = Pass.query.filter_by(qr_code=token).first()

        if pass_obj is None:
            return _response(DENY, "QR token is unknown or has been revoked.")

        result = _validate_pass(pass_obj, expected_gate=gate)
        if result["decision"] == ALLOW and consume_scan:
            if not consume_pass_scan(pass_obj.id):
                return _response(
                    DENY,
                    "Pass scan limit has been exceeded.",
                    pass_obj,
                    _get_visitor(pass_obj),
                    _get_linked_vehicle(pass_obj),
                )
        return result

    except SQLAlchemyError:
        logger.exception("Database error during QR pass verification.")
        return _response(
            DENY,
            "Unable to verify QR pass because of a database error.",
        )

    except Exception:
        logger.exception("Unexpected error during QR pass verification.")
        return _response(
            DENY,
            "An unexpected error occurred during QR verification.",
        )


def verify_manual_pass(
    pass_number: str,
    gate: str | None = None,
) -> dict[str, Any]:
    """
    Verify a pass using its human-readable pass number.

    The identifier locates a database record but does not bypass pass status,
    validity, visitor, vehicle, or blacklist checks.
    """
    try:
        if not isinstance(pass_number, str) or not pass_number.strip():
            return _response(DENY, "A valid pass number is required.")

        pass_obj = get_pass_by_number(pass_number.strip())

        if pass_obj is None:
            return _response(DENY, "Pass number was not found.")

        return _validate_pass(pass_obj, expected_gate=gate)

    except SQLAlchemyError:
        logger.exception("Database error during manual pass verification.")
        return _response(
            DENY,
            "Unable to verify manual pass because of a database error.",
        )

    except Exception:
        logger.exception("Unexpected error during manual pass verification.")
        return _response(
            DENY,
            "An unexpected error occurred during manual pass verification.",
        )


def verify_vehicle_number(
    vehicle_number: str,
    confidence: float | None = None,
    pass_number: str | None = None,
    gate: str | None = None,
) -> dict[str, Any]:
    """
    Verify a registered vehicle and its required pass authorization.

    If pass_number is supplied, that pass must be valid and explicitly linked
    to the identified vehicle. Otherwise, an active, currently valid pass
    explicitly linked to the vehicle must be found.

    Vehicle registration alone never grants access.
    """
    try:
        normalized_number = normalize_vehicle_number(vehicle_number)

        if not normalized_number:
            return _response(DENY, "A valid vehicle registration is required.")

        if confidence is not None:
            if isinstance(confidence, bool) or not isinstance(
                confidence, (int, float)
            ):
                return _response(
                    REVIEW_REQUIRED,
                    "Vehicle recognition confidence is invalid.",
                )

            if not math.isfinite(float(confidence)):
                return _response(
                    REVIEW_REQUIRED,
                    "Vehicle recognition confidence is invalid.",
                )

            if not 0.0 <= float(confidence) <= 1.0:
                return _response(
                    REVIEW_REQUIRED,
                    "Vehicle recognition confidence is outside the valid range.",
                )

            if float(confidence) < MIN_ANPR_CONFIDENCE:
                return _response(
                    REVIEW_REQUIRED,
                    "Vehicle recognition confidence is too low for automatic verification.",
                )

        # Query all records and compare normalized values. This handles
        # formatting differences such as spaces and hyphens consistently.
        vehicles = Vehicle.query.all()

        matching_vehicles = [
            vehicle
            for vehicle in vehicles
            if normalize_vehicle_number(
                getattr(vehicle, "vehicle_number", "") or ""
            )
            == normalized_number
        ]

        if not matching_vehicles:
            return _response(
                DENY,
                "Vehicle is not registered.",
            )

        if len(matching_vehicles) > 1:
            return _response(
                REVIEW_REQUIRED,
                "Multiple vehicle records match this registration; guard review is required.",
            )

        vehicle = matching_vehicles[0]

        vehicle_valid, vehicle_message = _validate_vehicle(vehicle)

        if not vehicle_valid:
            return _response(
                DENY,
                vehicle_message,
                vehicle=vehicle,
            )

        if pass_number is not None:
            if not isinstance(pass_number, str) or not pass_number.strip():
                return _response(
                    DENY,
                    "A valid pass number is required.",
                    vehicle=vehicle,
                )

            pass_obj = get_pass_by_number(pass_number.strip())

            if pass_obj is None:
                return _response(
                    DENY,
                    "Pass number was not found.",
                    vehicle=vehicle,
                )

            return _validate_pass(
                pass_obj,
                expected_vehicle=vehicle,
                expected_gate=gate,
            )

        # No pass identifier was supplied. Search only passes explicitly
        # linked to this vehicle and evaluate each against the common checks.
        linked_passes = (
            Pass.query.filter_by(vehicle_id=vehicle.id)
            .order_by(Pass.created_at.desc(), Pass.id.desc())
            .all()
        )

        if not linked_passes:
            return _response(
                DENY,
                "No pass is linked to this vehicle.",
                vehicle=vehicle,
            )

        for pass_obj in linked_passes:
            result = _validate_pass(
                pass_obj,
                expected_vehicle=vehicle,
                expected_gate=gate,
            )

            if result["decision"] == ALLOW:
                return result

        return _response(
            DENY,
            "No currently valid authorized pass was found for this vehicle.",
            vehicle=vehicle,
        )

    except SQLAlchemyError:
        logger.exception("Database error during vehicle verification.")
        return _response(
            DENY,
            "Unable to verify vehicle because of a database error.",
        )

    except Exception:
        logger.exception("Unexpected error during vehicle verification.")
        return _response(
            DENY,
            "An unexpected error occurred during vehicle verification.",
        )


def verify_anpr_result(
    detection_result: dict[str, Any],
    pass_number: str | None = None,
    gate: str | None = None,
) -> dict[str, Any]:
    """
    Verify the output of the vehicle detection pipeline.

    Failed detections and confidence scores below 0.65 require manual review.
    A successful OCR result is not itself an authorization decision.
    """
    if not isinstance(detection_result, dict):
        return _response(
            REVIEW_REQUIRED,
            "Vehicle detection result is missing or malformed.",
        )

    if detection_result.get("success") is not True:
        message = detection_result.get("message")

        if not isinstance(message, str) or not message.strip():
            message = "Vehicle detection failed; guard review is required."

        return _response(REVIEW_REQUIRED, message)

    vehicle_number = detection_result.get("vehicle_number")
    confidence = detection_result.get("confidence")

    if not isinstance(vehicle_number, str) or not vehicle_number.strip():
        return _response(
            REVIEW_REQUIRED,
            "No readable vehicle registration was detected.",
        )

    if isinstance(confidence, bool) or not isinstance(
        confidence, (int, float)
    ):
        return _response(
            REVIEW_REQUIRED,
            "Vehicle recognition confidence is missing or invalid.",
        )

    confidence_value = float(confidence)

    if not math.isfinite(confidence_value) or not (
        0.0 <= confidence_value <= 1.0
    ):
        return _response(
            REVIEW_REQUIRED,
            "Vehicle recognition confidence is invalid.",
        )

    if confidence_value < MIN_ANPR_CONFIDENCE:
        return _response(
            REVIEW_REQUIRED,
            "Vehicle recognition confidence is below the required threshold.",
        )

    return verify_vehicle_number(
        vehicle_number=vehicle_number,
        confidence=confidence_value,
        pass_number=pass_number,
        gate=gate,
    )