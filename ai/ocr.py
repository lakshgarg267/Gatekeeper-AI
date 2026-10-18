
"""
ai/ocr.py

Reusable vehicle number plate OCR service for GateKeeper AI.

Dependencies:
    pip install easyocr opencv-python numpy

Features:
- Lazy initialization of EasyOCR Reader.
- English character and digit recognition.
- OpenCV image preprocessing.
- Vehicle plate text normalization.
- Conservative OCR correction for common character errors.
- Structured OCR results with confidence and raw detections.
- Graceful handling of invalid images and OCR failures.
- No database, Flask, or blacklist dependencies.
"""

import logging
import re
import threading
from typing import Any, Dict, List, Optional

import cv2
import easyocr
import numpy as np


logger = logging.getLogger(__name__)


class PlateOCR:
    """Recognize and normalize text from vehicle number plate images."""

    def __init__(
        self,
        languages: Optional[List[str]] = None,
        gpu: bool = False,
        min_confidence: float = 0.0,
        preprocess: bool = True,
        allowlist: Optional[str] = None,
    ) -> None:
        """
        Configure OCR without initializing the EasyOCR reader.

        Args:
            languages: EasyOCR language list; defaults to English.
            gpu: Enable GPU inference when supported and configured.
            min_confidence: Minimum confidence for including a detection.
            preprocess: Enable image preprocessing.
            allowlist: Optional OCR character allowlist.
        """
        if not 0.0 <= min_confidence <= 1.0:
            raise ValueError("min_confidence must be between 0.0 and 1.0.")

        self.languages = list(languages or ["en"])
        self.gpu = gpu
        self.min_confidence = min_confidence
        self.preprocess = preprocess
        self.allowlist = allowlist or "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"

        self._reader = None
        self._reader_lock = threading.Lock()
        self._ocr_lock = threading.Lock()
        self._last_error: Optional[str] = None

    @property
    def last_error(self) -> Optional[str]:
        """Return the most recent OCR error."""
        return self._last_error

    def _get_reader(self):
        """Initialize and cache the EasyOCR reader on first use."""
        if self._reader is not None:
            return self._reader

        with self._reader_lock:
            if self._reader is None:
                self._reader = easyocr.Reader(
                    self.languages,
                    gpu=self.gpu,
                )

        return self._reader

    @staticmethod
    def normalize_text(text: Any) -> str:
        """
        Normalize OCR text to uppercase alphanumeric characters.

        Removes whitespace and punctuation without guessing characters.
        """
        if not isinstance(text, str):
            return ""

        text = text.upper()
        return re.sub(r"[^A-Z0-9]", "", text)

    @staticmethod
    def normalize_vehicle_number(text: Any) -> str:
        """
        Normalize a vehicle registration string.

        Removes spaces and separators while retaining letters and digits.
        Does not blindly replace letters with numbers or vice versa.
        """
        return PlateOCR.normalize_text(text)

    @staticmethod
    def _correct_plate_segment(segment: str, expected: str) -> str:
        """
        Apply conservative OCR corrections to a known plate segment.

        expected:
            'letters' - positions expected to contain alphabetic characters.
            'digits'  - positions expected to contain digits.

        Corrections are limited to common OCR confusions.
        """
        if expected == "letters":
            corrections = {
                "0": "O",
                "1": "I",
                "2": "Z",
                "5": "S",
                "8": "B",
            }
            return "".join(corrections.get(char, char) for char in segment)

        if expected == "digits":
            corrections = {
                "O": "0",
                "D": "0",
                "Q": "0",
                "I": "1",
                "L": "1",
                "Z": "2",
                "S": "5",
                "B": "8",
                "G": "6",
            }
            return "".join(corrections.get(char, char) for char in segment)

        return segment

    @staticmethod
    def correct_indian_plate(text: Any) -> str:
        """
        Attempt conservative correction for common Indian registration formats.

        Typical format:
            SS DD XX DDDD
            SS DD XXX DDDD

        SS   = state/territory code
        DD   = registering authority code
        XX/X = alphabetic series
        DDDD = registration number

        Returns normalized text unchanged when the structure is uncertain.
        This helper does not validate registration numbers against official
        government records.
        """
        normalized = PlateOCR.normalize_text(text)

        # Only apply corrections when the overall length and segment
        # boundaries resemble a conventional Indian registration number.
        if len(normalized) not in (9, 10):
            return normalized

        if not normalized[:2].isalnum():
            return normalized

        if not normalized[2:4].isalnum():
            return normalized

        if not normalized[-4:].isalnum():
            return normalized

        state = PlateOCR._correct_plate_segment(
            normalized[:2], "letters"
        )
        district = PlateOCR._correct_plate_segment(
            normalized[2:4], "digits"
        )

        series_length = len(normalized) - 8
        series = PlateOCR._correct_plate_segment(
            normalized[4 : 4 + series_length], "letters"
        )
        registration = PlateOCR._correct_plate_segment(
            normalized[-4:], "digits"
        )

        corrected = state + district + series + registration

        # Only accept the correction when the resulting segments match
        # the expected conventional pattern.
        if re.fullmatch(r"[A-Z]{2}\d{2}[A-Z]{1,2}\d{4}", corrected):
            return corrected

        return normalized

    @staticmethod
    def _validate_image(image: Any) -> bool:
        """Check whether the supplied object is a usable OpenCV image."""
        if not isinstance(image, np.ndarray):
            return False

        if image.size == 0 or image.ndim not in (2, 3):
            return False

        if image.ndim == 3 and image.shape[2] not in (1, 3, 4):
            return False

        return image.dtype == np.uint8

    def _preprocess_image(self, image: np.ndarray) -> np.ndarray:
        """
        Prepare a plate image for OCR.

        Applies grayscale conversion, upscaling for small images,
        contrast enhancement, and adaptive thresholding when useful.
        """
        if image.ndim == 2:
            gray = image.copy()
        elif image.shape[2] == 4:
            gray = cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)
        elif image.shape[2] == 1:
            gray = image[:, :, 0].copy()
        else:
            gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

        height, width = gray.shape[:2]

        if height < 80 or width < 160:
            scale = max(
                1.0,
                min(3.0, 160.0 / max(width, 1), 80.0 / max(height, 1)),
            )
            if scale > 1.0:
                gray = cv2.resize(
                    gray,
                    None,
                    fx=scale,
                    fy=scale,
                    interpolation=cv2.INTER_CUBIC,
                )

        # Improve local contrast for uneven lighting.
        clahe = cv2.createCLAHE(
            clipLimit=2.0,
            tileGridSize=(8, 8),
        )
        enhanced = clahe.apply(gray)

        # Keep a grayscale version rather than forcing thresholding,
        # which can destroy details on reflective plates.
        return cv2.cvtColor(enhanced, cv2.COLOR_GRAY2RGB)

    @staticmethod
    def _empty_result(error: Optional[str] = None) -> Dict[str, Any]:
        """Return a consistent safe result when OCR cannot produce text."""
        return {
            "success": False,
            "detected_text": "",
            "normalized_text": "",
            "vehicle_number": "",
            "confidence": 0.0,
            "raw_results": [],
            "error": error,
        }

    def read_plate(self, image: Any) -> Dict[str, Any]:
        """
        Read vehicle number plate text from an OpenCV image.

        Args:
            image: OpenCV image as a NumPy array (BGR, grayscale, or BGRA).

        Returns:
            A dictionary containing:
                success: Whether usable text was detected.
                detected_text: Combined text from accepted OCR detections.
                normalized_text: Uppercase alphanumeric text.
                vehicle_number: Conservatively normalized plate candidate.
                confidence: Mean confidence of accepted detections.
                raw_results: Original EasyOCR detection records.
                error: Error message or None.
        """
        self._last_error = None

        if not self._validate_image(image):
            self._last_error = "Invalid image: expected a non-empty uint8 NumPy array."
            return self._empty_result(self._last_error)

        try:
            if self.preprocess:
                ocr_image = self._preprocess_image(image)
            else:
                if image.ndim == 2:
                    ocr_image = cv2.cvtColor(image, cv2.COLOR_GRAY2RGB)
                elif image.shape[2] == 4:
                    ocr_image = cv2.cvtColor(image, cv2.COLOR_BGRA2RGB)
                elif image.shape[2] == 1:
                    ocr_image = cv2.cvtColor(
                        image[:, :, 0], cv2.COLOR_GRAY2RGB
                    )
                else:
                    ocr_image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)

            reader = self._get_reader()

            with self._ocr_lock:
                raw_results = reader.readtext(
                    ocr_image,
                    detail=1,
                    paragraph=False,
                    allowlist=self.allowlist,
                )

            accepted_results = []
            text_parts = []
            confidences = []

            for result in raw_results or []:
                if not isinstance(result, (list, tuple)) or len(result) < 3:
                    continue

                raw_text = result[1]
                try:
                    confidence = float(result[2])
                except (TypeError, ValueError):
                    continue

                if not isinstance(raw_text, str):
                    continue

                if not np.isfinite(confidence):
                    continue

                if confidence < self.min_confidence:
                    continue

                normalized = self.normalize_text(raw_text)

                if not normalized:
                    continue

                accepted_results.append(
                    {
                        "text": raw_text,
                        "normalized_text": normalized,
                        "confidence": confidence,
                        "bbox": result[0],
                    }
                )

                text_parts.append(normalized)
                confidences.append(confidence)

            if not text_parts:
                self._last_error = None
                return {
                    "success": False,
                    "detected_text": "",
                    "normalized_text": "",
                    "vehicle_number": "",
                    "confidence": 0.0,
                    "raw_results": raw_results or [],
                    "error": None,
                }

            detected_text = " ".join(text_parts)
            normalized_text = self.normalize_text(detected_text)
            vehicle_number = self.correct_indian_plate(normalized_text)
            mean_confidence = float(np.mean(confidences))

            return {
                "success": True,
                "detected_text": detected_text,
                "normalized_text": normalized_text,
                "vehicle_number": vehicle_number,
                "confidence": mean_confidence,
                "raw_results": raw_results or [],
                "error": None,
            }

        except Exception as exc:
            self._last_error = f"OCR processing failed: {exc}"
            logger.exception("PlateOCR failed to process an image.")
            return self._empty_result(self._last_error)

    def read_text(self, image: Any) -> Dict[str, Any]:
        """Alias for read_plate() for compatibility with generic OCR callers."""
        return self.read_plate(image)
