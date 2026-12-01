import os
import click
from datetime import datetime, timezone
from pathlib import Path

from flask import Flask, redirect, render_template, url_for
from flask_login import LoginManager, current_user
from werkzeug.security import generate_password_hash
from sqlalchemy import inspect

from config import Config
from database.database import db
from database.models import User
from routes.auth import auth
from routes.admin import admin
from routes.guard import guard
from routes.visitors import visitors
from routes.vehicles import vehicles
from routes.reports import reports
from routes.api import api
from routes.passes import passes_bp
from utils.helpers import ensure_directory


# --------------------------------------------------
# Application Configuration
# --------------------------------------------------

app = Flask(__name__)
app.config.from_object(Config)

if os.getenv("TESTING") == "1" or os.getenv("FLASK_ENV") == "testing":
    app.config["TESTING"] = True


def create_app(config_name=None):
    """Application factory for testing and runtime deployment."""
    if config_name == "testing" or os.getenv("TESTING") == "1":
        app.config["TESTING"] = True
    return app

# Initialize the existing SQLAlchemy instance.
db.init_app(app)

# Initialize Flask-Login.
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "auth.login"


# --------------------------------------------------
# Template Context Processors
# --------------------------------------------------

@app.context_processor
def inject_template_globals():
    """Make current_app and current local datetime available in templates."""
    from datetime import datetime
    from flask import current_app
    return {
        "current_app": current_app,
        "now": datetime.now(),
    }


# --------------------------------------------------
# User Loader
# --------------------------------------------------

@app.before_request
def ensure_fresh_request_auth():
    """Ensure cached user state on flask.g is cleared per request in persistent contexts."""
    from flask import g
    if "_login_user" in g:
        del g._login_user


@login_manager.user_loader
def load_user(user_id):
    """Load an authenticated user by their database ID."""
    try:
        user = db.session.get(User, int(user_id))
        if user is None or not user.is_active:
            return None
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        for boundary, is_start in (
            (user.valid_from, True),
            (user.valid_until, False),
        ):
            if boundary is None:
                continue
            if boundary.tzinfo is not None:
                boundary = boundary.astimezone(timezone.utc).replace(tzinfo=None)
            if is_start and now < boundary or not is_start and now >= boundary:
                return None
        return user
    except (TypeError, ValueError):
        return None


# --------------------------------------------------
# Blueprint Registration
# --------------------------------------------------

app.register_blueprint(auth)
app.register_blueprint(admin)
app.register_blueprint(guard)
app.register_blueprint(visitors)
app.register_blueprint(vehicles)
app.register_blueprint(reports)
app.register_blueprint(api)
app.register_blueprint(passes_bp)


# --------------------------------------------------
# Directory Initialization
# --------------------------------------------------

BASE_DIR = Path(app.root_path)

DIRECTORIES = [
    BASE_DIR / "uploads",
    BASE_DIR / "uploads" / "visitors",
    BASE_DIR / "uploads" / "vehicles",
    BASE_DIR / "uploads" / "documents",
    BASE_DIR / "qr_codes",
    BASE_DIR / "reports",
    BASE_DIR / "reports" / "generated",
]

for directory in DIRECTORIES:
    ensure_directory(directory)


# --------------------------------------------------
# Database and Default Administrator Initialization
# --------------------------------------------------

def ensure_schema_compatibility():
    """Apply non-destructive SQLite column additions to existing databases."""
    additions = {
        "users": {
            "assigned_gate": "VARCHAR(100)",
            "permissions": (
                "TEXT NOT NULL DEFAULT "
                "'[\"dashboard\",\"visitor_management\",\"vehicle_management\","
                "\"qr_scanning\",\"vehicle_verification\",\"entry_recording\","
                "\"exit_recording\",\"alerts\",\"reports\",\"pass_verification\"]'"
            ),
            "valid_from": "DATETIME",
            "valid_until": "DATETIME",
            "max_scans": "INTEGER",
            "scan_count": "INTEGER NOT NULL DEFAULT 0",
        },
        "passes": {
            "entry_limit": "INTEGER DEFAULT 1",
            "entries_used": "INTEGER NOT NULL DEFAULT 0",
            "scan_limit": "INTEGER",
            "scans_used": "INTEGER NOT NULL DEFAULT 0",
            "gate": "VARCHAR(100)",
            "title": "VARCHAR(120) NOT NULL DEFAULT 'VISITOR PASS'",
            "institution_name": "VARCHAR(150)",
            "theme": "VARCHAR(20) NOT NULL DEFAULT 'blue'",
            "layout": "VARCHAR(20) NOT NULL DEFAULT 'standard'",
            "security_instructions": "VARCHAR(500)",
            "footer": "VARCHAR(200)",
        },
        "gate_logs": {
            "pass_id": "INTEGER",
            "user_id": "INTEGER",
            "reason": "VARCHAR(500)",
        },
    }

    tables = set(inspect(db.engine).get_table_names())
    with db.engine.begin() as connection:
        for table_name, columns in additions.items():
            if table_name not in tables:
                continue
            existing = {
                column["name"]
                for column in inspect(connection).get_columns(table_name)
            }
            for column_name, definition in columns.items():
                if column_name not in existing:
                    connection.exec_driver_sql(
                        f'ALTER TABLE "{table_name}" '
                        f'ADD COLUMN "{column_name}" {definition}'
                    )


@app.cli.command("create-admin")
@click.option("--name", prompt="Administrator name")
@click.option("--email", prompt="Administrator email")
def create_admin_command(name, email):
    """Create the first administrator without a hardcoded credential."""
    email = email.strip().lower()
    if not name.strip() or not email:
        raise click.ClickException("Name and email are required.")
    if User.query.filter_by(email=email).first():
        raise click.ClickException("An account with that email already exists.")

    password = click.prompt("Administrator password", hide_input=True,
                            confirmation_prompt=True)
    if len(password) < 12:
        raise click.ClickException("Use a password of at least 12 characters.")

    db.session.add(User(
        name=name.strip(),
        email=email,
        password_hash=generate_password_hash(password),
        role="admin",
        is_active=True,
    ))
    db.session.commit()
    click.echo("Administrator account created.")


with app.app_context():
    db.create_all()
    ensure_schema_compatibility()


# --------------------------------------------------
@app.route("/qr_codes/<path:filename>")
def serve_qr_code(filename):
    """Serve generated QR code images."""
    from flask import send_from_directory
    qr_dir = Path(app.root_path) / "qr_codes"
    return send_from_directory(qr_dir, filename)


# Home Route
# --------------------------------------------------

@app.route("/")
def home():
    """Redirect users to login or their role-specific dashboard."""
    if not current_user.is_authenticated:
        return redirect(url_for(login_manager.login_view))

    if current_user.role == "admin":
        return redirect(url_for("admin.dashboard"))

    if current_user.role == "guard":
        return redirect(url_for("guard.dashboard"))

    return redirect(url_for(login_manager.login_view))


# --------------------------------------------------
# Error Handlers
# --------------------------------------------------

@app.errorhandler(404)
def page_not_found(error):
    """Handle requests for nonexistent pages."""
    return render_template("404.html"), 404


@app.errorhandler(500)
def internal_server_error(error):
    """Handle unexpected internal server errors."""
    db.session.rollback()
    return render_template("500.html"), 500


# --------------------------------------------------
# Application Entry Point
# --------------------------------------------------

if __name__ == "__main__":
    debug_mode = os.getenv("FLASK_DEBUG", "false").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    app.run(
        host="127.0.0.1",
        port=5000,
        debug=debug_mode,
    )