"""
GateKeeper AI
Centralized Project Constants

Reusable constants for authentication, vehicle management,
gate passes, entry/exit logs, verification, and security alerts.
"""

# User roles
USER_ROLES = [
    "admin",
    "guard",
]

# Vehicle statuses
VEHICLE_STATUSES = [
    "active",
    "inactive",
    "blacklisted",
]

# Digital gate pass statuses
PASS_STATUSES = [
    "active",
    "expired",
    "revoked",
    "used",
]

# Gate entry/exit actions
LOG_ACTIONS = [
    "ENTRY",
    "EXIT",
]

# Verification methods
VERIFICATION_METHODS = [
    "QR",
    "MANUAL",
    "ANPR",
]

# Security alert types
ALERT_TYPES = [
    "BLACKLISTED_VEHICLE",
    "UNKNOWN_VEHICLE",
    "EXPIRED_PASS",
    "INVALID_QR",
    "SYSTEM",
]