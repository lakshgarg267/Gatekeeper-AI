import os
from pathlib import Path

from dotenv import load_dotenv

# Define the project root directory.
BASE_DIR = Path(__file__).resolve().parent

# Load environment variables from the project root .env file.
load_dotenv(BASE_DIR / ".env")


class Config:
    """Central configuration for the GateKeeper AI Flask application."""

    # Flask security configuration
    SECRET_KEY = os.getenv(
        "SECRET_KEY",
        "dev-secret-key-change-before-production"
    )

    # Project root
    PROJECT_ROOT = BASE_DIR

    # Database configuration
    DATABASE_DIR = PROJECT_ROOT / "database"
    DATABASE_PATH = DATABASE_DIR / "gatekeeper.db"

    SQLALCHEMY_DATABASE_URI = (
        os.getenv("SQLALCHEMY_DATABASE_URI")
        or os.getenv("DATABASE_URL")
        or f"sqlite:///{DATABASE_PATH.as_posix()}"
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Upload configuration
    UPLOAD_FOLDER = PROJECT_ROOT / "uploads"
    VISITOR_UPLOAD_FOLDER = UPLOAD_FOLDER / "visitors"
    VEHICLE_UPLOAD_FOLDER = UPLOAD_FOLDER / "vehicles"
    DOCUMENT_UPLOAD_FOLDER = UPLOAD_FOLDER / "documents"

    MAX_CONTENT_LENGTH = 16 * 1024 * 1024  # 16 MB

    ALLOWED_IMAGE_EXTENSIONS = {
        "png",
        "jpg",
        "jpeg",
        "webp",
    }

    # QR code configuration
    QR_CODE_FOLDER = PROJECT_ROOT / "qr_codes"

    # Report configuration
    REPORT_FOLDER = PROJECT_ROOT / "reports" / "generated"

    # Reusable path configuration
    REPORTS_DIR = PROJECT_ROOT / "reports"
    STATIC_DIR = PROJECT_ROOT / "static"
    TEMPLATES_DIR = PROJECT_ROOT / "templates"
    LOG_FOLDER = PROJECT_ROOT / "logs"

    # Environment configuration
    ENV = os.getenv("FLASK_ENV", "development")
    DEBUG = os.getenv("FLASK_DEBUG", "0").lower() in {
        "1",
        "true",
        "yes",
    }