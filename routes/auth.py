"""
GateKeeper AI
Authentication Routes

Handles user login and logout for admin and guard accounts.

Dependencies:
    Flask
    Flask-Login
    Werkzeug
    database.models.User
"""

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required, login_user, logout_user
from werkzeug.security import check_password_hash

from database.models import User


# Authentication blueprint
auth = Blueprint("auth", __name__)


def _get_dashboard_url(user):
    """Return the dashboard endpoint URL for the user's role."""
    if user.role == "admin":
        return url_for("admin.dashboard")

    if user.role == "guard":
        return url_for("guard.dashboard")

    # Reject unexpected roles instead of granting dashboard access.
    return None


@auth.route("/login", methods=["GET", "POST"])
def login():
    """Authenticate an admin or guard account."""
    if request.method == "GET" and current_user.is_authenticated:
        dashboard_url = _get_dashboard_url(current_user)

        if dashboard_url:
            return redirect(dashboard_url)

        logout_user()
        flash("Your account role is not authorized.", "danger")
        return redirect(url_for("auth.login"))

    if request.method == "POST":
        if current_user.is_authenticated:
            logout_user()

        email = (request.form.get("email") or request.form.get("username") or "").strip().lower()
        password = request.form.get("password", "")

        if not email or not password:
            flash("Invalid email or password.", "danger")
            return render_template("login.html")

        # Look up the account by email.
        user = User.query.filter_by(email=email).first()

        # Use a generic message to avoid revealing whether an account exists.
        if user is None:
            flash("Invalid email or password.", "danger")
            return render_template("login.html")

        if not check_password_hash(user.password_hash, password):
            flash("Invalid email or password.", "danger")
            return render_template("login.html")

        if not user.is_active:
            flash("Your account is inactive.", "danger")
            return render_template("login.html")

        dashboard_url = _get_dashboard_url(user)

        if dashboard_url is None:
            flash("Your account role is not authorized.", "danger")
            return render_template("login.html")

        # Authenticate the user using Flask-Login.
        login_user(user)

        flash("Login successful.", "success")
        return redirect(dashboard_url)

    return render_template("login.html")


@auth.route("/logout", methods=["GET"])
@login_required
def logout():
    """Log out the current user."""
    logout_user()
    flash("You have been logged out successfully.", "success")
    return redirect(url_for("auth.login"))