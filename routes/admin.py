# routes/admin.py

import logging
import json
import re
from datetime import date, datetime, time, timedelta, timezone

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import func, or_
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.security import generate_password_hash

from database.database import db
from database.models import (
    User,
    Visitor,
    Vehicle,
    Pass,
    GateLog,
    Blacklist,
    Alert,
)
from utils.decorators import admin_required


admin = Blueprint("admin", __name__, url_prefix="/admin")

logger = logging.getLogger(__name__)

VALID_ROLES = {"admin", "guard"}
GUARD_PERMISSIONS = (
    "dashboard",
    "visitor_management",
    "vehicle_management",
    "qr_scanning",
    "vehicle_verification",
    "entry_recording",
    "exit_recording",
    "alerts",
    "reports",
    "pass_verification",
)

# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------


def _utc_or_local_now():
    """Return the application's current naive datetime."""
    return datetime.now()


def _column_exists(model, column_name):
    """Safely check whether a model exposes a mapped column."""
    return hasattr(model, column_name)


def _count(query):
    """Return a database count without loading all matching records."""
    return query.count()


def _model_status(model, status):
    """Build a case-insensitive status filter for a mapped status field."""
    if not _column_exists(model, "status"):
        return None

    return func.lower(func.trim(model.status)) == status.lower()


def _today_bounds():
    """Return the local calendar day's inclusive start and exclusive end."""
    today = date.today()
    start = datetime.combine(today, time.min)
    end = start + timedelta(days=1)
    return start, end


def _first_available_column(model, names):
    """Return the first mapped column name from a list of candidates."""
    for name in names:
        if _column_exists(model, name):
            return getattr(model, name)

    return None


def _date_filter(query, model, column_names, start, end):
    """Filter a query to today's records using an available datetime column."""
    column = _first_available_column(model, column_names)

    if column is None:
        return query

    return query.filter(column >= start, column < end)


def _active_pass_query():
    """
    Return a query for passes whose status and validity dates permit use.

    Date columns are detected conservatively because Pass schemas may vary
    between project versions. If a validity column exists, it is enforced.
    """
    query = Pass.query

    if _column_exists(Pass, "status"):
        query = query.filter(
            func.lower(func.trim(Pass.status)).in_(
                ("active", "approved", "valid")
            )
        )

    now = _utc_or_local_now()
    today = date.today()

    start_column = _first_available_column(
        Pass,
        (
            "valid_from",
            "valid_from_date",
            "start_date",
            "validity_start",
            "issued_at",
        ),
    )

    end_column = _first_available_column(
        Pass,
        (
            "valid_until",
            "valid_to",
            "valid_until_date",
            "end_date",
            "expiry_date",
            "expires_at",
            "validity_end",
        ),
    )

    if start_column is not None:
        try:
            python_type = start_column.property.columns[0].type.python_type

            if python_type is date:
                query = query.filter(start_column <= today)
            else:
                query = query.filter(start_column <= now)
        except (AttributeError, NotImplementedError, TypeError):
            query = query.filter(start_column <= now)

    if end_column is not None:
        try:
            python_type = end_column.property.columns[0].type.python_type

            if python_type is date:
                query = query.filter(end_column >= today)
            else:
                query = query.filter(end_column >= now)
        except (AttributeError, NotImplementedError, TypeError):
            query = query.filter(end_column >= now)

    return query


def _today_log_query(action_names):
    """Build a query for today's gate logs matching the given actions."""
    query = GateLog.query

    action_column = _first_available_column(
        GateLog,
        ("action", "event_type", "log_type"),
    )

    if action_column is not None:
        query = query.filter(
            func.lower(func.trim(action_column)).in_(
                [name.lower() for name in action_names]
            )
        )

    start, end = _today_bounds()

    query = _date_filter(
        query,
        GateLog,
        (
            "entry_time",
            "created",
            "created_at",
            "timestamp",
            "event_time",
        ),
        start,
        end,
    )

    return query


def _active_alert_query():
    """Return alerts that have not been resolved or dismissed."""
    query = Alert.query

    if _column_exists(Alert, "status"):
        query = query.filter(
            func.lower(func.trim(Alert.status)).in_(
                ("active", "open", "unresolved", "pending", "new")
            )
        )

    return query


