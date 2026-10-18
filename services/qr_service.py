"""
QR code generation, parsing, decoding, and deletion for GateKeeper AI.
"""

from __future__ import annotations

import re
import secrets
import string
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import qrcode
from qrcode.constants import ERROR_CORRECT_M

try:
    from flask import current_app, has_app_context
except ImportError:
    current_app = None

    def has_app_context() -> bool:
        return False


QR_PREFIX = "GKAI1:"
TOKEN_LENGTH = 43
MAX_PAYLOAD_LENGTH = 128
MAX_IMAGE_DIMENSION = 20_000
MAX_IMAGE_PIXELS = 100_000_000

_SAFE_FILENAME_PATTERN = re.compile(r"[^A-Za-z0-9_-]+")
_VALID_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}$")
_VALID_PASS_NUMBER_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,100}$")


def generate_qr_token() -> str:
    """
    Generate a cryptographically unpredictable QR authorization token.

    Returns:
        A URL-safe token generated using Python's secrets module.
    """
    return secrets.token_urlsafe(32)


def build_qr_payload(token: str) -> str:
    """
    Validate a token and construct its versioned QR payload.

    Args:
        token: The authorization token stored by the pass service.

    Returns:
        A payload in the format GKAI1:<token>.

    Raises:
        TypeError: If token is not a string.
        ValueError: If token is malformed.
    """
    if not isinstance(token, str):
        raise TypeError("QR token must be a string.")

    if not _VALID_TOKEN_PATTERN.fullmatch(token):
        raise ValueError("Invalid QR token format.")

    return f"{QR_PREFIX}{token}"


def parse_qr_payload(payload: str) -> dict[str, Any]:
    """
    Validate a decoded QR payload without performing authorization.

    Args:
        payload: The decoded QR payload.

    Returns:
        A dictionary containing success, token, and message.
    """
    failure = {
        "success": False,
        "token": None,
        "message": "Invalid QR payload.",
    }

    if not isinstance(payload, str):
        failure["message"] = "QR payload must be a string."
        return failure

    if not payload:
        failure["message"] = "QR payload is empty."
        return failure

    if len(payload) > MAX_PAYLOAD_LENGTH:
        failure["message"] = "QR payload exceeds the maximum allowed length."
        return failure

    if not payload.startswith(QR_PREFIX):
        failure["message"] = "Unsupported QR payload version or prefix."
        return failure

    token = payload[len(QR_PREFIX):]

    if not _VALID_TOKEN_PATTERN.fullmatch(token):
        failure["message"] = "Malformed QR authorization token."
        return failure

    return {
        "success": True,
        "token": token,
        "message": "Valid QR format",
    }


def _get_default_output_dir() -> Path:
    """
    Resolve the configured QR directory or a project-root fallback.

    The Flask configuration is used only when an application context exists.
    Relative configured paths are resolved against the current working
    directory, consistent with typical Flask configuration conventions.
    """
    configured_dir: Any = None

    if has_app_context() and current_app is not None:
        configured_dir = current_app.config.get("QR_CODE_FOLDER")

    if configured_dir:
        return Path(configured_dir).expanduser().resolve()

    # services/qr_service.py -> project root
    project_root = Path(__file__).resolve().parent.parent
    return (project_root / "qr_codes").resolve()


def _resolve_output_dir(output_dir: str | Path | None) -> Path:
    """Resolve and validate the directory used for QR image files."""
    if output_dir is None:
        return _get_default_output_dir()

    if not isinstance(output_dir, (str, Path)):
        raise TypeError("output_dir must be a string, Path, or None.")

    if not str(output_dir).strip():
        raise ValueError("output_dir cannot be empty.")

    return Path(output_dir).expanduser().resolve()


def _safe_filename(pass_number: str) -> str:
    """
    Convert a pass number into a safe, deterministic PNG filename.

    Path separators, traversal components, and unsupported characters cannot
    become part of the resulting filename.
    """
    if not isinstance(pass_number, str):
        raise TypeError("pass_number must be a string.")

    if not pass_number or len(pass_number) > 200:
        raise ValueError("pass_number must contain between 1 and 200 characters.")

    safe_name = _SAFE_FILENAME_PATTERN.sub("_", pass_number).strip("_-")

    if not safe_name or safe_name in {".", ".."}:
        raise ValueError("pass_number does not contain a usable filename.")

    # Keep generated filenames bounded and portable.
    safe_name = safe_name[:100]
    return f"{safe_name}.png"


def _is_within_directory(file_path: Path, directory: Path) -> bool:
    """Return whether a resolved file path is inside the resolved directory."""
    try:
        file_path.relative_to(directory)
        return True
    except ValueError:
        return False


