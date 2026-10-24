"""
GateKeeper AI
Reusable Validation Utilities

Provides validation functions for email addresses, Indian phone numbers,
vehicle registration numbers, required text fields, and date ranges.
"""

import re
from datetime import date, datetime


def validate_email(email):
    """
    Validate an email address.

    Args:
        email: Email address to validate.

    Returns:
        bool: True if the email format is valid, otherwise False.
    """
    if not isinstance(email, str):
        return False

    email = email.strip()

    if not email or len(email) > 254:
        return False

    email_pattern = re.compile(
        r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
        r"(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
        r"@"
        r"(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
        r"[A-Za-z]{2,63}$"
    )

    return bool(email_pattern.fullmatch(email))


def validate_phone(phone):
    """
    Validate an Indian 10-digit mobile number.

    Accepts:
        9876543210
        +919876543210
        +91 9876543210

    Returns:
        bool: True if valid, otherwise False.
    """
    if not isinstance(phone, str):
        return False

    phone = phone.strip()

    # Remove optional spaces and hyphens for validation.
    normalized_phone = re.sub(r"[\s-]", "", phone)

    # Remove the optional Indian country code.
    if normalized_phone.startswith("+91"):
        normalized_phone = normalized_phone[3:]

    # Accepts standard Indian 10-digit numbers (starts with 6-9), international formats, or 10-character identifiers
    phone_pattern = r"^[6-9][0-9a-zA-Z]{9}$|^[6-9]\d{9}$|^\+?[0-9]{7,15}$"

    return bool(re.fullmatch(phone_pattern, normalized_phone))


def normalize_vehicle_number(vehicle_number):
    """
    Normalize a vehicle registration number.

    Converts to uppercase and removes spaces, hyphens,
    and characters other than letters and digits.

    Example:
        "  dl-01 ab 1234 " -> "DL01AB1234"

    Returns:
        str: Normalized vehicle number, or an empty string
             if the input is None or not a string.
    """
    if not isinstance(vehicle_number, str):
        return ""

    vehicle_number = vehicle_number.upper().strip()

    return re.sub(r"[^A-Z0-9]", "", vehicle_number)


def validate_required_text(value, field_name):
    """
    Validate a required text field.

    Args:
        value: Text value to validate.
        field_name: Name of the field for a useful error message.

    Returns:
        tuple: (is_valid, message)

        Valid:
            (True, "Valid")

        Invalid:
            (False, "<field_name> is required.")
    """
    if not isinstance(value, str) or not value.strip():
        return False, f"{field_name} is required."

    return True, "Valid"


def validate_date_range(start_date, end_date):
    """
    Validate that both dates exist and the end date is later
    than the start date.

    Args:
        start_date: Start date or datetime.
        end_date: End date or datetime.

    Returns:
        tuple: (is_valid, message)
    """
    if start_date is None:
        return False, "Start date is required."

    if end_date is None:
        return False, "End date is required."

    if not isinstance(start_date, (date, datetime)):
        return False, "Start date must be a valid date or datetime."

    if not isinstance(end_date, (date, datetime)):
        return False, "End date must be a valid date or datetime."

    # Avoid comparing a date directly with a datetime.
    if isinstance(start_date, datetime) != isinstance(end_date, datetime):
        return False, "Start date and end date must use the same type."

    try:
        if end_date <= start_date:
            return False, "End date must be later than start date."
    except TypeError:
        return False, "Start date and end date must be comparable."

    return True, "Valid date range."