# routes/visitors.py

import os
import uuid
import logging
from pathlib import Path

from flask import (
    Blueprint,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
    abort,
)
from flask_login import login_required, current_user
from sqlalchemy import or_, inspect
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.utils import secure_filename
from PIL import Image, UnidentifiedImageError

from database.database import db
from database.models import Visitor
from utils.decorators import admin_required, module_required, staff_required
from utils.validators import validate_email, validate_phone


visitors = Blueprint("visitors", __name__, url_prefix="/visitors")

logger = logging.getLogger(__name__)

# Allowed image formats and their permitted filename extensions.
ALLOWED_IMAGE_EXTENSIONS = {
    ".jpg": "JPEG",
    ".jpeg": "JPEG",
    ".png": "PNG",
    ".webp": "WEBP",
}

DEFAULT_MAX_PHOTO_SIZE = 5 * 1024 * 1024  # 5 MB


def _is_admin():
    """
    Determine whether the current user has administrative privileges.

    The application's admin_required decorator remains the primary
    authorization mechanism for modifying visitor records.
    """
    role = getattr(current_user, "role", None)
    return str(role or "").strip().lower() == "admin"


def _visitor_upload_dir():
    """
    Resolve the visitor upload directory safely.

    VISITOR_UPLOAD_FOLDER may be configured as an absolute path or a
    path relative to the Flask application's root directory.
    Otherwise, uploads/visitors is used.
    """
    configured_path = current_app.config.get("VISITOR_UPLOAD_FOLDER")

    if configured_path:
        upload_dir = Path(configured_path).expanduser()
        if not upload_dir.is_absolute():
            upload_dir = Path(current_app.root_path) / upload_dir
    else:
        upload_dir = Path(current_app.root_path) / "uploads" / "visitors"

    upload_dir = upload_dir.resolve()
    upload_dir.mkdir(parents=True, exist_ok=True)

    return upload_dir


def _max_photo_size():
    """Return the configured maximum photo upload size."""
    configured_size = current_app.config.get(
        "VISITOR_MAX_PHOTO_SIZE",
        DEFAULT_MAX_PHOTO_SIZE,
    )

    try:
        size = int(configured_size)
    except (TypeError, ValueError):
        size = DEFAULT_MAX_PHOTO_SIZE

    return max(1, size)


def _validate_photo(file_storage):
    """
    Validate an uploaded visitor photo.

    Checks:
    - A filename and supported extension are present.
    - The file is within the configured size limit.
    - Pillow can identify and verify the actual image contents.
    - The image format agrees with the filename extension.

    Returns (validated_bytes, extension) or raises ValueError.
    """
    if not file_storage or not file_storage.filename:
        return None, None

    original_name = secure_filename(file_storage.filename)

    if not original_name:
        raise ValueError("The uploaded photo has an invalid filename.")

    extension = Path(original_name).suffix.lower()

    if extension not in ALLOWED_IMAGE_EXTENSIONS:
        raise ValueError(
            "Invalid photo format. Upload a JPG, JPEG, PNG, or WEBP image."
        )

    try:
        file_storage.stream.seek(0)
        contents = file_storage.stream.read(_max_photo_size() + 1)
        file_storage.stream.seek(0)
    except (OSError, ValueError):
        raise ValueError("The uploaded photo could not be read.")

    if not contents:
        raise ValueError("The uploaded photo is empty.")

    if len(contents) > _max_photo_size():
        limit_mb = _max_photo_size() / (1024 * 1024)
        raise ValueError(
            f"The visitor photo must not exceed {limit_mb:g} MB."
        )

    import io

    try:
        with Image.open(io.BytesIO(contents)) as image:
            actual_format = image.format

            if actual_format not in {"JPEG", "PNG", "WEBP"}:
                raise ValueError(
                    "The uploaded file is not a supported image."
                )

            expected_format = ALLOWED_IMAGE_EXTENSIONS[extension]

            if actual_format != expected_format:
                raise ValueError(
                    "The photo extension does not match its actual image format."
                )

            image.verify()

        # Reopen after verify to validate that the image can be decoded.
        with Image.open(io.BytesIO(contents)) as image:
            image.load()

    except ValueError:
        raise
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ):
        raise ValueError(
            "The uploaded photo is corrupted or is not a valid image."
        )

    return contents, extension


