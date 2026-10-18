# routes/reports.py
"""
GateKeeper AI reporting routes.

Reports:
    GET /reports/              Render the admin reports page.
    GET /reports/export        Export visitors, vehicles, gate logs, or alerts.
    GET /reports/chart-data    Return chart data calculated from real database rows.

Exports support CSV and XLSX. Sensitive fields such as password hashes and QR
tokens are deliberately excluded. User-entered strings are escaped against
spreadsheet formula injection before export.
"""

import io
import logging
import re
from datetime import date, datetime, time, timedelta

import pandas as pd
from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    render_template,
    request,
    send_file,
)
from flask_login import current_user, login_required
from sqlalchemy import func, inspect, or_
from sqlalchemy.exc import SQLAlchemyError
from werkzeug.exceptions import HTTPException

from database.database import db
from database.models import Visitor, Vehicle, Pass, GateLog, Alert


reports = Blueprint("reports", __name__, url_prefix="/reports")

logger = logging.getLogger(__name__)

SUPPORTED_REPORTS = {"visitors", "vehicles", "gate_logs", "alerts"}
SUPPORTED_FORMATS = {"csv", "xlsx"}

MAX_DATE_RANGE_DAYS = 3660
MAX_EXPORT_ROWS = 100_000

# Fields which must never appear in reports, even if a model contains them.
SENSITIVE_FIELD_NAMES = {
    "password",
    "password_hash",
    "password_digest",
    "hashed_password",
    "secret",
    "secret_key",
    "token",
    "qr_token",
    "qr_secret",
    "access_token",
    "refresh_token",
    "api_key",
    "private_key",
    "reset_token",
    "session_token",
}


# ---------------------------------------------------------------------------
# Authentication and response helpers
# ---------------------------------------------------------------------------

def _is_admin():
    """Return True only for an authenticated administrator."""
    if not getattr(current_user, "is_authenticated", False):
        return False

    role = getattr(current_user, "role", "")
    return isinstance(role, str) and role.strip().lower() == "admin"


def _admin_required(view):
    """Require an authenticated admin and reject other roles."""
    from functools import wraps

    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not _is_admin():
            abort(403)
        return view(*args, **kwargs)

    return wrapped


def _json_error(message, status):
    return jsonify({
        "success": False,
        "message": message,
        "data": {},
    }), status


def _json_success(message, data=None, status=200):
    return jsonify({
        "success": True,
        "message": message,
        "data": data if isinstance(data, dict) else {},
    }), status


# ---------------------------------------------------------------------------
# Request validation
# ---------------------------------------------------------------------------

def _parse_report_type(value):
    if not isinstance(value, str):
        return None

    value = value.strip().lower()
    return value if value in SUPPORTED_REPORTS else None


def _parse_export_format(value):
    if not isinstance(value, str):
        return None

    value = value.strip().lower()
    return value if value in SUPPORTED_FORMATS else None


def _parse_date(value, field_name):
    """
    Parse an optional ISO date.

    Returns (date_value, error_message). Empty or omitted values are optional.
    """
    if value is None or value == "":
        return None, None

    if not isinstance(value, str):
        return None, f"{field_name} must use YYYY-MM-DD format."

    value = value.strip()

    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None, f"{field_name} must use YYYY-MM-DD format."

    # Reject non-canonical or unexpected ISO representations.
    if parsed.isoformat() != value:
        return None, f"{field_name} must use YYYY-MM-DD format."

    return parsed, None


def _get_date_filters(args):
    start_date, error = _parse_date(args.get("start_date"), "start_date")
    if error:
        return None, error

    end_date, error = _parse_date(args.get("end_date"), "end_date")
    if error:
        return None, error

    if start_date and end_date and start_date > end_date:
        return None, "start_date cannot be after end_date."

    if start_date and end_date:
        if (end_date - start_date).days > MAX_DATE_RANGE_DAYS:
            return None, (
                f"Date range cannot exceed {MAX_DATE_RANGE_DAYS} days."
            )

    return {
        "start_date": start_date,
        "end_date": end_date,
    }, None


def _date_range_bounds(filters):
    """Convert inclusive date filters to a half-open datetime range."""
    start_date = filters.get("start_date")
    end_date = filters.get("end_date")

    start_dt = (
        datetime.combine(start_date, time.min)
        if start_date is not None
        else None
    )

    end_dt = (
        datetime.combine(end_date + timedelta(days=1), time.min)
        if end_date is not None
        else None
    )

    return start_dt, end_dt