def _recent_logs(limit=10):
    """Fetch recent logs using the newest available timestamp column."""
    query = GateLog.query

    timestamp_column = _first_available_column(
        GateLog,
        (
            "created",
            "created_at",
            "entry_time",
            "timestamp",
            "event_time",
        ),
    )

    if timestamp_column is not None:
        query = query.order_by(timestamp_column.desc())

    if _column_exists(GateLog, "id"):
        query = query.order_by(GateLog.id.desc())

    return query.limit(limit).all()


def _recent_alerts(limit=10):
    """Fetch recent alert records without inventing missing fields."""
    query = Alert.query

    timestamp_column = _first_available_column(
        Alert,
        ("created_at", "created", "timestamp", "alert_time"),
    )

    if timestamp_column is not None:
        query = query.order_by(timestamp_column.desc())

    if _column_exists(Alert, "id"):
        query = query.order_by(Alert.id.desc())

    return query.limit(limit).all()


def _email_is_valid(email):
    """Perform basic server-side email format validation."""
    if not email or len(email) > 254:
        return False

    if any(character.isspace() for character in email):
        return False

    return bool(
        re.fullmatch(
            r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@"
            r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
            r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+",
            email,
        )
    )


def _get_user_or_404(user_id):
    """Fetch a user by primary key or raise HTTP 404."""
    user = db.session.get(User, user_id)

    if user is None:
        abort(404, description="User not found.")

    return user


def _active_admin_query():
    """Query active administrator accounts."""
    return User.query.filter(
        func.lower(func.trim(User.role)) == "admin",
        User.is_active.is_(True),
    )


def _user_form_values():
    """Read and normalize user creation fields."""
    return {
        "name": (request.form.get("name") or "").strip(),
        "email": (request.form.get("email") or "").strip().lower(),
        "role": (request.form.get("role") or "").strip().lower(),
        "password": request.form.get("password") or "",
        "assigned_gate": (request.form.get("assigned_gate") or "").strip(),
        "permissions": request.form.getlist("permissions"),
        "valid_from": (request.form.get("valid_from") or "").strip(),
        "valid_until": (request.form.get("valid_until") or "").strip(),
        "max_scans": (request.form.get("max_scans") or "").strip(),
        "is_active": request.form.get("is_active") == "1",
    }


def _parse_user_datetime(value):
    """Parse an optional ISO datetime; naive form values are stored as UTC."""
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is not None:
        return parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _validated_user_access(data):
    """Convert validated access settings into model-compatible values."""
    max_scans = int(data["max_scans"]) if data["max_scans"] else None
    return {
        "assigned_gate": data["assigned_gate"] or None,
        "permissions": json.dumps(data["permissions"]),
        "valid_from": _parse_user_datetime(data["valid_from"]),
        "valid_until": _parse_user_datetime(data["valid_until"]),
        "max_scans": max_scans,
        "is_active": data["is_active"],
    }


def _validate_user_fields(data, user_id=None, require_password=True):
    """Validate user fields and enforce email uniqueness."""
    errors = []

    if not data["name"]:
        errors.append("Name is required.")
    elif len(data["name"]) > 150:
        errors.append("Name must not exceed 150 characters.")

    if not _email_is_valid(data["email"]):
        errors.append("Enter a valid email address.")

    if data["role"] not in VALID_ROLES:
        errors.append("Role must be admin or guard.")

    if require_password and not data["password"]:
        errors.append("Password is required.")

    if data["password"]:
        if len(data["password"]) < 8:
            errors.append("Password must contain at least 8 characters.")
        elif len(data["password"]) > 1024:
            errors.append("Password is too long.")

    if data["role"] == "guard" and not data["assigned_gate"]:
        errors.append("A gate must be assigned to guard accounts.")
    if data["assigned_gate"] and len(data["assigned_gate"]) > 100:
        errors.append("Assigned gate must not exceed 100 characters.")
    if any(permission not in GUARD_PERMISSIONS for permission in data["permissions"]):
        errors.append("One or more selected permissions are not supported.")
    if data["max_scans"]:
        try:
            if int(data["max_scans"]) < 1:
                raise ValueError
        except ValueError:
            errors.append("Maximum scans must be a positive number or unlimited.")

    parsed_datetimes = {}
    for field in ("valid_from", "valid_until"):
        try:
            parsed_datetimes[field] = _parse_user_datetime(data[field])
        except ValueError:
            errors.append(f"{field.replace('_', ' ').title()} must be a valid date and time.")
    start = parsed_datetimes.get("valid_from")
    end = parsed_datetimes.get("valid_until")
    if start and end and end <= start:
        errors.append("Account end date must be later than its start date.")

    duplicate_query = User.query.filter(
        func.lower(func.trim(User.email)) == data["email"]
    )

    if user_id is not None:
        duplicate_query = duplicate_query.filter(User.id != user_id)

    if data["email"] and duplicate_query.first() is not None:
        errors.append("A user with this email address already exists.")

    return errors