def _save_photo(contents, extension):
    """
    Save validated photo bytes using a unique, safe filename.

    Returns the stored filename, not an absolute filesystem path.
    """
    if contents is None:
        return None

    upload_dir = _visitor_upload_dir()

    filename = f"{uuid.uuid4().hex}{extension}"
    destination = (upload_dir / filename).resolve()

    # Explicitly ensure the destination remains inside the upload directory.
    if destination.parent != upload_dir:
        raise ValueError("Invalid photo destination.")

    try:
        with destination.open("xb") as photo_file:
            photo_file.write(contents)
    except FileExistsError:
        # UUID collisions are extremely unlikely; fail safely if one occurs.
        raise OSError("Could not allocate a unique photo filename.")

    return filename


def _delete_photo_file(filename):
    """
    Delete a stored visitor photo safely.

    Only files directly inside the configured visitor upload directory
    may be removed. Missing files are ignored.
    """
    if not filename:
        return

    try:
        upload_dir = _visitor_upload_dir()
        candidate = (upload_dir / str(filename)).resolve()

        if candidate.parent != upload_dir:
            logger.warning("Refusing to delete an unsafe visitor photo path.")
            return

        if candidate.is_file():
            candidate.unlink()

    except OSError:
        logger.exception("Unable to remove a visitor photo: %s", filename)


def _get_form_data():
    """Read and normalize visitor form fields."""
    return {
        "name": (request.form.get("name") or "").strip(),
        "phone": (request.form.get("phone") or "").strip(),
        "email": (request.form.get("email") or "").strip(),
        "purpose": (request.form.get("purpose") or "").strip(),
    }


def _validate_visitor_data(data):
    """
    Validate visitor fields using the existing application validators.

    Returns a list of user-friendly validation errors.
    """
    errors = []

    if not data["name"]:
        errors.append("Visitor name is required.")
    elif len(data["name"]) > 150:
        errors.append("Visitor name must not exceed 150 characters.")

    if not data["phone"]:
        errors.append("Phone number is required.")
    else:
        try:
            valid_phone = validate_phone(data["phone"])
            if valid_phone is False:
                errors.append("Enter a valid phone number.")
        except (ValueError, TypeError):
            errors.append("Enter a valid phone number.")

    if data["email"]:
        try:
            valid_email = validate_email(data["email"])
            if valid_email is False:
                errors.append("Enter a valid email address.")
        except (ValueError, TypeError):
            errors.append("Enter a valid email address.")

    if len(data["email"]) > 254:
        errors.append("Email address must not exceed 254 characters.")

    if len(data["purpose"]) > 500:
        errors.append("Purpose must not exceed 500 characters.")

    return errors


def _visitor_form_context(visitor=None, mode="add", errors=None, form_data=None):
    """
    Build a consistent context for the existing admin/visitors.html template.

    The template can use mode to decide whether to display a list, add form,
    edit form, or visitor details.
    """
    return {
        "visitors": [visitor] if visitor is not None else [],
        "visitor": visitor,
        "mode": mode,
        "errors": errors or [],
        "form_data": form_data or {},
        "is_admin": _is_admin(),
        "search_query": "",
    }


def _render_visitor_form(visitor=None, mode="add", errors=None, form_data=None):
    """Render the existing visitors template with form-specific context."""
    context = _visitor_form_context(
        visitor=visitor,
        mode=mode,
        errors=errors,
        form_data=form_data,
    )

    return render_template("admin/visitors.html", **context)


def _get_visitor_or_404(visitor_id):
    """Retrieve a visitor or return HTTP 404."""
    visitor = db.session.get(Visitor, visitor_id)

    if visitor is None:
        abort(404, description="Visitor not found.")

    return visitor


