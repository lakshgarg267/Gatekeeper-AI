import os
from pathlib import Path

from flask import Flask, redirect, render_template
from flask_login import LoginManager, current_user
from werkzeug.security import generate_password_hash

from config import Config
from database.database import db
from database.models import User
from routes.auth import auth
from utils.helpers import ensure_directory


# --------------------------------------------------
# Application Configuration
# --------------------------------------------------

app = Flask(__name__)
app.config.from_object(Config)

# Initialize the existing SQLAlchemy instance.
db.init_app(app)

# Initialize Flask-Login.
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = "auth.login"


# --------------------------------------------------
# User Loader
# --------------------------------------------------

@login_manager.user_loader
def load_user(user_id):
    """Load an authenticated user by their database ID."""
    try:
        return db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None


# --------------------------------------------------
# Blueprint Registration
# --------------------------------------------------

# Authentication is the only existing blueprint required here.
app.register_blueprint(auth)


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

DEFAULT_ADMIN = {
    "name": "System Administrator",
    "email": "admin@gatekeeper.ai",
    "password": "admin123",
    "role": "admin",
}


def create_default_admin():
    """Create the default administrator if the account does not exist."""
    admin = db.session.query(User).filter_by(
        email=DEFAULT_ADMIN["email"]
    ).first()

    if admin is not None:
        return

    admin = User(
        name=DEFAULT_ADMIN["name"],
        email=DEFAULT_ADMIN["email"],
        password_hash=generate_password_hash(
            DEFAULT_ADMIN["password"]
        ),
        role=DEFAULT_ADMIN["role"],
    )

    db.session.add(admin)

    try:
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


with app.app_context():
    db.create_all()
    create_default_admin()


# --------------------------------------------------
# Home Route
# --------------------------------------------------

@app.route("/")
def home():
    """Redirect users to login or their role-specific dashboard."""
    if not current_user.is_authenticated:
        return redirect(login_manager.login_view)

    if current_user.role == "admin":
        return redirect("/admin/dashboard")

    if current_user.role == "guard":
        return redirect("/guard/dashboard")

    return redirect(login_manager.login_view)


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