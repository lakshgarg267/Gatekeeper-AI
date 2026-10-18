
"""
ai/detection.py

Main vehicle number plate detection and ANPR pipeline for GateKeeper AI.

Pipeline:
    Camera Frame
        -> Number Plate Detection
        -> Plate Crop
        -> EasyOCR
        -> Vehicle Number Normalization
        -> Structured Result

Dependencies:
    pip install opencv-python numpy easyocr

Project modules:
    ai/camera.py       -> CameraManager
    ai/number_plate.py -> NumberPlateDetector
    ai/ocr.py          -> PlateOCR

This module performs computer vision only.
It does not access databases, check blacklists, create logs, or define
Flask routes.

Important:
    The OpenCV contour-based detector is a baseline. OCR confidence
    indicates recognition confidence, not proof of vehicle identity
    or authorization to enter.
"""

import logging
import threading
from typing import Any, Dict, Optional

import cv2
import numpy as np

from ai.camera import CameraManager
from ai.number_plate import NumberPlateDetector
from ai.ocr import PlateOCR


logger = logging.getLogger(__name__)


class VehicleDetectionPipeline:
    """Combine camera capture, number plate detection, and OCR."""

    def __init__(
        self,
        camera: Optional[CameraManager] = None,
        detector: Optional[NumberPlateDetector] = None,
        ocr: Optional[PlateOCR] = None,
        camera_source: Any = 0,
        camera_width: int = 1280,
        camera_height: int = 720,
        min_ocr_confidence: float = 0.0,
    ) -> None:
        """
        Initialize the pipeline without opening the camera or OCR reader.

        Args:
            camera: Optional preconfigured CameraManager.
            detector: Optional preconfigured NumberPlateDetector.
            ocr: Optional preconfigured PlateOCR.
            camera_source: Webcam index or IP/RTSP/HTTP camera URL.
            camera_width: Requested camera frame width.
            camera_height: Requested camera frame height.
            min_ocr_confidence: Minimum OCR confidence accepted as a result.
        """
        if not 0.0 <= min_ocr_confidence <= 1.0:
            raise ValueError(
                "min_ocr_confidence must be between 0.0 and 1.0."
            )

        self.camera = camera or CameraManager(
            source=camera_source,
            width=camera_width,
            height=camera_height,
        )

        self.ocr = ocr or PlateOCR(
            min_confidence=min_ocr_confidence,
        )

        # Keep detection independent from OCR. OCR is run on the selected
        # plate crop here so that the pipeline can combine both results.
        self.detector = detector or NumberPlateDetector()

        self.min_ocr_confidence = min_ocr_confidence
        self._lock = threading.RLock()

    @staticmethod
    def _validate_frame(frame: Any) -> bool:
        """Validate an OpenCV frame before processing."""
        if not isinstance(frame, np.ndarray):
            return False

        if frame.size == 0 or frame.dtype != np.uint8:
            return False

        if frame.ndim == 2:
            return True

        if frame.ndim == 3 and frame.shape[2] in (1, 3, 4):
            return True

        return False

    @staticmethod
    def _failure(
        message: str,
        error: Optional[str] = None,
        bbox: Optional[Dict[str, int]] = None,
        detection: Optional[Dict[str, Any]] = None,
        ocr_result: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Build a consistent failure response."""
        return {
            "success": False,
            "vehicle_number": None,
            "detected_text": "",
            "confidence": 0.0,
            "bbox": bbox,
            "message": message,
            "error": error,
            "detection": detection,
            "ocr_result": ocr_result,
        }

    @staticmethod
    def _format_bbox(bbox: Any) -> Optional[Dict[str, int]]:
        """Convert (x, y, width, height) into a named dictionary."""
        if (
            not isinstance(bbox, (tuple, list))
            or len(bbox) != 4
        ):
            return None

        try:
            x, y, width, height = map(int, bbox)
        except (TypeError, ValueError, OverflowError):
            return None

        if width <= 0 or height <= 0:
            return None

        return {
            "x": x,
            "y": y,
            "width": width,
            "height": height,
        }

    def process_frame(self, frame: Any) -> Dict[str, Any]:
        """
        Run the ANPR pipeline on a single OpenCV frame.

        Args:
            frame: BGR, grayscale, or BGRA NumPy image.

        Returns:
            Structured result containing success, vehicle_number,
            detected_text, confidence, bbox, message, and supporting
            detection/OCR information.

        Failure to detect a plate or obtain usable OCR text returns
        success=False. No vehicle number is fabricated.
        """
        if not self._validate_frame(frame):
            return self._failure(
                "Invalid image frame",
                error="Expected a non-empty uint8 OpenCV image.",
            )

        with self._lock:
            try:
                detection_result = self.detector.detect(frame)

            except Exception as exc:
                logger.exception("Number plate detection raised an exception.")
                return self._failure(
                    "Number plate detection failed",
                    error=str(exc),
                )

            if not isinstance(detection_result, dict):
                return self._failure(
                    "Number plate detector returned an invalid result",
                )

            if not detection_result.get("success"):
                return self._failure(
                    "Number plate not detected",
                    error=detection_result.get("error"),
                    detection=detection_result,
                )

            bbox = self._format_bbox(detection_result.get("bbox"))
            plate_crop = detection_result.get("crop")

            if bbox is None:
                return self._failure(
                    "Invalid number plate bounding box",
                    detection=detection_result,
                )

            if not self._validate_frame(plate_crop):
                return self._failure(
                    "Number plate crop is invalid",
                    bbox=bbox,
                    detection=detection_result,
                )

            try:
                ocr_result = self.ocr.read_plate(plate_crop)

            except Exception as exc:
                logger.exception("Plate OCR raised an exception.")
                return self._failure(
                    "OCR processing failed",
                    error=str(exc),
                    bbox=bbox,
                    detection=detection_result,
                )

            if not isinstance(ocr_result, dict):
                return self._failure(
                    "OCR returned an invalid result",
                    bbox=bbox,
                    detection=detection_result,
                )

            # Prefer the OCR module's vehicle_number field, falling back
            # to normalization of its detected text if necessary.
            vehicle_number = ocr_result.get("vehicle_number")

            if not isinstance(vehicle_number, str) or not vehicle_number:
                detected_text = ocr_result.get("detected_text", "")
                vehicle_number = self.ocr.normalize_vehicle_number(
                    detected_text
                )

            vehicle_number = self.ocr.normalize_vehicle_number(
                vehicle_number
            )

            try:
                confidence = float(ocr_result.get("confidence", 0.0))

                if not np.isfinite(confidence):
                    confidence = 0.0

                confidence = float(np.clip(confidence, 0.0, 1.0))

            except (TypeError, ValueError, OverflowError):
                confidence = 0.0

            if (
                not ocr_result.get("success")
                or not vehicle_number
                or confidence < self.min_ocr_confidence
            ):
                return self._failure(
                    "Number plate detected, but readable text was not confirmed",
                    error=ocr_result.get("error"),
                    bbox=bbox,
                    detection=detection_result,
                    ocr_result=ocr_result,
                )

            return {
                "success": True,
                "vehicle_number": vehicle_number,
                "detected_text": ocr_result.get(
                    "detected_text", vehicle_number
                ),
                "confidence": confidence,
                "bbox": bbox,
                "message": "Vehicle number detected",
                "error": None,
                "detection": detection_result,
                "ocr_result": ocr_result,
            }

    def detect_vehicle_number(self, frame: Any) -> Dict[str, Any]:
        """Convenience alias for process_frame()."""
        return self.process_frame(frame)

    def draw_results(
        self,
        frame: Any,
        result: Optional[Dict[str, Any]] = None,
        draw_all_candidates: bool = False,
    ) -> Optional[np.ndarray]:
        """
        Draw detected plate boxes and recognized text on a copy of a frame.

        Args:
            frame: Original OpenCV image.
            result: Existing process_frame() result. If omitted, the
                pipeline processes the frame first.
            draw_all_candidates: Draw all detected candidate boxes.

        Returns:
            Annotated image copy, or None for an invalid frame.
        """
        if not self._validate_frame(frame):
            return None

        with self._lock:
            try:
                if result is None:
                    result = self.process_frame(frame)

                output = frame.copy()
                detection_result = result.get("detection") or {}

                # Reuse the detector's drawing implementation when possible.
                if hasattr(self.detector, "draw_detections"):
                    annotated = self.detector.draw_detections(
                        output,
                        result=detection_result,
                        show_all=draw_all_candidates,
                    )

                    if annotated is not None:
                        output = annotated

                bbox = self._format_bbox(result.get("bbox"))

                if bbox is not None and not detection_result.get("success"):
                    x = bbox["x"]
                    y = bbox["y"]
                    width = bbox["width"]
                    height = bbox["height"]

                    cv2.rectangle(
                        output,
                        (x, y),
                        (x + width, y + height),
                        (0, 255, 0),
                        2,
                    )

                if result.get("success"):
                    label = str(result.get("vehicle_number", ""))
                    color = (0, 255, 0)
                else:
                    label = result.get("message", "No plate detected")
                    color = (0, 0, 255)

                cv2.putText(
                    output,
                    label[:80],
                    (10, 30),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.7,
                    color,
                    2,
                    cv2.LINE_AA,
                )

                return output

            except Exception:
                logger.exception("Failed to draw ANPR results.")
                return frame.copy()

    def start_camera(self) -> bool:
        """Open the configured camera explicitly."""
        try:
            return bool(self.camera.start())
        except Exception:
            logger.exception("Failed to start camera.")
            return False

    def process_camera_frame(self) -> Dict[str, Any]:
        """
        Capture and process one frame from the configured camera.

        Returns a structured failure result if the camera is unavailable.
        """
        try:
            frame = self.camera.capture_frame()
        except Exception as exc:
            logger.exception("Camera frame capture failed.")
            return self._failure(
                "Camera frame capture failed",
                error=str(exc),
            )

        if frame is None:
            camera_error = getattr(self.camera, "last_error", None)

            return self._failure(
                "Camera unavailable or frame capture failed",
                error=camera_error,
            )

        return self.process_frame(frame)

    def release_camera(self) -> None:
        """Release camera resources safely."""
        try:
            self.camera.release()
        except Exception:
            logger.exception("Failed to release camera resources.")

    def __enter__(self) -> "VehicleDetectionPipeline":
        """Support context-manager usage without automatic camera startup."""
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        """Release camera resources when leaving the context."""
        self.release_camera()