def _get_linked_records(visitor_id):
    """
    Discover foreign-key relationships referencing Visitor.

    This avoids assuming particular pass/log model names and prevents deleting
    a visitor when existing database tables reference that visitor.

    The check covers foreign keys declared in the active database schema.
    """
    inspector = inspect(db.engine)
    linked_records = []

    visitor_table = Visitor.__table__
    visitor_table_name = visitor_table.name

    try:
        table_names = inspector.get_table_names()
    except SQLAlchemyError:
        logger.exception("Could not inspect database relationships.")
        raise

    for table_name in table_names:
        if table_name == visitor_table_name:
            continue

        try:
            foreign_keys = inspector.get_foreign_keys(table_name)
        except SQLAlchemyError:
            logger.exception(
                "Could not inspect foreign keys for table %s.",
                table_name,
            )
            raise

        for foreign_key in foreign_keys:
            referred_table = foreign_key.get("referred_table")
            referred_schema = foreign_key.get("referred_schema")

            if referred_table != visitor_table_name:
                continue

            referred_columns = foreign_key.get("referred_columns") or []
            constrained_columns = foreign_key.get("constrained_columns") or []

            if not referred_columns or not constrained_columns:
                continue

            visitor_primary_keys = [
                column.name for column in visitor_table.primary_key.columns
            ]

            for index, referred_column in enumerate(referred_columns):
                if referred_column not in visitor_primary_keys:
                    continue

                if index >= len(constrained_columns):
                    continue

                constrained_column = constrained_columns[index]

                table = db.metadata.tables.get(table_name)

                if table is None:
                    # Reflect a table not registered in the application's
                    # metadata, using the existing engine rather than creating
                    # any new database instance.
                    from sqlalchemy import MetaData, Table

                    reflected_metadata = MetaData()
                    table = Table(
                        table_name,
                        reflected_metadata,
                        schema=foreign_key.get("referred_schema")
                        if False
                        else None,
                        autoload_with=db.engine,
                    )

                if constrained_column not in table.c:
                    continue

                visitor_pk_value = getattr(
                    _get_visitor_or_404(visitor_id),
                    referred_column,
                    None,
                )

                if visitor_pk_value is None:
                    continue

                statement = (
                    db.select(table.c[constrained_column])
                    .where(table.c[constrained_column] == visitor_pk_value)
                    .limit(1)
                )

                if db.session.execute(statement).first() is not None:
                    linked_records.append(table_name)
                    break

            if table_name in linked_records:
                break

    return sorted(set(linked_records))


def _is_linked_record_integrity_error(error):
    """Recognize common foreign-key and referential-integrity failures."""
    message = str(error).lower()

    indicators = (
        "foreign key constraint failed",
        "foreign key violation",
        "integrity constraint violation",
        "is still referenced",
        "violates foreign key",
        "referential integrity",
    )

    return any(indicator in message for indicator in indicators)


@visitors.route("/", methods=["GET"], endpoint="index")
@visitors.route("/", methods=["GET"])
@login_required
@staff_required
@module_required("visitor_management")
def list_visitors():
    """List visitors newest first, optionally filtering by search text."""
    search_query = (request.args.get("q") or "").strip()

    query = Visitor.query

    if search_query:
        search_pattern = f"%{search_query}%"

        query = query.filter(
            or_(
                Visitor.name.ilike(search_pattern),
                Visitor.phone.ilike(search_pattern),
                Visitor.email.ilike(search_pattern),
            )
        )

    created_column = getattr(Visitor, "created_at", None)

    if created_column is not None:
        query = query.order_by(created_column.desc(), Visitor.id.desc())
    else:
        query = query.order_by(Visitor.id.desc())

    visitor_records = query.all()

    return render_template(
        "admin/visitors.html",
        visitors=visitor_records,
        visitor=None,
        mode="list",
        is_admin=_is_admin(),
        search_query=search_query,
        errors=[],
        form_data={},
    )