def _safe_settings_context():
    """
    Expose only non-secret, existing application configuration.

    Passwords, secret keys, tokens, database credentials, and environment
    variables are deliberately excluded. This page does not persist changes.
    """
    allowed_keys = (
        "DEBUG",
        "TESTING",
        "ENV",
        "APPLICATION_NAME",
        "APP_NAME",
        "UPLOAD_FOLDER",
        "VISITOR_UPLOAD_FOLDER",
        "MAX_CONTENT_LENGTH",
        "SESSION_COOKIE_SECURE",
        "SESSION_COOKIE_HTTPONLY",
        "SESSION_COOKIE_SAMESITE",
        "REMEMBER_COOKIE_SECURE",
    )

    settings = {}

    for key in allowed_keys:
        if key not in current_app.config:
            continue

        value = current_app.config.get(key)

        if isinstance(value, (str, int, float, bool, type(None))):
            settings[key] = value
        else:
            settings[key] = str(value)

    return settings


# ---------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------


@admin.route("/dashboard", methods=["GET"])
@login_required
@admin_required
def dashboard():
    """Display real-time dashboard statistics and recent security activity."""
    try:
        total_visitors = _count(Visitor.query)
        total_vehicles = _count(Vehicle.query)
        active_passes = _count(_active_pass_query())

        today_entries = _count(
            _today_log_query(
                ("entry", "enter", "check_in", "check-in", "in")
            )
        )

        today_exits = _count(
            _today_log_query(
                ("exit", "leave", "check_out", "check-out", "out")
            )
        )

        active_alerts = _count(_active_alert_query())

        recent_logs = _recent_logs(limit=10)
        alerts = _recent_alerts(limit=10)

        return render_template(
            "admin/dashboard.html",
            total_visitors=total_visitors,
            total_vehicles=total_vehicles,
            active_passes=active_passes,
            today_entries=today_entries,
            today_exits=today_exits,
            active_alerts=active_alerts,
            recent_logs=recent_logs,
            alerts=alerts,
        )

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Failed to load the admin dashboard.")

        flash(
            "Dashboard statistics could not be loaded due to a database error.",
            "danger",
        )

        return render_template(
            "admin/dashboard.html",
            total_visitors=0,
            total_vehicles=0,
            active_passes=0,
            today_entries=0,
            today_exits=0,
            active_alerts=0,
            recent_logs=[],
            alerts=[],
        ), 500


# ---------------------------------------------------------------------
# User management
# ---------------------------------------------------------------------


@admin.route("/users", methods=["GET"])
@login_required
@admin_required
def users():
    """Display users with optional search and role/status filtering."""
    search_query = (request.args.get("q") or "").strip()
    role_filter = (request.args.get("role") or "").strip().lower()
    status_filter = (request.args.get("status") or "").strip().lower()

    query = User.query

    if search_query:
        pattern = f"%{search_query}%"

        query = query.filter(
            or_(
                User.name.ilike(pattern),
                User.email.ilike(pattern),
                User.role.ilike(pattern),
            )
        )

    if role_filter:
        if role_filter in VALID_ROLES:
            query = query.filter(
                func.lower(func.trim(User.role)) == role_filter
            )
        else:
            flash("Invalid role filter.", "warning")

    if status_filter:
        if status_filter in {"active", "inactive"}:
            expected_active = status_filter == "active"
            query = query.filter(User.is_active.is_(expected_active))
        else:
            flash("Invalid user status filter.", "warning")

    user_records = query.order_by(User.id.desc()).all()

    return render_template(
        "admin/users.html",
        users=user_records,
        search_query=search_query,
        role_filter=role_filter,
        status_filter=status_filter,
        valid_roles=sorted(VALID_ROLES),
        guard_permissions=GUARD_PERMISSIONS,
    )