# ---------------------------------------------------------------------------
# Model and field helpers
# ---------------------------------------------------------------------------

def _column_names(model):
    """Return mapped SQLAlchemy column keys for a model."""
    try:
        return {column.key for column in inspect(model).columns}
    except Exception:
        return set()


def _get_column(model, candidates):
    """Return the first mapped column among candidate names."""
    names = _column_names(model)
    for name in candidates:
        if name in names:
            return getattr(model, name)
    return None


def _model_records(model, filters=None, date_columns=()):
    """
    Query actual model records with optional date filtering.

    No model columns are assumed to exist: fields and date columns are checked
    against SQLAlchemy's mapped schema before use.
    """
    query = db.session.query(model)

    if filters:
        start_dt, end_dt = _date_range_bounds(filters)

        date_column = _get_column(model, date_columns)
        if date_column is not None:
            if start_dt is not None:
                query = query.filter(date_column >= start_dt)
            if end_dt is not None:
                query = query.filter(date_column < end_dt)

        # If a requested date filter cannot be applied to this model, fail
        # rather than silently exporting data outside the selected period.
        if (start_dt is not None or end_dt is not None) and date_column is None:
            raise ValueError(
                "Date filtering is not supported for this report's schema."
            )

    return query.order_by(_primary_sort_column(model)).limit(
        MAX_EXPORT_ROWS + 1
    ).all()


def _primary_sort_column(model):
    """Use the model primary key when available, otherwise its first column."""
    try:
        mapper = inspect(model)
        if mapper.primary_key:
            return mapper.primary_key[0]
        columns = list(mapper.columns)
        if columns:
            return columns[0]
    except Exception:
        pass

    raise ValueError("Unable to determine a sortable column for this report.")


def _is_sensitive_field(name):
    normalized = re.sub(r"[^a-z0-9]", "", str(name).lower())

    if normalized in {
        re.sub(r"[^a-z0-9]", "", field)
        for field in SENSITIVE_FIELD_NAMES
    }:
        return True

    # Exclude common variants without hiding harmless fields such as
    # visitor_id or vehicle_number.
    if "password" in normalized:
        return True
    if normalized in {"qrtoken", "qrpayload", "qrsecret", "secretkey"}:
        return True
    if normalized.endswith("_token") or normalized.endswith("token"):
        return True

    return False


def _public_columns(model):
    """Return mapped columns suitable for an admin report."""
    try:
        mapper = inspect(model)
        columns = []

        for column in mapper.columns:
            name = column.key
            if _is_sensitive_field(name):
                continue
            columns.append(name)

        return columns
    except Exception:
        return []


def _value_for_export(value):
    """Convert database values into stable, tabular representations."""
    if value is None:
        return None

    if isinstance(value, (datetime, date)):
        return value.isoformat()

    if isinstance(value, time):
        return value.isoformat()

    if isinstance(value, (str, int, float, bool)):
        return value

    if isinstance(value, bytes):
        return "[binary data omitted]"

    # Do not serialize arbitrary ORM objects or custom objects into reports.
    return str(value)[:500]


def _record_to_dict(record, model):
    """Extract only public mapped columns from an ORM record."""
    result = {}

    for column_name in _public_columns(model):
        try:
            value = getattr(record, column_name)
        except Exception:
            continue

        result[column_name] = _value_for_export(value)

    return result


def _records_to_dataframe(records, model):
    """Build a pandas DataFrame from actual database records."""
    columns = _public_columns(model)
    rows = [_record_to_dict(record, model) for record in records]

    # Explicit columns ensure that an empty result still has a valid schema.
    return pd.DataFrame(rows, columns=columns)


def _escape_spreadsheet_formula(value):
    """
    Protect string cells from CSV/Excel formula injection.

    Formula-like prefixes are checked after leading whitespace and control
    characters. Numeric database values remain numeric.
    """
    if not isinstance(value, str):
        return value

    probe = value.lstrip(" \t\r\n\x00")
    if probe.startswith(("=", "+", "-", "@")):
        return "'" + value

    return value


