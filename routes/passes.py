"""Pass creation, QR delivery, printing, and revocation routes."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import or_
from sqlalchemy.exc import SQLAlchemyError

from database.database import db
from database.models import Pass, Vehicle, Visitor
from services.pass_service import create_pass, revoke_pass
from utils.decorators import admin_required, module_required, staff_required
from utils.validators import validate_email, validate_phone

passes_bp = Blueprint("passes", __name__, url_prefix="/passes")
logger = logging.getLogger(__name__)


def _is_admin() -> bool:
    return str(getattr(current_user, "role", "") or "").strip().lower() == "admin"


def _payload():
    if request.is_json:
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            raise ValueError("Request body must be a JSON object.")
        return value
    return request.form.to_dict()


def _parse_limit(value, field_name, default=None):
    if value in (None, ""):
        return default
    if str(value).strip().lower() in {"unlimited", "none"}:
        return None
    try:
        limit = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be a positive number or unlimited.") from exc
    if limit < 1:
        raise ValueError(f"{field_name} must be a positive number or unlimited.")
    return limit


def _create_or_get_visitor(data):
    if str(data.get("create_new_visitor", "")).lower() not in {"1", "true", "yes", "on"}:
        try:
            visitor_id = int(data.get("visitor_id", ""))
        except (TypeError, ValueError) as exc:
            raise ValueError("Select an existing visitor or choose Add New Visitor.") from exc
        visitor = db.session.get(Visitor, visitor_id)
        if visitor is None:
            raise ValueError("Visitor not found.")
        return visitor, False

    name = str(data.get("new_visitor_name", "")).strip()
    phone = str(data.get("new_visitor_phone", "")).strip()
    email = str(data.get("new_visitor_email", "")).strip()
    purpose = str(data.get("new_visitor_purpose", "")).strip()
    if not name or len(name) > 120:
        raise ValueError("Enter a visitor name of at most 120 characters.")
    if not validate_phone(phone):
        raise ValueError("Enter a valid visitor phone number.")
    if email and not validate_email(email):
        raise ValueError("Enter a valid visitor email address.")
    if not purpose or len(purpose) > 255:
        raise ValueError("Enter the visitor's purpose of visit.")

    visitor = Visitor(name=name, phone=phone, email=email or None, purpose=purpose)
    db.session.add(visitor)
    db.session.flush()
    return visitor, True


def handle_passes_request():
    """Handle the existing admin pass page and its creation/revocation forms."""
    if request.method == "POST":
        if not _is_admin():
            if request.is_json:
                return jsonify({"success": False, "message": "Admin privileges required."}), 403
            abort(403)

        try:
            data = _payload()
            if str(data.get("status", "")).strip().lower() == "revoked":
                pass_id = int(data.get("pass_id", ""))
                result = revoke_pass(pass_id)
                if not result.get("success"):
                    raise ValueError(result.get("message", "Unable to revoke pass."))
                if request.is_json:
                    return jsonify(result), 200
                flash(result.get("message", "Pass revoked."), "success")
                return redirect(url_for("admin.passes"))

            visitor, new_visitor = _create_or_get_visitor(data)
            vehicle_value = data.get("vehicle_id")
            vehicle_id = int(vehicle_value) if vehicle_value not in (None, "", "0") else None
            if vehicle_id is not None and db.session.get(Vehicle, vehicle_id) is None:
                raise ValueError("Vehicle not found.")

            valid_from = data.get("valid_from")
            valid_until = data.get("valid_until")
            if not valid_from or not valid_until:
                raise ValueError("Valid From and Valid Until are required.")

            created = create_pass(
                visitor_id=visitor.id,
                valid_from=valid_from,
                valid_until=valid_until,
                vehicle_id=vehicle_id,
                pass_number=data.get("pass_number") or None,
                entry_limit=_parse_limit(data.get("entry_limit"), "Entry limit", 1),
                scan_limit=_parse_limit(data.get("scan_limit"), "Scan limit"),
                gate=(data.get("gate") or "").strip() or None,
                title=(data.get("title") or "VISITOR PASS").strip(),
                institution_name=(data.get("institution_name") or "").strip() or None,
                theme=(data.get("theme") or "blue").strip(),
                layout=(data.get("layout") or "standard").strip(),
                security_instructions=(data.get("security_instructions") or "").strip() or None,
                footer=(data.get("footer") or "").strip() or None,
            )
            if not created.get("success"):
                db.session.rollback()
                raise ValueError(created.get("message", "Pass creation failed."))

            pass_id = created["pass_id"]
            if request.is_json:
                return jsonify({
                    "success": True,
                    "pass_id": pass_id,
                    "pass_number": created["pass_number"],
                    "qr_image_url": url_for("passes.qr_image", pass_id=pass_id),
                    "print_url": url_for("passes.print_pass", pass_id=pass_id),
                    "message": "Pass created successfully.",
                }), 201

            flash(
                f"Pass {created['pass_number']} created successfully."
                + (" Visitor saved." if new_visitor else ""),
                "success",
            )
            return redirect(url_for("passes.print_pass", pass_id=pass_id))

        except (ValueError, TypeError) as exc:
            db.session.rollback()
            if request.is_json:
                return jsonify({"success": False, "message": str(exc)}), 400
            flash(str(exc), "danger")
            return redirect(url_for("admin.passes"))
        except SQLAlchemyError:
            db.session.rollback()
            logger.exception("Database error while handling a pass request.")
            if request.is_json:
                return jsonify({"success": False, "message": "Database error while saving the pass."}), 500
            flash("A database error prevented the pass operation.", "danger")
            return redirect(url_for("admin.passes"))

    search_query = (request.args.get("q") or request.args.get("search") or "").strip()
    status_filter = (request.args.get("status") or "").strip().lower()
    query = Pass.query
    if search_query:
        pattern = f"%{search_query}%"
        query = query.filter(or_(Pass.pass_number.ilike(pattern), Pass.status.ilike(pattern)))
    if status_filter:
        query = query.filter(Pass.status == status_filter)

    return render_template(
        "admin/passes.html",
        passes=query.order_by(Pass.id.desc()).all(),
        visitors=Visitor.query.order_by(Visitor.name.asc()).all(),
        vehicles=Vehicle.query.filter(Vehicle.status == "active").order_by(Vehicle.id.desc()).all(),
        search_query=search_query,
        status_filter=status_filter,
        is_admin=_is_admin(),
    )


@passes_bp.route("", methods=["GET", "POST"], endpoint="index")
@passes_bp.route("/", methods=["GET", "POST"])
@login_required
@staff_required
@module_required("pass_verification")
def index():
    return handle_passes_request()


@passes_bp.route("/add", methods=["POST"], endpoint="add_pass")
@passes_bp.route("/create", methods=["POST"], endpoint="create_pass")
@login_required
@admin_required
def add_pass():
    return handle_passes_request()


@passes_bp.route("/<int:pass_id>/qr", methods=["GET"], endpoint="qr_image")
@login_required
@staff_required
@module_required("pass_verification")
def qr_image(pass_id):
    pass_obj = db.session.get(Pass, pass_id)
    if pass_obj is None:
        abort(404)
    directory = Path(current_app.config["QR_CODE_FOLDER"]).resolve()
    filename = re.sub(r"[^A-Za-z0-9_-]+", "_", pass_obj.pass_number).strip("_-")[:100]
    image_path = (directory / f"{filename}.png").resolve()
    if image_path.parent != directory or not image_path.is_file():
        abort(404)
    return send_file(
        image_path,
        mimetype="image/png",
        as_attachment=request.args.get("download") == "1",
        download_name=f"pass-{pass_obj.pass_number}.png",
    )


@passes_bp.route("/<int:pass_id>/print", methods=["GET"], endpoint="print_pass")
@login_required
@staff_required
@module_required("pass_verification")
def print_pass(pass_id):
    pass_obj = db.session.get(Pass, pass_id)
    if pass_obj is None:
        abort(404)
    return render_template("pass_view.html", gate_pass=pass_obj)
