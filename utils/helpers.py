"""
GateKeeper AI
Reusable Helper Utilities

Provides common helper functions for datetime handling, safe filenames,
directory creation, datetime formatting, and vehicle number sanitization.
"""

import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path

from werkzeug.utils import secure_filename


def get_current_datetime():
    """
    Return the current UTC datetime.

    Returns:
        datetime: Timezone-aware UTC datetime suitable for consistent
        timestamp handling throughout the application.
    """
    return datetime.now(timezone.utc)


def generate_safe_filename(filename):
    """
    Generate a secure filename for uploaded files.

    Uses Werkzeug's secure_filename to remove unsafe characters and
    path components. Adds a unique timestamp and identifier to reduce
    filename collisions.

    Args:
        filename (str): Original uploaded filename.

    Returns:
        str: Sanitized unique filename, or an empty string if invalid.
    """
    if not isinstance(filename, str) or not filename.strip():
        return ""

    original_name = Path(filename.replace("\\", "/")).name
    safe_name = secure_filename(original_name)

    if not safe_name or safe_name in {".", ".."}:
        return ""

    # Keep the extension separate and sanitize the filename stem.
    path = Path(safe_name)
    stem = path.stem[:100]
    extension = path.suffix.lower()[:15]

    if not stem:
        stem = "upload"

    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")

    # Unique identifier helps prevent collisions between uploads.
    import uuid

    unique_id = uuid.uuid4().hex[:8]

    return f"{stem}_{timestamp}_{unique_id}{extension}"


def ensure_directory(path):
    """
    Create a directory if it does not already exist.

    Args:
        path (str | pathlib.Path): Directory path.

    Returns:
        pathlib.Path: The resolved directory path.

    Raises:
        ValueError: If the path is empty or invalid.
        OSError: If the directory cannot be created.
    """
    if path is None or not str(path).strip():
        raise ValueError("Directory path cannot be empty.")

    directory = Path(path)
    directory.mkdir(parents=True, exist_ok=True)

    return directory.resolve()


def format_datetime(value):
    """
    Format a datetime value for dashboard display.

    Args:
        value (datetime | None): Datetime to format.

    Returns:
        str: Human-readable datetime or 'N/A' if the value is missing
        or invalid.
    """
    if value is None:
        return "N/A"

    if not isinstance(value, datetime):
        return "N/A"

    # Convert timezone-aware values to local system time for display.
    if value.tzinfo is not None:
        value = value.astimezone()

    return value.strftime("%d %b %Y, %I:%M %p")


def sanitize_vehicle_number(value):
    """
    Normalize a vehicle registration number.

    Converts the input to uppercase and removes spaces, hyphens,
    punctuation, and other characters except ASCII letters and digits.

    Args:
        value (str): Vehicle registration number.

    Returns:
        str: Normalized vehicle number, or an empty string for invalid
        input.

    Example:
        ' dl-01 ab 1234 ' -> 'DL01AB1234'
    """
    if not isinstance(value, str):
        return ""

    normalized = unicodedata.normalize("NFKC", value)
    normalized = normalized.upper().strip()

    return re.sub(r"[^A-Z0-9]", "", normalized)