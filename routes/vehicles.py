# routes/vehicles.py

import logging

from flask import (
    Blueprint,
    abort,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import login_required, current_user
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from database.database import db
from database.models import Vehicle, Blacklist
from utils.decorators import admin_required, module_required, staff_required
from utils.validators import normalize_vehicle_number


vehicles = Blueprint("vehicles", __name__, url_prefix="/vehicles")

logger = logging.getLogger(__name__)

VALID_VEHICLE_STATUSES = {"active", "inactive", "blacklisted"}


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------

def _is_admin():
    """Return True when the authenticated user has the admin role."""
    return (
        str(getattr(current_user, "role", "") or "").strip().lower()
        == "admin"
    )


def _normalize_number(value):
    """
    Normalize a vehicle number using the existing project validator.

    Return None for empty or invalid input. The exact normalization policy
    remains centralized in utils.validators.normalize_vehicle_number.
    """
    value = (value or "").strip()

    if not value:
        return None

    try:
        normalized = normalize_vehicle_number(value)
    except (ValueError, TypeError, AttributeError):
        return None

    if normalized is None or normalized is False:
        return None

    normalized = str(normalized).strip().upper()

    return normalized or None


def _vehicle_query_number():
    """Read and normalize a vehicle number from the submitted form."""
    return _normalize_number(request.form.get("vehicle_number"))


def _find_vehicle(vehicle_id):
    """Return a vehicle or raise HTTP 404."""
    vehicle = db.session.get(Vehicle, vehicle_id)

    if vehicle is None:
        abort(404, description="Vehicle not found.")

    return vehicle


def _find_blacklist_records(normalized_number):
    """
    Find blacklist entries for a normalized vehicle number.

    Whitespace is trimmed and case is ignored. Vehicle numbers are also
    normalized before being stored by this module.
    """
    if not normalized_number:
        return []

    return (
        Blacklist.query
        .filter(
            func.upper(func.trim(Blacklist.vehicle_number))
            == normalized_number
        )
        .order_by(Blacklist.id.desc())
        .all()
    )


def _has_active_blacklist(normalized_number):
    """Return True if any matching blacklist record is active."""
    records = _find_blacklist_records(normalized_number)

    return any(
        str(getattr(record, "status", "") or "").strip().lower()
        == "active"
        for record in records
    )


def _has_inactive_blacklist(normalized_number):
    """Return True if a matching inactive blacklist record exists."""
    records = _find_blacklist_records(normalized_number)

    return any(
        str(getattr(record, "status", "") or "").strip().lower()
        == "inactive"
        for record in records
    )


def _vehicle_form_data(vehicle=None):
    """Build form data using only defined Vehicle fields."""
    if vehicle is None:
        return {
            "vehicle_number": "",
            "owner_name": "",
            "vehicle_type": "",
            "status": "active",
        }

    return {
        "vehicle_number": vehicle.vehicle_number or "",
        "owner_name": vehicle.owner_name or "",
        "vehicle_type": vehicle.vehicle_type or "",
        "status": vehicle.status or "active",
    }


def _validate_vehicle_form(data, vehicle_id=None):
    """
    Validate the vehicle form.

    Duplicate detection uses the normalized vehicle number and excludes
    the record currently being edited.
    """
    errors = []

    if not data["vehicle_number"]:
        errors.append("Vehicle number is required.")
    else:
        normalized = _normalize_number(data["vehicle_number"])

        if not normalized:
            errors.append("Enter a valid vehicle registration number.")
        else:
            duplicate_query = Vehicle.query.filter(
                func.upper(func.trim(Vehicle.vehicle_number)) == normalized
            )

            if vehicle_id is not None:
                duplicate_query = duplicate_query.filter(
                    Vehicle.id != vehicle_id
                )

            if duplicate_query.first() is not None:
                errors.append(
                    "A vehicle with this registration number already exists."
                )

    if not data["owner_name"]:
        errors.append("Vehicle owner name is required.")
    elif len(data["owner_name"]) > 150:
        errors.append("Owner name must not exceed 150 characters.")

    if not data["vehicle_type"]:
        errors.append("Vehicle type is required.")
    elif len(data["vehicle_type"]) > 50:
        errors.append("Vehicle type must not exceed 50 characters.")

    status = data["status"].lower()

    if status not in VALID_VEHICLE_STATUSES:
        errors.append("Select a valid vehicle status.")

    # A vehicle with an active blacklist entry must not be reactivated
    # by changing its status through the ordinary edit form.
    normalized = _normalize_number(data["vehicle_number"])

    if (
        normalized
        and status == "active"
        and _has_active_blacklist(normalized)
    ):
        errors.append(
            "This vehicle is actively blacklisted and cannot be marked active."
        )

    return errors


def _render_vehicle_form(vehicle=None, mode="add", errors=None, form_data=None):
    """Render the existing vehicle template for add, edit, or details."""
    return render_template(
        "admin/vehicles.html",
        vehicles=[vehicle] if vehicle else [],
        vehicle=vehicle,
        mode=mode,
        errors=errors or [],
        form_data=form_data or _vehicle_form_data(vehicle),
        is_admin=_is_admin(),
        search_query="",
        status_filter="",
    )


def _render_blacklist(records=None, search_query="", status_filter=""):
    """Render the existing blacklist template with consistent context."""
    return render_template(
        "admin/blacklist.html",
        blacklist=records or [],
        blacklist_records=records or [],
        vehicles=Vehicle.query.order_by(Vehicle.id.desc()).all(),
        mode="blacklist",
        search_query=search_query,
        status_filter=status_filter,
        is_admin=_is_admin(),
    )


def _sync_vehicle_status(normalized_number):
    """
    Synchronize the matching vehicle status with blacklist state.

    Active blacklist records take precedence. Removing an active blacklist
    record does not automatically activate a vehicle that has an inactive
    blacklist record.
    """
    vehicle_query = Vehicle.query.filter(
        func.upper(func.trim(Vehicle.vehicle_number)) == normalized_number
    )

    vehicle = vehicle_query.first()

    if vehicle is None:
        return

    records = _find_blacklist_records(normalized_number)

    active_blacklist = any(
        str(record.status or "").strip().lower() == "active"
        for record in records
    )

    inactive_blacklist = any(
        str(record.status or "").strip().lower() == "inactive"
        for record in records
    )

    if active_blacklist:
        vehicle.status = "blacklisted"
    elif inactive_blacklist:
        # Do not silently reactivate a vehicle when a historical blacklist
        # record remains inactive and the vehicle's prior restriction is
        # unknown.
        if str(vehicle.status or "").strip().lower() == "blacklisted":
            vehicle.status = "inactive"


def _get_form_value(name, default=""):
    return (request.form.get(name) or default).strip()


def _set_vehicle_status_from_blacklist(vehicle, normalized_number):
    """
    Enforce the blacklist restriction before saving a vehicle status.

    This prevents an ordinary edit from overriding an active blacklist.
    """
    if _has_active_blacklist(normalized_number):
        vehicle.status = "blacklisted"


# ---------------------------------------------------------------------
# Vehicle listing and search
# ---------------------------------------------------------------------

@vehicles.route("/", methods=["GET"], endpoint="index")
@vehicles.route("/", methods=["GET"])
@login_required
@staff_required
@module_required("vehicle_management")
def list_vehicles():
    """List vehicles, supporting search and status filtering."""
    search_query = (request.args.get("q") or "").strip()
    status_filter = (request.args.get("status") or "").strip().lower()

    query = Vehicle.query

    if search_query:
        normalized_search = _normalize_number(search_query)
        pattern = f"%{search_query}%"

        search_conditions = [
            Vehicle.vehicle_number.ilike(pattern),
            Vehicle.owner_name.ilike(pattern),
            Vehicle.vehicle_type.ilike(pattern),
        ]

        if normalized_search:
            search_conditions.append(
                func.upper(func.trim(Vehicle.vehicle_number))
                == normalized_search
            )

        query = query.filter(or_(*search_conditions))

    if status_filter:
        if status_filter in VALID_VEHICLE_STATUSES:
            query = query.filter(
                func.lower(Vehicle.status) == status_filter
            )
        else:
            flash("Invalid vehicle status filter.", "warning")

    vehicle_records = query.order_by(Vehicle.id.desc()).all()

    return render_template(
        "admin/vehicles.html",
        vehicles=vehicle_records,
        vehicle=None,
        mode="list",
        is_admin=_is_admin(),
        search_query=search_query,
        status_filter=status_filter,
        errors=[],
        form_data={},
    )


# ---------------------------------------------------------------------
# Add vehicle
# ---------------------------------------------------------------------

@vehicles.route("/add", methods=["GET", "POST"], endpoint="create_vehicle")
@vehicles.route("/add", methods=["GET", "POST"])
@login_required
@staff_required
@module_required("vehicle_management")
def add_vehicle():
    """Register a vehicle. Only administrators may create records."""
    if not _is_admin():
        if request.method == "POST":
            flash("Only administrators can register vehicles.", "danger")
            return redirect(url_for("vehicles.list_vehicles"))

        abort(403)

    if request.method == "GET":
        return _render_vehicle_form(mode="add")

    data = {
        "vehicle_number": _get_form_value("vehicle_number"),
        "owner_name": _get_form_value("owner_name"),
        "vehicle_type": _get_form_value("vehicle_type"),
        "status": _get_form_value("status", "active").lower(),
    }

    normalized_number = _normalize_number(data["vehicle_number"])

    errors = _validate_vehicle_form(data)

    if errors:
        for error in errors:
            flash(error, "danger")

        return _render_vehicle_form(
            mode="add",
            errors=errors,
            form_data=data,
        )

    try:
        vehicle = Vehicle(
            vehicle_number=normalized_number,
            owner_name=data["owner_name"],
            vehicle_type=data["vehicle_type"],
            status=data["status"],
        )

        _set_vehicle_status_from_blacklist(vehicle, normalized_number)

        db.session.add(vehicle)
        db.session.commit()

        flash("Vehicle registered successfully.", "success")
        return redirect(url_for("vehicles.list_vehicles"))

    except IntegrityError:
        db.session.rollback()

        logger.exception(
            "Integrity error while registering vehicle %s.",
            normalized_number,
        )

        flash(
            "This vehicle could not be registered. Check whether its "
            "registration number already exists.",
            "danger",
        )

        return _render_vehicle_form(
            mode="add",
            form_data=data,
        )

    except SQLAlchemyError:
        db.session.rollback()

        logger.exception("Database error while registering vehicle.")

        flash(
            "A database error prevented the vehicle from being registered.",
            "danger",
        )

        return _render_vehicle_form(
            mode="add",
            form_data=data,
        )


# ---------------------------------------------------------------------
# Edit vehicle
# ---------------------------------------------------------------------

@vehicles.route("/<int:vehicle_id>/edit", methods=["GET", "POST"])
@login_required
@staff_required
@module_required("vehicle_management")
def edit_vehicle(vehicle_id):
    """Update vehicle details. Only administrators may edit records."""
    vehicle = _find_vehicle(vehicle_id)

    if not _is_admin():
        if request.method == "POST":
            flash("Only administrators can edit vehicles.", "danger")
            return redirect(
                url_for("vehicles.vehicle_details", vehicle_id=vehicle.id)
            )

        abort(403)

    if request.method == "GET":
        return _render_vehicle_form(vehicle=vehicle, mode="edit")

    data = {
        "vehicle_number": _get_form_value("vehicle_number"),
        "owner_name": _get_form_value("owner_name"),
        "vehicle_type": _get_form_value("vehicle_type"),
        "status": _get_form_value(
            "status",
            str(vehicle.status or "active"),
        ).lower(),
    }

    normalized_number = _normalize_number(data["vehicle_number"])

    errors = _validate_vehicle_form(data, vehicle_id=vehicle.id)

    if errors:
        for error in errors:
            flash(error, "danger")

        return _render_vehicle_form(
            vehicle=vehicle,
            mode="edit",
            errors=errors,
            form_data=data,
        )

    try:
        vehicle.vehicle_number = normalized_number
        vehicle.owner_name = data["owner_name"]
        vehicle.vehicle_type = data["vehicle_type"]
        vehicle.status = data["status"]

        _set_vehicle_status_from_blacklist(vehicle, normalized_number)

        db.session.commit()

        flash("Vehicle updated successfully.", "success")

        return redirect(
            url_for("vehicles.vehicle_details", vehicle_id=vehicle.id)
        )

    except IntegrityError:
        db.session.rollback()

        logger.exception(
            "Integrity error while updating vehicle %s.",
            vehicle_id,
        )

        flash(
            "The vehicle could not be updated. Its registration number "
            "may already exist.",
            "danger",
        )

        vehicle = _find_vehicle(vehicle_id)

        return _render_vehicle_form(
            vehicle=vehicle,
            mode="edit",
            form_data=data,
        )

    except SQLAlchemyError:
        db.session.rollback()

        logger.exception(
            "Database error while updating vehicle %s.",
            vehicle_id,
        )

        flash(
            "A database error prevented the vehicle from being updated.",
            "danger",
        )

        vehicle = _find_vehicle(vehicle_id)

        return _render_vehicle_form(
            vehicle=vehicle,
            mode="edit",
            form_data=data,
        )


# ---------------------------------------------------------------------
# Vehicle details
# ---------------------------------------------------------------------

@vehicles.route("/<int:vehicle_id>", methods=["GET"])
@login_required
@staff_required
@module_required("vehicle_management")
def vehicle_details(vehicle_id):
    """Display a vehicle's details and current blacklist information."""
    vehicle = _find_vehicle(vehicle_id)

    normalized_number = _normalize_number(vehicle.vehicle_number)

    matching_blacklist = (
        _find_blacklist_records(normalized_number)
        if normalized_number
        else []
    )

    return render_template(
        "admin/vehicles.html",
        vehicles=[vehicle],
        vehicle=vehicle,
        mode="details",
        is_admin=_is_admin(),
        search_query="",
        status_filter="",
        errors=[],
        form_data=_vehicle_form_data(vehicle),
        blacklist_records=matching_blacklist,
        is_blacklisted=_has_active_blacklist(normalized_number),
    )


# ---------------------------------------------------------------------
# Add or activate blacklist restriction
# ---------------------------------------------------------------------

@vehicles.route("/<int:vehicle_id>/blacklist", methods=["POST"])
@login_required
@staff_required
@admin_required
def blacklist_vehicle(vehicle_id):
    """
    Blacklist a vehicle.

    A new active blacklist record is created if there is no active record.
    An existing inactive record is reactivated instead of creating a
    duplicate active record when possible.
    """
    if not _is_admin():
        flash("Only administrators can blacklist vehicles.", "danger")
        return redirect(url_for("vehicles.list_vehicles"))

    vehicle = _find_vehicle(vehicle_id)
    normalized_number = _normalize_number(vehicle.vehicle_number)

    if not normalized_number:
        flash(
            "The vehicle registration number is invalid and cannot be "
            "blacklisted.",
            "danger",
        )
        return redirect(
            url_for("vehicles.vehicle_details", vehicle_id=vehicle.id)
        )

    person_name = _get_form_value("person_name", vehicle.owner_name or "")
    reason = _get_form_value("reason")

    if not reason:
        flash("A reason is required to blacklist a vehicle.", "danger")
        return redirect(
            url_for("vehicles.vehicle_details", vehicle_id=vehicle.id)
        )

    if len(person_name) > 150:
        flash("Person name must not exceed 150 characters.", "danger")
        return redirect(
            url_for("vehicles.vehicle_details", vehicle_id=vehicle.id)
        )

    if len(reason) > 1000:
        flash("Blacklist reason must not exceed 1000 characters.", "danger")
        return redirect(
            url_for("vehicles.vehicle_details", vehicle_id=vehicle.id)
        )

    try:
        # Keep the stored number normalized in both tables.
        vehicle.vehicle_number = normalized_number

        records = _find_blacklist_records(normalized_number)

        active_record = next(
            (
                record
                for record in records
                if str(record.status or "").strip().lower() == "active"
            ),
            None,
        )

        if active_record:
            active_record.person_name = person_name or vehicle.owner_name
            active_record.reason = reason
            active_record.status = "active"
        else:
            inactive_record = next(
                (
                    record
                    for record in records
                    if str(record.status or "").strip().lower() == "inactive"
                ),
                None,
            )

            if inactive_record:
                inactive_record.person_name = (
                    person_name or vehicle.owner_name
                )
                inactive_record.reason = reason
                inactive_record.status = "active"
            else:
                blacklist_record = Blacklist(
                    vehicle_number=normalized_number,
                    person_name=person_name or vehicle.owner_name,
                    reason=reason,
                    status="active",
                )
                db.session.add(blacklist_record)

        vehicle.status = "blacklisted"

        db.session.commit()

        flash(
            f"Vehicle {normalized_number} has been blacklisted.",
            "success",
        )

        return redirect(
            url_for("vehicles.vehicle_details", vehicle_id=vehicle.id)
        )

    except IntegrityError:
        db.session.rollback()

        logger.exception(
            "Integrity error while blacklisting vehicle %s.",
            vehicle_id,
        )

        flash(
            "The vehicle could not be blacklisted because of a database "
            "constraint.",
            "danger",
        )

        return redirect(
            url_for("vehicles.vehicle_details", vehicle_id=vehicle_id)
        )

    except SQLAlchemyError:
        db.session.rollback()

        logger.exception(
            "Database error while blacklisting vehicle %s.",
            vehicle_id,
        )

        flash("A database error prevented the blacklist update.", "danger")

        return redirect(
            url_for("vehicles.vehicle_details", vehicle_id=vehicle_id)
        )


# ---------------------------------------------------------------------
# Remove blacklist restriction
# ---------------------------------------------------------------------

@vehicles.route("/<int:vehicle_id>/remove-blacklist", methods=["POST"])
@login_required
@staff_required
@admin_required
def remove_blacklist(vehicle_id):
    """
    Deactivate active blacklist records for a vehicle.

    Blacklist records are retained as history. If any inactive blacklist
    record remains, a vehicle previously marked blacklisted stays inactive
    rather than being automatically reactivated.
    """
    if not _is_admin():
        flash("Only administrators can remove blacklist restrictions.", "danger")
        return redirect(url_for("vehicles.list_vehicles"))

    vehicle = _find_vehicle(vehicle_id)
    normalized_number = _normalize_number(vehicle.vehicle_number)

    if not normalized_number:
        flash("The vehicle registration number is invalid.", "danger")
        return redirect(
            url_for("vehicles.vehicle_details", vehicle_id=vehicle.id)
        )

    try:
        records = _find_blacklist_records(normalized_number)

        active_records = [
            record
            for record in records
            if str(record.status or "").strip().lower() == "active"
        ]

        if not active_records:
            flash(
                "This vehicle has no active blacklist restriction.",
                "info",
            )

            return redirect(
                url_for("vehicles.vehicle_details", vehicle_id=vehicle.id)
            )

        for record in active_records:
            record.status = "inactive"

        # Synchronize status while preserving inactive restrictions.
        vehicle.status = "inactive"

        db.session.flush()

        remaining_active = any(
            str(record.status or "").strip().lower() == "active"
            for record in _find_blacklist_records(normalized_number)
        )

        if remaining_active:
            vehicle.status = "blacklisted"
        else:
            # Do not infer that a vehicle is safe or eligible for entry.
            # Reactivation must be an explicit administrative action.
            vehicle.status = "inactive"

        db.session.commit()

        flash(
            f"Blacklist restriction removed for {normalized_number}. "
            "The vehicle remains inactive and must be reviewed before "
            "being marked active.",
            "success",
        )

        return redirect(
            url_for("vehicles.vehicle_details", vehicle_id=vehicle.id)
        )

    except SQLAlchemyError:
        db.session.rollback()

        logger.exception(
            "Database error while removing blacklist for vehicle %s.",
            vehicle_id,
        )

        flash(
            "The blacklist restriction could not be updated because of a "
            "database error.",
            "danger",
        )

        return redirect(
            url_for("vehicles.vehicle_details", vehicle_id=vehicle_id)
        )


# ---------------------------------------------------------------------
# Blacklist listing, search, and status filtering
# ---------------------------------------------------------------------

@vehicles.route("/blacklist", methods=["GET"])
@login_required
@staff_required
@admin_required
def blacklist_list():
    """Display blacklist records with search and status filtering."""
    search_query = (request.args.get("q") or "").strip()
    status_filter = (request.args.get("status") or "").strip().lower()

    query = Blacklist.query

    if search_query:
        normalized_search = _normalize_number(search_query)
        pattern = f"%{search_query}%"

        conditions = [
            Blacklist.vehicle_number.ilike(pattern),
            Blacklist.person_name.ilike(pattern),
            Blacklist.reason.ilike(pattern),
        ]

        if normalized_search:
            conditions.append(
                func.upper(func.trim(Blacklist.vehicle_number))
                == normalized_search
            )

        query = query.filter(or_(*conditions))

    if status_filter:
        if status_filter in {"active", "inactive"}:
            query = query.filter(
                func.lower(Blacklist.status) == status_filter
            )
        else:
            flash("Invalid blacklist status filter.", "warning")

    blacklist_records = query.order_by(Blacklist.id.desc()).all()

    return render_template(
        "admin/blacklist.html",
        blacklist=blacklist_records,
        blacklist_records=blacklist_records,
        vehicles=Vehicle.query.order_by(Vehicle.id.desc()).all(),
        mode="blacklist",
        search_query=search_query,
        status_filter=status_filter,
        is_admin=_is_admin(),
    )