@visitors.route("/add", methods=["GET", "POST"], endpoint="create_visitor")
@visitors.route("/add", methods=["GET", "POST"])
@login_required
@staff_required
@module_required("visitor_management")
def add_visitor():
    """Display the visitor form and create a visitor for administrators."""
    if not _is_admin():
        if request.method == "POST":
            flash("Only administrators can register new visitors.", "danger")
            return redirect(url_for("visitors.list_visitors"))

        # Guards can view visitor records but cannot add new ones.
        abort(403)

    if request.method == "GET":
        return _render_visitor_form(mode="add")

    data = _get_form_data()
    errors = _validate_visitor_data(data)

    uploaded_photo = request.files.get("photo")
    photo_contents = None
    photo_extension = None

    if uploaded_photo and uploaded_photo.filename:
        try:
            photo_contents, photo_extension = _validate_photo(uploaded_photo)
        except ValueError as exc:
            errors.append(str(exc))

    if errors:
        for error in errors:
            flash(error, "danger")

        return _render_visitor_form(
            mode="add",
            errors=errors,
            form_data=data,
        )

    saved_photo = None

    try:
        if photo_contents is not None:
            saved_photo = _save_photo(photo_contents, photo_extension)

        visitor = Visitor(
            name=data["name"],
            phone=data["phone"],
            email=data["email"] or None,
            purpose=data["purpose"] or None,
            photo=saved_photo,
        )

        db.session.add(visitor)
        db.session.commit()

        flash("Visitor registered successfully.", "success")
        return redirect(url_for("visitors.list_visitors"))

    except (SQLAlchemyError, OSError, ValueError):
        db.session.rollback()

        if saved_photo:
            _delete_photo_file(saved_photo)

        logger.exception("Failed to register visitor.")

        flash(
            "The visitor could not be registered. Please check the details "
            "and try again.",
            "danger",
        )

        return _render_visitor_form(
            mode="add",
            form_data=data,
        )


@visitors.route("/<int:visitor_id>/edit", methods=["GET", "POST"])
@login_required
@staff_required
@module_required("visitor_management")
def edit_visitor(visitor_id):
    """Display and process edits to an existing visitor."""
    visitor = _get_visitor_or_404(visitor_id)

    if not _is_admin():
        if request.method == "POST":
            flash("Only administrators can edit visitor records.", "danger")
            return redirect(
                url_for("visitors.visitor_details", visitor_id=visitor.id)
            )

        abort(403)

    if request.method == "GET":
        return _render_visitor_form(
            visitor=visitor,
            mode="edit",
            form_data={
                "name": visitor.name or "",
                "phone": visitor.phone or "",
                "email": visitor.email or "",
                "purpose": visitor.purpose or "",
            },
        )

    data = _get_form_data()
    errors = _validate_visitor_data(data)

    uploaded_photo = request.files.get("photo")
    photo_contents = None
    photo_extension = None

    if uploaded_photo and uploaded_photo.filename:
        try:
            photo_contents, photo_extension = _validate_photo(uploaded_photo)
        except ValueError as exc:
            errors.append(str(exc))

    if errors:
        for error in errors:
            flash(error, "danger")

        return _render_visitor_form(
            visitor=visitor,
            mode="edit",
            errors=errors,
            form_data=data,
        )

    old_photo = visitor.photo
    new_photo = None

    try:
        if photo_contents is not None:
            new_photo = _save_photo(photo_contents, photo_extension)

        visitor.name = data["name"]
        visitor.phone = data["phone"]
        visitor.email = data["email"] or None
        visitor.purpose = data["purpose"] or None

        # Preserve the current photo when no replacement is uploaded.
        if new_photo:
            visitor.photo = new_photo

        db.session.commit()

        # Only remove the old file after the database update succeeds.
        if new_photo and old_photo and old_photo != new_photo:
            _delete_photo_file(old_photo)

        flash("Visitor details updated successfully.", "success")

        return redirect(
            url_for("visitors.visitor_details", visitor_id=visitor.id)
        )

    except (SQLAlchemyError, OSError, ValueError):
        db.session.rollback()

        if new_photo:
            _delete_photo_file(new_photo)

        logger.exception(
            "Failed to update visitor record %s.",
            visitor_id,
        )

        flash(
            "The visitor details could not be updated. Please try again.",
            "danger",
        )

        # Refresh the model after rollback in case its attributes expired.
        visitor = _get_visitor_or_404(visitor_id)

        return _render_visitor_form(
            visitor=visitor,
            mode="edit",
            form_data=data,
        )