def _sanitize_dataframe(dataframe):
    """Escape user-entered strings before writing CSV or XLSX."""
    safe = dataframe.copy()

    for column in safe.columns:
        safe[column] = safe[column].map(_escape_spreadsheet_formula)

    return safe


# ---------------------------------------------------------------------------
# Report definitions and queries
# ---------------------------------------------------------------------------

def _report_definition(report_type):
    """
    Return the model and date-column candidates for a supported report.

    The function uses only existing models imported from database.models.
    """
    definitions = {
        "visitors": {
            "model": Visitor,
            "date_columns": (
                "created_at", "created", "registered_at", "visit_date",
                "date_created",
            ),
        },
        "vehicles": {
            "model": Vehicle,
            "date_columns": (
                "created_at", "created", "registered_at", "date_created",
            ),
        },
        "gate_logs": {
            "model": GateLog,
            "date_columns": (
                "entry_time", "created", "created_at", "timestamp",
            ),
        },
        "alerts": {
            "model": Alert,
            "date_columns": (
                "created_at", "created", "timestamp", "alert_time",
            ),
        },
    }

    return definitions.get(report_type)


def _fetch_report(report_type, filters):
    definition = _report_definition(report_type)
    if definition is None:
        raise ValueError("Unsupported report type.")

    model = definition["model"]
    records = _model_records(
        model,
        filters=filters,
        date_columns=definition["date_columns"],
    )

    if len(records) > MAX_EXPORT_ROWS:
        raise OverflowError(
            f"Report exceeds the maximum of {MAX_EXPORT_ROWS} rows. "
            "Narrow the date range and try again."
        )

    return _records_to_dataframe(records, model)


# ---------------------------------------------------------------------------
# Gate-log semantics for charts
# ---------------------------------------------------------------------------

def _log_timestamp_column():
    return _get_column(
        GateLog,
        ("entry_time", "created", "created_at", "timestamp"),
    )


def _log_action_column():
    return _get_column(GateLog, ("action", "event", "event_type"))


def _log_exit_timestamp_column():
    return _get_column(GateLog, ("exit_time",))


def _log_verification_column():
    return _get_column(
        GateLog,
        ("verification_method", "method", "verification_type"),
    )


def _alert_severity_column():
    return _get_column(Alert, ("severity", "level", "priority"))


def _apply_datetime_filters(query, column, filters):
    """Apply selected date bounds to a real timestamp column."""
    start_dt, end_dt = _date_range_bounds(filters)

    if column is None:
        if start_dt is not None or end_dt is not None:
            raise ValueError(
                "Date filtering is not supported for this chart's schema."
            )
        return query

    if start_dt is not None:
        query = query.filter(column >= start_dt)
    if end_dt is not None:
        query = query.filter(column < end_dt)

    return query


def _normalized_action_expression(action_column):
    return func.lower(func.coalesce(action_column, ""))


def _daily_entry_exit_counts(filters):
    """
    Return daily entry and exit counts.

    If entry and exit timestamps are stored in the same GateLog row, the exit
    is counted from exit_time and the entry is counted from entry_time.
    Exit events are not double-counted from action and exit_time together.
    """
    entry_column = _get_column(GateLog, ("entry_time",))
    exit_column = _log_exit_timestamp_column()
    action_column = _log_action_column()

    entries = {}
    exits = {}

    # Preferred semantics: one row may contain both entry_time and exit_time.
    # Count each non-null timestamp once, independent of the action label.
    if entry_column is not None:
        query = db.session.query(
            func.date(entry_column),
            func.count(),
        ).filter(entry_column.isnot(None))
        query = _apply_datetime_filters(query, entry_column, filters)
        rows = query.group_by(func.date(entry_column)).all()
        entries = {
            str(day): int(count)
            for day, count in rows
            if day is not None
        }

    if exit_column is not None:
        query = db.session.query(
            func.date(exit_column),
            func.count(),
        ).filter(exit_column.isnot(None))
        query = _apply_datetime_filters(query, exit_column, filters)
        rows = query.group_by(func.date(exit_column)).all()
        exits = {
            str(day): int(count)
            for day, count in rows
            if day is not None
        }

    # If the schema has no explicit entry_time column, use the timestamp and
    # action fields when they are available. Do not count a shared-row exit
    # twice by also grouping its exit action.
    elif action_column is not None:
        timestamp_column = _log_timestamp_column()
        if timestamp_column is not None:
            query = db.session.query(
                func.date(timestamp_column),
                func.count(),
            ).filter(
                _normalized_action_expression(action_column).in_(
                    ("entry", "enter", "check_in", "check-in")
                )
            )
            query = _apply_datetime_filters(query, timestamp_column, filters)
            rows = query.group_by(func.date(timestamp_column)).all()
            entries = {
                str(day): int(count)
                for day, count in rows
                if day is not None
            }

    # Only use action-based exit counting when there is no explicit exit_time
    # column. This avoids double counting when entry and exit share one row.
    if exit_column is None and action_column is not None:
        timestamp_column = _log_timestamp_column()
        if timestamp_column is not None:
            query = db.session.query(
                func.date(timestamp_column),
                func.count(),
            ).filter(
                _normalized_action_expression(action_column).in_(
                    ("exit", "leave", "check_out", "check-out")
                )
            )
            query = _apply_datetime_filters(query, timestamp_column, filters)
            rows = query.group_by(func.date(timestamp_column)).all()
            exits = {
                str(day): int(count)
                for day, count in rows
                if day is not None
            }

    all_days = sorted(set(entries) | set(exits))
    return [
        {
            "date": day,
            "entries": entries.get(day, 0),
            "exits": exits.get(day, 0),
        }
        for day in all_days
    ]


