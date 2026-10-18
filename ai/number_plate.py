
"""
ai/number_plate.py

OpenCV-based number plate detection baseline for GateKeeper AI.

Pipeline:
    Vehicle Image -> Plate Detection -> Plate Crop -> OCR (optional)

Features:
- Grayscale conversion and contrast enhancement.
- Gaussian blur and edge detection.
- Morphological processing and contour analysis.
- Geometry-based candidate filtering.
- Candidate bounding boxes, crops, and heuristic scores.
- Optional bounding-box visualization.
- Safe handling of invalid images and detection failures.
- No external YOLO model required.
- Designed for future detector replacement or extension.

Dependencies:
    pip install opencv-python numpy easyocr

OCR integration:
    from ai.ocr import PlateOCR

Note:
    This is a heuristic baseline, not a production-grade ANPR system.
    Contour detection may produce false positives or miss plates in
    difficult lighting, perspective, or low-resolution conditions.
"""

import logging
import threading
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

from ai.ocr import PlateOCR


logger = logging.getLogger(__name__)

BBox = Tuple[int, int, int, int]


class NumberPlateDetector:
    """Detect likely vehicle number plate regions using OpenCV."""

    def __init__(
        self,
        min_width: int = 40,
        min_height: int = 12,
        min_aspect_ratio: float = 1.5,
        max_aspect_ratio: float = 7.0,
        min_area_ratio: float = 0.0003,
        max_area_ratio: float = 0.25,
        max_candidates: int = 10,
        padding_ratio: float = 0.04,
        enable_ocr: bool = False,
        ocr: Optional[PlateOCR] = None,
    ) -> None:
        """
        Configure the plate detector.

        Args:
            min_width: Minimum candidate width in pixels.
            min_height: Minimum candidate height in pixels.
            min_aspect_ratio: Minimum width-to-height ratio.
            max_aspect_ratio: Maximum width-to-height ratio.
            min_area_ratio: Minimum candidate area / image area.
            max_area_ratio: Maximum candidate area / image area.
            max_candidates: Maximum number of candidates returned.
            padding_ratio: Extra crop padding relative to candidate size.
            enable_ocr: Optionally use OCR to refine candidate ranking.
            ocr: Reusable PlateOCR instance, if supplied.

        OCR remains separate from the default detection pipeline.
        """
        if min_width <= 0 or min_height <= 0:
            raise ValueError("Minimum dimensions must be positive.")

        if min_aspect_ratio <= 0 or max_aspect_ratio < min_aspect_ratio:
            raise ValueError("Invalid aspect ratio limits.")

        if not 0 <= min_area_ratio < max_area_ratio <= 1:
            raise ValueError("Invalid area ratio limits.")

        if max_candidates <= 0:
            raise ValueError("max_candidates must be positive.")

        if padding_ratio < 0:
            raise ValueError("padding_ratio cannot be negative.")

        self.min_width = min_width
        self.min_height = min_height
        self.min_aspect_ratio = min_aspect_ratio
        self.max_aspect_ratio = max_aspect_ratio
        self.min_area_ratio = min_area_ratio
        self.max_area_ratio = max_area_ratio
        self.max_candidates = max_candidates
        self.padding_ratio = padding_ratio

        self.enable_ocr = enable_ocr
        self.ocr = ocr if ocr is not None else (
            PlateOCR() if enable_ocr else None
        )

        self._lock = threading.RLock()

    @staticmethod
    def _validate_image(image: Any) -> bool:
        """Check whether an input is a usable OpenCV image."""
        if not isinstance(image, np.ndarray):
            return False

        if image.size == 0 or image.dtype != np.uint8:
            return False

        if image.ndim == 2:
            return True

        if image.ndim == 3:
            return image.shape[2] in (1, 3, 4)

        return False

    @staticmethod
    def _to_grayscale(image: np.ndarray) -> np.ndarray:
        """Convert grayscale, BGR, BGRA, or single-channel images."""
        if image.ndim == 2:
            return image.copy()

        if image.shape[2] == 1:
            return image[:, :, 0].copy()

        if image.shape[2] == 4:
            return cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)

        return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

    @staticmethod
    def _empty_result() -> Dict[str, Any]:
        """Return a consistent result for invalid images or no detections."""
        return {
            "success": False,
            "bbox": None,
            "crop": None,
            "score": 0.0,
            "candidates": [],
            "error": None,
        }

    def _preprocess(self, image: np.ndarray) -> Dict[str, np.ndarray]:
        """
        Generate complementary edge maps for candidate detection.

        Combining Canny edges and adaptive thresholding can help with
        different plate backgrounds and lighting conditions.
        """
        gray = self._to_grayscale(image)

        # Improve local contrast without assuming a fixed resolution.
        clahe = cv2.createCLAHE(
            clipLimit=2.0,
            tileGridSize=(8, 8),
        )
        enhanced = clahe.apply(gray)

        blurred = cv2.GaussianBlur(
            enhanced,
            (5, 5),
            0,
        )

        # Derive thresholds from image intensity distribution.
        median = float(np.median(blurred))
        lower = int(max(0, 0.66 * median))
        upper = int(min(255, max(lower + 1, 1.33 * median)))

        edges = cv2.Canny(
            blurred,
            lower,
            upper,
        )

        # Connect nearby edges, such as the borders and character strokes.
        height, width = gray.shape[:2]
        kernel_width = max(3, min(15, width // 80 or 3))
        kernel_height = max(3, min(5, height // 120 or 3))

        kernel = cv2.getStructuringElement(
            cv2.MORPH_RECT,
            (kernel_width, kernel_height),
        )

        morphed_edges = cv2.morphologyEx(
            edges,
            cv2.MORPH_CLOSE,
            kernel,
            iterations=2,
        )

        # Adaptive thresholding supplies an alternative contour source.
        adaptive = cv2.adaptiveThreshold(
            blurred,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            31,
            9,
        )

        adaptive = cv2.morphologyEx(
            adaptive,
            cv2.MORPH_CLOSE,
            kernel,
            iterations=1,
        )

        return {
            "gray": gray,
            "enhanced": enhanced,
            "edges": edges,
            "morphed_edges": morphed_edges,
            "adaptive": adaptive,
        }

    def _find_contours(
        self,
        binary_image: np.ndarray,
    ) -> List[np.ndarray]:
        """Extract contours with compatibility across OpenCV versions."""
        contours, _ = cv2.findContours(
            binary_image,
            cv2.RETR_LIST,
            cv2.CHAIN_APPROX_SIMPLE,
        )
        return contours

    @staticmethod
    def _clip_bbox(
        x: int,
        y: int,
        width: int,
        height: int,
        image_width: int,
        image_height: int,
    ) -> BBox:
        """Clip a bounding box to the image boundaries."""
        x1 = max(0, x)
        y1 = max(0, y)
        x2 = min(image_width, x + width)
        y2 = min(image_height, y + height)

        return (
            x1,
            y1,
            max(0, x2 - x1),
            max(0, y2 - y1),
        )

    def _geometry_score(
        self,
        bbox: BBox,
        image_area: int,
        contour_area: float,
    ) -> float:
        """
        Compute a heuristic candidate score between 0 and 1.

        The score reflects geometric plausibility, contour fill, and area.
        It is not a calibrated probability of a real number plate.
        """
        _, _, width, height = bbox

        if width <= 0 or height <= 0 or image_area <= 0:
            return 0.0

        area = width * height
        aspect_ratio = width / float(height)
        area_ratio = area / float(image_area)

        if not (
            self.min_aspect_ratio
            <= aspect_ratio
            <= self.max_aspect_ratio
        ):
            return 0.0

        if not (
            self.min_area_ratio
            <= area_ratio
            <= self.max_area_ratio
        ):
            return 0.0

        # Prefer common rectangular plate proportions, but allow variation.
        target_ratio = 4.0
        ratio_score = np.exp(
            -abs(np.log(aspect_ratio / target_ratio))
        )

        # Rectangular contour fill is informative but not decisive.
        fill_ratio = min(1.0, max(0.0, contour_area / float(area)))
        fill_score = min(1.0, fill_ratio / 0.65)

        # Favor sufficiently large candidates without excluding small plates.
        area_score = min(
            1.0,
            area_ratio / max(self.min_area_ratio * 8.0, 1e-9),
        )

        score = (
            0.55 * ratio_score
            + 0.25 * fill_score
            + 0.20 * area_score
        )

        return float(np.clip(score, 0.0, 1.0))

    def _collect_candidates(
        self,
        image: np.ndarray,
        processed: Dict[str, np.ndarray],
    ) -> List[Dict[str, Any]]:
        """Collect and rank plausible plate candidates from contour maps."""
        image_height, image_width = image.shape[:2]
        image_area = image_width * image_height

        if image_area <= 0:
            return []

        maps = (
            processed["morphed_edges"],
            processed["adaptive"],
        )

        candidates: List[Dict[str, Any]] = []
        seen_boxes = set()

        for binary_map in maps:
            for contour in self._find_contours(binary_map):
                contour_area = float(cv2.contourArea(contour))

                x, y, width, height = cv2.boundingRect(contour)

                if width < self.min_width or height < self.min_height:
                    continue

                if width * height < image_area * self.min_area_ratio:
                    continue

                aspect_ratio = width / float(height)

                if not (
                    self.min_aspect_ratio
                    <= aspect_ratio
                    <= self.max_aspect_ratio
                ):
                    continue

                bbox = self._clip_bbox(
                    x,
                    y,
                    width,
                    height,
                    image_width,
                    image_height,
                )

                x, y, width, height = bbox

                if width <= 0 or height <= 0:
                    continue

                # Avoid returning duplicate contours from both maps.
                key = (
                    round(x / 4),
                    round(y / 4),
                    round(width / 4),
                    round(height / 4),
                )

                if key in seen_boxes:
                    continue

                seen_boxes.add(key)

                score = self._geometry_score(
                    bbox,
                    image_area,
                    contour_area,
                )

                if score <= 0:
                    continue

                pad_x = int(round(width * self.padding_ratio))
                pad_y = int(round(height * self.padding_ratio))

                crop_bbox = self._clip_bbox(
                    x - pad_x,
                    y - pad_y,
                    width + 2 * pad_x,
                    height + 2 * pad_y,
                    image_width,
                    image_height,
                )

                crop_x, crop_y, crop_width, crop_height = crop_bbox
                crop = image[
                    crop_y : crop_y + crop_height,
                    crop_x : crop_x + crop_width,
                ].copy()

                if crop.size == 0:
                    continue

                candidates.append(
                    {
                        "bbox": bbox,
                        "crop_bbox": crop_bbox,
                        "crop": crop,
                        "score": score,
                        "aspect_ratio": aspect_ratio,
                        "area": width * height,
                    }
                )

        candidates.sort(
            key=lambda item: (
                item["score"],
                item["area"],
            ),
            reverse=True,
        )

        return candidates[: self.max_candidates]

    def detect(
        self,
        image: Any,
    ) -> Dict[str, Any]:
        """
        Detect likely plate regions in an OpenCV image.

        Args:
            image: BGR, grayscale, or BGRA NumPy image.

        Returns:
            Dictionary containing:
                success: Whether any candidate was found.
                bbox: Best candidate (x, y, width, height).
                crop: Copy of the best candidate plate crop.
                score: Best candidate heuristic score.
                candidates: Ranked candidate dictionaries.
                error: Error message, or None.

            Each candidate includes bbox, crop_bbox, crop, score,
            aspect_ratio, and area.
        """
        if not self._validate_image(image):
            result = self._empty_result()
            result["error"] = (
                "Invalid image: expected a non-empty uint8 NumPy array."
            )
            return result

        with self._lock:
            try:
                processed = self._preprocess(image)
                candidates = self._collect_candidates(image, processed)

                if not candidates:
                    return self._empty_result()

                best = candidates[0]

                result = {
                    "success": True,
                    "bbox": best["bbox"],
                    "crop": best["crop"].copy(),
                    "score": best["score"],
                    "candidates": candidates,
                    "error": None,
                }

                if self.enable_ocr and self.ocr is not None:
                    self._rank_with_ocr(result)

                return result

            except Exception as exc:
                logger.exception("Number plate detection failed.")
                result = self._empty_result()
                result["error"] = f"Detection failed: {exc}"
                return result

    def _rank_with_ocr(self, result: Dict[str, Any]) -> None:
        """
        Optionally use OCR confidence as an additional ranking signal.

        Detection remains usable without OCR. OCR failures are recorded
        on individual candidates and do not interrupt detection.
        """
        candidates = result.get("candidates", [])

        for candidate in candidates:
            try:
                ocr_result = self.ocr.read_plate(candidate["crop"])
                candidate["ocr_result"] = ocr_result

                text = ocr_result.get("vehicle_number", "")
                confidence = float(ocr_result.get("confidence", 0.0))

                # OCR contributes only a modest ranking bonus.
                text_bonus = 0.10 if len(text) in (8, 9, 10) else 0.0
                candidate["combined_score"] = float(
                    np.clip(
                        candidate["score"]
                        + 0.15 * confidence
                        + text_bonus,
                        0.0,
                        1.0,
                    )
                )

            except Exception as exc:
                logger.warning("OCR candidate evaluation failed: %s", exc)
                candidate["ocr_error"] = str(exc)
                candidate["combined_score"] = candidate["score"]

        candidates.sort(
            key=lambda item: item.get(
                "combined_score",
                item["score"],
            ),
            reverse=True,
        )

        if candidates:
            best = candidates[0]
            result["bbox"] = best["bbox"]
            result["crop"] = best["crop"].copy()
            result["score"] = best.get("combined_score", best["score"])

    def detect_candidates(self, image: Any) -> List[Dict[str, Any]]:
        """Return ranked candidates, or an empty list on failure."""
        result = self.detect(image)
        return result.get("candidates", [])

    def crop_best_plate(self, image: Any) -> Optional[np.ndarray]:
        """Return a copy of the best candidate crop, or None."""
        result = self.detect(image)

        crop = result.get("crop")

        if not result["success"] or crop is None:
            return None

        return crop.copy()

    def draw_detections(
        self,
        image: Any,
        result: Optional[Dict[str, Any]] = None,
        show_all: bool = False,
        color: Tuple[int, int, int] = (0, 255, 0),
        thickness: int = 2,
    ) -> Optional[np.ndarray]:
        """
        Draw candidate boxes on a copy of the supplied image.

        Args:
            image: Original OpenCV image.
            result: Optional output from detect(); detected if omitted.
            show_all: Draw all candidates rather than only the best.
            color: Bounding-box color in BGR format.
            thickness: Rectangle line thickness.

        Returns:
            Annotated image copy, or None for invalid images.
        """
        if not self._validate_image(image):
            return None

        if thickness <= 0:
            thickness = 1

        with self._lock:
            try:
                output = image.copy()

                if result is None:
                    result = self.detect(image)

                if not result.get("success"):
                    return output

                if show_all:
                    boxes = result.get("candidates", [])
                else:
                    bbox = result.get("bbox")
                    boxes = [{"bbox": bbox}] if bbox is not None else []

                for candidate in boxes:
                    bbox = candidate.get("bbox")

                    if (
                        not isinstance(bbox, (tuple, list))
                        or len(bbox) != 4
                    ):
                        continue

                    x, y, width, height = map(int, bbox)

                    cv2.rectangle(
                        output,
                        (x, y),
                        (x + width, y + height),
                        color,
                        thickness,
                    )

                    score = candidate.get("combined_score")
                    if score is None:
                        score = candidate.get("score")

                    if score is not None:
                        label = f"Plate candidate: {float(score):.2f}"
                        text_y = max(20, y - 8)

                        cv2.putText(
                            output,
                            label,
                            (x, text_y),
                            cv2.FONT_HERSHEY_SIMPLEX,
                            0.5,
                            color,
                            1,
                            cv2.LINE_AA,
                        )

                return output

            except Exception:
                logger.exception("Failed to draw plate detections.")
                return image.copy()

    def detect_and_crop(
        self,
        image: Any,
    ) -> Tuple[Optional[BBox], Optional[np.ndarray]]:
        """
        Convenience method returning the best bounding box and crop.

        Returns:
            (bbox, crop), or (None, None) if no candidate is found.
        """
        result = self.detect(image)

        if not result["success"]:
            return None, None

        return result["bbox"], result["crop"].copy()