@visitors.route("/<int:visitor_id>", methods=["GET"], endpoint="view_visitor")
@visitors.route("/<int:visitor_id>", methods=["GET"])
@login_required
@staff_required
@module_required("visitor_management")
def visitor_details(visitor_id):
    """Display details for a single visitor."""
    visitor = _get_visitor_or_404(visitor_id)

    return _render_visitor_form(
        visitor=visitor,
        mode="details",
        form_data={
            "name": visitor.name or "",
            "phone": visitor.phone or "",
            "email": visitor.email or "",
            "purpose": visitor.purpose or "",
        },
    )


@visitors.route("/<int:visitor_id>/photo", methods=["GET"], endpoint="visitor_photo")
@login_required
@staff_required
@module_required("visitor_management")
def visitor_photo(visitor_id):
    """Serve a validated visitor image from the configured upload directory."""
    visitor = _get_visitor_or_404(visitor_id)
    if not visitor.photo:
        abort(404)

    upload_dir = _visitor_upload_dir()
    photo_name = Path(visitor.photo).name
    if photo_name != visitor.photo:
        abort(404)
    photo_path = (upload_dir / photo_name).resolve()
    if photo_path.parent != upload_dir or not photo_path.is_file():
        abort(404)

    mimetype = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }.get(photo_path.suffix.lower())
    if mimetype is None:
        abort(404)

    return send_file(
        photo_path,
        mimetype=mimetype,
        conditional=True,
        max_age=3600,
    )


@visitors.route("/<int:visitor_id>/delete", methods=["POST"])
@login_required
@staff_required
@module_required("visitor_management")
def delete_visitor(visitor_id):
    """Delete a visitor only when no records depend on that visitor."""
    if not _is_admin():
        flash("Only administrators can delete visitor records.", "danger")
        return redirect(url_for("visitors.list_visitors"))

    visitor = _get_visitor_or_404(visitor_id)
    old_photo = visitor.photo

    try:
        linked_records = _get_linked_records(visitor_id)

        if linked_records:
            db.session.rollback()

            linked_names = ", ".join(linked_records)

            flash(
                "This visitor cannot be deleted because related records "
                f"still exist in: {linked_names}. Remove or reassign those "
                "records first.",
                "danger",
            )

            return redirect(
                url_for("visitors.visitor_details", visitor_id=visitor_id)
            )

        db.session.delete(visitor)
        db.session.commit()

        # Remove the photo only after a successful database deletion.
        if old_photo:
            _delete_photo_file(old_photo)

        flash("Visitor deleted successfully.", "success")
        return redirect(url_for("visitors.list_visitors"))

    except IntegrityError as exc:
        db.session.rollback()

        logger.warning(
            "Visitor %s could not be deleted because of database integrity "
            "constraints: %s",
            visitor_id,
            exc,
        )

        if _is_linked_record_integrity_error(exc):
            flash(
                "This visitor cannot be deleted because a pass, gate log, "
                "or another record still references them. Related records "
                "must be handled first.",
                "danger",
            )
        else:
            flash(
                "The visitor could not be deleted because of a database "
                "integrity constraint.",
                "danger",
            )

        return redirect(
            url_for("visitors.visitor_details", visitor_id=visitor_id)
        )

    except SQLAlchemyError:
        db.session.rollback()

        logger.exception(
            "Database error while deleting visitor %s.",
            visitor_id,
        )

        flash(
            "The visitor could not be deleted because of a database error.",
            "danger",
        )

        return redirect(
            url_for("visitors.visitor_details", visitor_id=visitor_id)
        )