def _verification_method_counts(filters):
    """Count actual GateLog rows grouped by verification method."""
    method_column = _log_verification_column()
    timestamp_column = _log_timestamp_column()

    if method_column is None:
        return []

    query = db.session.query(
        method_column,
        func.count(),
    ).filter(method_column.isnot(None))

    if filters.get("start_date") or filters.get("end_date"):
        if timestamp_column is None:
            raise ValueError(
                "Date filtering is not supported for verification methods."
            )
        query = _apply_datetime_filters(query, timestamp_column, filters)

    rows = query.group_by(method_column).order_by(method_column).all()

    return [
        {
            "method": str(method)[:100],
            "count": int(count),
        }
        for method, count in rows
        if method is not None
    ]


def _alert_severity_counts(filters):
    """Count real alerts grouped by severity where the model supports it."""
    severity_column = _alert_severity_column()
    timestamp_column = _get_column(
        Alert,
        ("created_at", "created", "timestamp", "alert_time"),
    )

    if severity_column is None:
        return []

    query = db.session.query(
        severity_column,
        func.count(),
    ).filter(severity_column.isnot(None))

    if filters.get("start_date") or filters.get("end_date"):
        if timestamp_column is None:
            raise ValueError(
                "Date filtering is not supported for alert severity."
            )
        query = _apply_datetime_filters(query, timestamp_column, filters)

    rows = query.group_by(severity_column).order_by(severity_column).all()

    return [
        {
            "severity": str(severity)[:100],
            "count": int(count),
        }
        for severity, count in rows
        if severity is not None
    ]


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@reports.route("/", methods=["GET"])
@_admin_required
def index():
    """Render the existing admin reports template."""
    return render_template(
        "admin/reports.html",
        report_types=sorted(SUPPORTED_REPORTS),
        export_formats=sorted(SUPPORTED_FORMATS),
    )