@admin.route("/users/add", methods=["POST"])
@login_required
@admin_required
def add_user():
    """Create an administrator or guard account."""
    data = _user_form_values()
    errors = _validate_user_fields(data, require_password=True)

    if errors:
        for error in errors:
            flash(error, "danger")

        return redirect(url_for("admin.users"))

    try:
        user = User(
            name=data["name"],
            email=data["email"],
            password_hash=generate_password_hash(data["password"]),
            role=data["role"],
            **_validated_user_access(data),
        )

        db.session.add(user)
        db.session.commit()

        flash("User account created successfully.", "success")
        return redirect(url_for("admin.users"))

    except IntegrityError:
        db.session.rollback()
        logger.exception("User creation failed due to an integrity error.")

        flash(
            "The account could not be created. The email may already be in use.",
            "danger",
        )

        return redirect(url_for("admin.users"))

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while creating a user.")

        flash("A database error prevented account creation.", "danger")
        return redirect(url_for("admin.users"))


@admin.route("/users/<int:user_id>/edit", methods=["POST"])
@login_required
@admin_required
def edit_user(user_id):
    """Update a user's name, email, role, and optionally password."""
    user = _get_user_or_404(user_id)

    data = _user_form_values()
    errors = _validate_user_fields(
        data,
        user_id=user.id,
        require_password=False,
    )

    if errors:
        for error in errors:
            flash(error, "danger")

        return redirect(url_for("admin.users"))

    # Avoid accidentally removing the last active administrator role.
    current_role = str(user.role or "").strip().lower()

    if (
        user.is_active
        and current_role == "admin"
        and (data["role"] != "admin" or not data["is_active"])
        and _active_admin_query().count() <= 1
    ):
        flash(
            "The last active administrator cannot be demoted.",
            "danger",
        )
        return redirect(url_for("admin.users"))

    if user.id == current_user.id and user.is_active and not data["is_active"]:
        flash("You cannot deactivate your own account while logged in.", "danger")
        return redirect(url_for("admin.users"))

    try:
        user.name = data["name"]
        user.email = data["email"]
        user.role = data["role"]
        access_settings = _validated_user_access(data)
        user.assigned_gate = access_settings["assigned_gate"]
        user.permissions = access_settings["permissions"]
        user.valid_from = access_settings["valid_from"]
        user.valid_until = access_settings["valid_until"]
        user.max_scans = access_settings["max_scans"]
        user.is_active = access_settings["is_active"]

        if data["password"]:
            user.password_hash = generate_password_hash(data["password"])

        db.session.commit()

        flash("User account updated successfully.", "success")
        return redirect(url_for("admin.users"))

    except IntegrityError:
        db.session.rollback()
        logger.exception("User edit failed due to an integrity error.")

        flash(
            "The user could not be updated. The email may already be in use.",
            "danger",
        )

        return redirect(url_for("admin.users"))

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while updating user %s.", user_id)

        flash("A database error prevented the user from being updated.", "danger")
        return redirect(url_for("admin.users"))


@admin.route("/users/<int:user_id>/toggle-status", methods=["POST"])
@login_required
@admin_required
def toggle_user_status(user_id):
    """Activate or deactivate a user without disabling the last active admin."""
    user = _get_user_or_404(user_id)

    if user.id == current_user.id and user.is_active:
        flash(
            "You cannot deactivate your own account while logged in.",
            "danger",
        )
        return redirect(url_for("admin.users"))

    role = str(user.role or "").strip().lower()

    if user.is_active and role == "admin":
        if _active_admin_query().count() <= 1:
            flash(
                "The last active administrator cannot be deactivated.",
                "danger",
            )
            return redirect(url_for("admin.users"))

    try:
        user.is_active = not bool(user.is_active)
        db.session.commit()

        state = "activated" if user.is_active else "deactivated"
        flash(f"User account {state} successfully.", "success")

        return redirect(url_for("admin.users"))

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception(
            "Database error while toggling user status for %s.",
            user_id,
        )

        flash("The user status could not be changed.", "danger")
        return redirect(url_for("admin.users"))


# ---------------------------------------------------------------------
# Blacklist
# ---------------------------------------------------------------------