def generate_qr_code(
    pass_number: str,
    token: str,
    output_dir: str | Path | None = None,
) -> dict[str, Any]:
    """
    Generate and save a QR code containing only the versioned token payload.

    Args:
        pass_number: Pass identifier used to derive the PNG filename.
        token: Cryptographically unpredictable token stored by pass_service.
        output_dir: Optional destination directory.

    Returns:
        A dictionary containing success, file_path, payload, and message.

    Notes:
        This function generates a QR image only. It does not create or
        authorize a pass, access the database, or validate pass status.
    """
    result: dict[str, Any] = {
        "success": False,
        "file_path": None,
        "payload": None,
        "message": "QR code generation failed.",
    }

    try:
        payload = build_qr_payload(token)
        filename = _safe_filename(pass_number)
        directory = _resolve_output_dir(output_dir)
        file_path = (directory / filename).resolve()

        if not _is_within_directory(file_path, directory):
            result["message"] = "Generated file path is outside the QR directory."
            return result

        directory.mkdir(parents=True, exist_ok=True)

        qr = qrcode.QRCode(
            version=None,
            error_correction=ERROR_CORRECT_M,
            box_size=10,
            border=4,
        )
        qr.add_data(payload)
        qr.make(fit=True)

        image = qr.make_image(
            fill_color="black",
            back_color="white",
        ).convert("RGB")

        image.save(file_path, format="PNG")

        result.update(
            {
                "success": True,
                "file_path": str(file_path),
                "payload": payload,
                "message": "QR code generated successfully.",
            }
        )
        return result

    except (TypeError, ValueError) as exc:
        result["message"] = str(exc)
        return result
    except (OSError, PermissionError) as exc:
        result["message"] = f"Unable to write QR image: {exc}"
        return result
    except Exception:
        result["message"] = "An unexpected error occurred while generating the QR code."
        return result


def parse_qr_payload_result(payload: str) -> dict[str, Any]:
    """
    Compatibility helper returning the standard payload parsing result.

    Prefer parse_qr_payload() for new integrations.
    """
    return parse_qr_payload(payload)


def decode_qr_image(image: np.ndarray) -> dict[str, Any]:
    """
    Decode a QR code from an OpenCV NumPy image and validate its payload.

    Args:
        image: A non-empty OpenCV image represented as a NumPy array.

    Returns:
        A dictionary containing success, token, and message.

    This function never grants access. Database verification and pass
    validity checks must be performed separately by the verification service.
    """
    failure: dict[str, Any] = {
        "success": False,
        "token": None,
        "message": "QR code could not be decoded.",
    }

    if not isinstance(image, np.ndarray):
        failure["message"] = "Image must be a NumPy array."
        return failure

    if image.size == 0:
        failure["message"] = "Image is empty."
        return failure

    if image.ndim not in (2, 3):
        failure["message"] = "Image must be grayscale or a color image."
        return failure

    if image.ndim == 3 and image.shape[2] not in (3, 4):
        failure["message"] = "Color image must have 3 or 4 channels."
        return failure

    height, width = image.shape[:2]

    if height <= 0 or width <= 0:
        failure["message"] = "Image dimensions are invalid."
        return failure

    if (
        height > MAX_IMAGE_DIMENSION
        or width > MAX_IMAGE_DIMENSION
        or height * width > MAX_IMAGE_PIXELS
    ):
        failure["message"] = "Image dimensions exceed the allowed limit."
        return failure

    if image.dtype != np.uint8:
        failure["message"] = "Image must use the uint8 data type."
        return failure

    try:
        detector = cv2.QRCodeDetector()
        decoded_text, points, _ = detector.detectAndDecode(image)

        if points is None or not decoded_text:
            failure["message"] = "No readable QR code was found in the image."
            return failure

        parsed = parse_qr_payload(decoded_text)

        if not parsed["success"]:
            return parsed

        return {
            "success": True,
            "token": parsed["token"],
            "message": "QR code decoded successfully.",
        }

    except cv2.error:
        failure["message"] = "OpenCV failed to decode the QR image."
        return failure
    except Exception:
        failure["message"] = "An unexpected error occurred while decoding the QR image."
        return failure


def delete_qr_code(
    pass_number: str,
    output_dir: str | Path | None = None,
) -> bool:
    """
    Safely delete a generated QR PNG if it exists.

    Args:
        pass_number: Pass identifier used to derive the PNG filename.
        output_dir: Optional directory containing generated QR images.

    Returns:
        True if the file was deleted; False if it was missing or deletion
        failed.
    """
    try:
        filename = _safe_filename(pass_number)
        directory = _resolve_output_dir(output_dir)
        file_path = (directory / filename).resolve()

        if not _is_within_directory(file_path, directory):
            return False

        if not file_path.is_file():
            return False

        file_path.unlink()
        return True

    except (OSError, PermissionError, TypeError, ValueError):
        return False
    except Exception:
        return False