@reports.route("/export", methods=["GET"])
@_admin_required
def export_report():
    """Export a filtered report as CSV or XLSX."""
    report_type = _parse_report_type(request.args.get("type"))
    if report_type is None:
        return _json_error(
            "Invalid report type. Supported types: visitors, vehicles, gate_logs, alerts.",
            400,
        )

    export_format = _parse_export_format(request.args.get("format", "csv"))
    if export_format is None:
        return _json_error(
            "Invalid export format. Supported formats: csv and xlsx.",
            400,
        )

    filters, error = _get_date_filters(request.args)
    if error:
        return _json_error(error, 400)

    try:
        dataframe = _fetch_report(report_type, filters)
        dataframe = _sanitize_dataframe(dataframe)

        date_suffix = date.today().isoformat()
        filename = f"gatekeeper_{report_type}_{date_suffix}.{export_format}"

        if export_format == "csv":
            buffer = io.BytesIO()
            csv_bytes = dataframe.to_csv(
                index=False,
                encoding=None,
                lineterminator="\n",
            ).encode("utf-8-sig")
            buffer.write(csv_bytes)
            buffer.seek(0)

            return send_file(
                buffer,
                mimetype="text/csv; charset=utf-8",
                as_attachment=True,
                download_name=filename,
                max_age=0,
            )

        buffer = io.BytesIO()
        with pd.ExcelWriter(buffer, engine="openpyxl") as writer:
            dataframe.to_excel(
                writer,
                index=False,
                sheet_name=report_type[:31],
            )

            worksheet = writer.sheets[report_type[:31]]
            worksheet.freeze_panes = "A2"
            worksheet.auto_filter.ref = worksheet.dimensions

            # Avoid unbounded column widths while keeping exports readable.
            for cells in worksheet.columns:
                column_letter = cells[0].column_letter
                max_width = 0
                for cell in cells[:500]:
                    value = "" if cell.value is None else str(cell.value)
                    max_width = max(max_width, len(value))
                worksheet.column_dimensions[column_letter].width = min(
                    max(max_width + 2, 10),
                    48,
                )

        buffer.seek(0)

        return send_file(
            buffer,
            mimetype=(
                "application/vnd.openxmlformats-officedocument."
                "spreadsheetml.sheet"
            ),
            as_attachment=True,
            download_name=filename,
            max_age=0,
        )

    except ValueError as exc:
        return _json_error(str(exc), 400)
    except OverflowError as exc:
        return _json_error(str(exc), 400)
    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while generating report export.")
        return _json_error("Unable to generate the requested report.", 500)
    except Exception:
        db.session.rollback()
        logger.exception("Unexpected error while generating report export.")
        return _json_error("Unable to generate the requested report.", 500)


@reports.route("/chart-data", methods=["GET"])
@_admin_required
def chart_data():
    """Return real daily entry/exit, verification-method, and alert counts."""
    filters, error = _get_date_filters(request.args)
    if error:
        return _json_error(error, 400)

    try:
        data = {
            "daily_entries_exits": _daily_entry_exit_counts(filters),
            "verification_methods": _verification_method_counts(filters),
            "alert_severity": _alert_severity_counts(filters),
        }

        return _json_success(
            "Chart data retrieved from database records.",
            data=data,
        )

    except ValueError as exc:
        return _json_error(str(exc), 400)
    except SQLAlchemyError:
        db.session.rollback()
        logger.exception("Database error while generating chart data.")
        return _json_error("Unable to retrieve chart data.", 500)
    except Exception:
        db.session.rollback()
        logger.exception("Unexpected error while generating chart data.")
        return _json_error("Unable to retrieve chart data.", 500)


# ---------------------------------------------------------------------------
# Blueprint error handlers
# ---------------------------------------------------------------------------

@reports.errorhandler(400)
def handle_bad_request(_error):
    return _json_error("The request is invalid.", 400)


@reports.errorhandler(401)
def handle_unauthorized(_error):
    return _json_error("Authentication is required.", 401)


@reports.errorhandler(403)
def handle_forbidden(_error):
    return _json_error("Administrator access is required.", 403)


@reports.errorhandler(404)
def handle_not_found(_error):
    return _json_error("The requested report endpoint was not found.", 404)


@reports.errorhandler(413)
def handle_payload_too_large(_error):
    return _json_error("The request is too large.", 413)


@reports.errorhandler(500)
def handle_internal_error(_error):
    db.session.rollback()
    logger.exception("Unhandled reports blueprint error.")
    return _json_error("The reporting request could not be completed.", 500)


@reports.errorhandler(HTTPException)
def handle_http_exception(error):
    status = int(getattr(error, "code", 500) or 500)

    if status == 400:
        return _json_error("The request is invalid.", 400)
    if status == 401:
        return _json_error("Authentication is required.", 401)
    if status == 403:
        return _json_error("Administrator access is required.", 403)
    if status == 404:
        return _json_error("The requested report endpoint was not found.", 404)
    if status == 413:
        return _json_error("The request is too large.", 413)

    return _json_error("The reporting request could not be completed.", status)


@reports.errorhandler(Exception)
def handle_unexpected_error(_error):
    db.session.rollback()
    logger.exception("Unhandled exception in reports blueprint.")
    return _json_error("The reporting request could not be completed.", 500)