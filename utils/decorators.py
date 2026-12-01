"""
GateKeeper AI
Authorization Decorators

Reusable access-control decorators for protecting Flask routes.

Decorators:
    @admin_required
    @staff_required
"""

from functools import wraps
from datetime import datetime, timezone

from flask import abort
from flask_login import current_user, login_required


def admin_required(func):
    """
    Restrict access to authenticated administrators.

    Unauthenticated users are redirected to the login page according
    to the application's Flask-Login configuration.

    Authenticated users without the admin role receive HTTP 403.
    """

    @wraps(func)
    @login_required
    def decorated_function(*args, **kwargs):
        if current_user.role != "admin":
            abort(403)

        return func(*args, **kwargs)

    return decorated_function


def staff_required(func):
    """
    Restrict access to authenticated administrators and guards.

    Unauthenticated users follow Flask-Login's configured login
    behavior. Authenticated users with any other role receive HTTP 403.
    """

    @wraps(func)
    @login_required
    def decorated_function(*args, **kwargs):
        if current_user.role not in ("admin", "guard"):
            abort(403)

        return func(*args, **kwargs)

    return decorated_function


def module_required(permission):
    """Require a staff role with a server-side module permission and validity."""
    def decorator(func):
        @wraps(func)
        @login_required
        def decorated_function(*args, **kwargs):
            role = str(getattr(current_user, "role", "") or "").strip().lower()
            if role == "admin":
                return func(*args, **kwargs)
            if role != "guard":
                abort(403)

            now = datetime.now(timezone.utc).replace(tzinfo=None)
            for field in ("valid_from", "valid_until"):
                boundary = getattr(current_user, field, None)
                if boundary is None:
                    continue
                if boundary.tzinfo is not None:
                    boundary = boundary.astimezone(timezone.utc).replace(tzinfo=None)
                if field == "valid_from" and now < boundary:
                    abort(403)
                if field == "valid_until" and now >= boundary:
                    abort(403)

            if not current_user.has_permission(permission):
                abort(403)
            return func(*args, **kwargs)
        return decorated_function
    return decorator