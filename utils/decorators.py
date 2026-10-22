"""
GateKeeper AI
Authorization Decorators

Reusable access-control decorators for protecting Flask routes.

Decorators:
    @admin_required
    @staff_required
"""

from functools import wraps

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