@admin.route("/blacklist", methods=["GET"])
@login_required
@admin_required
def blacklist():
    """Display actual blacklist records with search and status filters."""
    search_query = (request.args.get("q") or "").strip()
    status_filter = (request.args.get("status") or "").strip().lower()

    query = Blacklist.query

    if search_query:
        pattern = f"%{search_query}%"

        conditions = []

        for column_name in ("vehicle_number", "person_name", "reason"):
            if _column_exists(Blacklist, column_name):
                conditions.append(
                    getattr(Blacklist, column_name).ilike(pattern)
                )

        if conditions:
            query = query.filter(or_(*conditions))

    if status_filter:
        if status_filter in {"active", "inactive"}:
            if _column_exists(Blacklist, "status"):
                query = query.filter(
                    func.lower(func.trim(Blacklist.status)) == status_filter
                )
        else:
            flash("Invalid blacklist status filter.", "warning")

    if _column_exists(Blacklist, "created_at"):
        query = query.order_by(Blacklist.created_at.desc())

    if _column_exists(Blacklist, "id"):
        query = query.order_by(Blacklist.id.desc())

    try:
        records = query.all()

        return render_template(
            "admin/blacklist.html",
            blacklist=records,
            blacklist_records=records,
            search_query=search_query,
            status_filter=status_filter,
        )

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Failed to load blacklist records.")

        flash("Blacklist records could not be loaded.", "danger")

        return render_template(
            "admin/blacklist.html",
            blacklist=[],
            blacklist_records=[],
            search_query=search_query,
            status_filter=status_filter,
        ), 500


# ---------------------------------------------------------------------
# Gate logs
# ---------------------------------------------------------------------


@admin.route("/logs", methods=["GET"])
@login_required
@admin_required
def logs():
    """Display actual gate logs with optional search and action filtering."""
    search_query = (request.args.get("q") or "").strip()
    action_filter = (request.args.get("action") or "").strip().lower()

    query = GateLog.query

    if search_query:
        pattern = f"%{search_query}%"
        conditions = []

        for column_name in (
            "vehicle_number",
            "gate",
            "action",
            "status",
            "verification_method",
        ):
            if _column_exists(GateLog, column_name):
                conditions.append(
                    getattr(GateLog, column_name).ilike(pattern)
                )

        for column_name in ("visitor_id", "vehicle_id", "id"):
            if _column_exists(GateLog, column_name):
                if search_query.isdigit():
                    conditions.append(
                        getattr(GateLog, column_name) == int(search_query)
                    )

        if conditions:
            query = query.filter(or_(*conditions))

    if action_filter:
        if _column_exists(GateLog, "action"):
            query = query.filter(
                func.lower(func.trim(GateLog.action)) == action_filter
            )
        else:
            flash(
                "Action filtering is unavailable for the current log schema.",
                "warning",
            )

    timestamp_column = _first_available_column(
        GateLog,
        ("created", "created_at", "entry_time", "timestamp", "event_time"),
    )

    if timestamp_column is not None:
        query = query.order_by(timestamp_column.desc())

    if _column_exists(GateLog, "id"):
        query = query.order_by(GateLog.id.desc())

    try:
        log_records = query.limit(500).all()

        return render_template(
            "admin/logs.html",
            logs=log_records,
            gate_logs=log_records,
            search_query=search_query,
            action_filter=action_filter,
        )

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Failed to load gate logs.")

        flash("Gate logs could not be loaded.", "danger")

        return render_template(
            "admin/logs.html",
            logs=[],
            gate_logs=[],
            search_query=search_query,
            action_filter=action_filter,
        ), 500


# ---------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------


@admin.route("/settings", methods=["GET"])
@login_required
@admin_required
def settings():
    """
    Display non-secret Flask configuration.

    This route is intentionally read-only. It does not pretend to save
    settings that the application has not implemented.
    """
    try:
        return render_template(
            "admin/settings.html",
            settings=_safe_settings_context(),
            app_name=current_app.name,
            config_read_only=True,
        )

    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database session error while loading settings.")

        flash("Settings could not be loaded.", "danger")

        return render_template(
            "admin/settings.html",
            settings=_safe_settings_context(),
            app_name=current_app.name,
            config_read_only=True,
        ), 500


# ---------------------------------------------------------------------
# Passes & Alerts Admin Views
# ---------------------------------------------------------------------

@admin.route("/passes", methods=["GET", "POST"])
@login_required
@admin_required
def passes():
    """Manage and issue digital passes."""
    from routes.passes import handle_passes_request
    return handle_passes_request()


@admin.route("/alerts", methods=["GET"])
@login_required
@admin_required
def alerts():
    """Display security alerts for administrators."""
    alert_records = _recent_alerts(limit=100)
    return render_template(
        "guard/alerts.html",
        alerts=alert_records,
    )
