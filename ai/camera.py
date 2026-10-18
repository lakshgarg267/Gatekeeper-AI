
"""
ai/camera.py

Reusable camera management module for GateKeeper AI.

Features:
- Local webcam support using integer camera indexes.
- IP camera support using RTSP/HTTP URLs.
- Configurable frame width and height.
- Camera startup and status checks.
- Frame reading and single-frame capture.
- Safe resource cleanup.
- Exception handling for unavailable cameras.
- Optional reconnection after frame-read failures.
- Thread-safe camera operations.
- No automatic camera initialization during import.

Dependencies:
    pip install opencv-python numpy
"""

import logging
import threading
from typing import Optional, Union

import cv2
import numpy as np


logger = logging.getLogger(__name__)

CameraSource = Union[int, str]


class CameraManager:
    """Manage a local webcam or network camera stream."""

    def __init__(
        self,
        source: CameraSource = 0,
        width: int = 1280,
        height: int = 720,
        backend: Optional[int] = None,
        buffer_size: int = 1,
        reconnect_on_failure: bool = False,
    ) -> None:
        """
        Initialize camera configuration without opening the camera.

        Args:
            source: Webcam index or IP/RTSP/HTTP camera URL.
            width: Requested frame width in pixels.
            height: Requested frame height in pixels.
            backend: Optional OpenCV backend constant.
            buffer_size: Requested camera buffer size.
            reconnect_on_failure: Attempt to reopen after read failures.
        """
        if isinstance(source, bool) or not isinstance(source, (int, str)):
            raise TypeError("source must be an integer index or string URL.")

        if isinstance(source, int) and source < 0:
            raise ValueError("Camera index cannot be negative.")

        if isinstance(source, str) and not source.strip():
            raise ValueError("Camera source cannot be empty.")

        if isinstance(width, bool) or not isinstance(width, int) or width <= 0:
            raise ValueError("width must be a positive integer.")

        if isinstance(height, bool) or not isinstance(height, int) or height <= 0:
            raise ValueError("height must be a positive integer.")

        if (
            isinstance(buffer_size, bool)
            or not isinstance(buffer_size, int)
            or buffer_size <= 0
        ):
            raise ValueError("buffer_size must be a positive integer.")

        if backend is not None and (
            isinstance(backend, bool) or not isinstance(backend, int)
        ):
            raise TypeError("backend must be an integer or None.")

        self.source = source
        self.width = width
        self.height = height
        self.backend = backend
        self.buffer_size = buffer_size
        self.reconnect_on_failure = reconnect_on_failure

        self._capture: Optional[cv2.VideoCapture] = None
        self._lock = threading.RLock()
        self._running = False
        self._last_error: Optional[str] = None

    @property
    def last_error(self) -> Optional[str]:
        """Return the last recorded camera error."""
        with self._lock:
            return self._last_error

    @property
    def status(self) -> str:
        """Return the current camera status: running or stopped."""
        with self._lock:
            try:
                if self._capture is not None and self._capture.isOpened():
                    return "running" if self._running else "opened"
            except Exception as exc:
                self._set_error(f"Camera status check failed: {exc}")

            return "stopped"

    def _set_error(self, message: str) -> None:
        """Record an error and log a warning."""
        self._last_error = message
        logger.warning("CameraManager: %s", message)

    def _source_label(self) -> str:
        """Describe the source without exposing URL credentials."""
        if isinstance(self.source, int):
            return f"webcam index {self.source}"

        if "://" in self.source:
            scheme, remainder = self.source.split("://", 1)
            if "@" in remainder:
                remainder = remainder.rsplit("@", 1)[1]
            return f"{scheme}://{remainder}"

        return self.source

    def _open_capture(self) -> bool:
        """Open and configure an OpenCV VideoCapture object."""
        capture = None

        try:
            if self.backend is None:
                capture = cv2.VideoCapture(self.source)
            else:
                capture = cv2.VideoCapture(self.source, self.backend)

            if not capture.isOpened():
                self._set_error(
                    f"Unable to open camera: {self._source_label()}"
                )
                capture.release()
                return False

            capture.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            capture.set(cv2.CAP_PROP_BUFFERSIZE, self.buffer_size)

            self._capture = capture
            self._last_error = None

            logger.info(
                "Camera opened: source=%s, requested_resolution=%dx%d",
                self._source_label(),
                self.width,
                self.height,
            )
            return True

        except Exception as exc:
            self._set_error(f"Failed to open camera: {exc}")

            if capture is not None:
                try:
                    capture.release()
                except Exception:
                    logger.debug("Failed to release camera after startup error.")

            self._capture = None
            return False

    def start(self) -> bool:
        """
        Start the camera.

        Returns:
            True if the camera opened successfully, otherwise False.
        """
        with self._lock:
            if self._capture is not None:
                try:
                    if self._capture.isOpened():
                        self._running = True
                        return True
                except Exception as exc:
                    self._set_error(f"Camera status check failed: {exc}")

                self._release_locked()

            self._running = False

            if not self._open_capture():
                return False

            self._running = True
            return True

    def is_opened(self) -> bool:
        """Return True if the underlying camera is open."""
        with self._lock:
            if self._capture is None:
                return False

            try:
                return bool(self._capture.isOpened())
            except Exception as exc:
                self._set_error(f"Camera status check failed: {exc}")
                return False

    def read(self) -> Optional[np.ndarray]:
        """
        Read the next camera frame.

        Returns:
            A BGR NumPy array on success, or None if unavailable.
        """
        with self._lock:
            if not self.is_opened():
                if not self.reconnect_on_failure or not self.start():
                    self._set_error("Camera is not open or unavailable.")
                    return None

            try:
                success, frame = self._capture.read()

                if success and frame is not None and frame.size > 0:
                    self._last_error = None
                    return frame

                self._set_error("Failed to read a frame from the camera.")

                if self.reconnect_on_failure:
                    self._release_locked()

                    if self._open_capture():
                        self._running = True

                        try:
                            success, frame = self._capture.read()

                            if (
                                success
                                and frame is not None
                                and frame.size > 0
                            ):
                                self._last_error = None
                                return frame

                        except Exception as exc:
                            self._set_error(
                                f"Frame read after reconnect failed: {exc}"
                            )

                        self._release_locked()

                return None

            except Exception as exc:
                self._set_error(f"Camera frame read failed: {exc}")

                if self.reconnect_on_failure:
                    self._release_locked()

                return None

    def capture_frame(self) -> Optional[np.ndarray]:
        """
        Capture one frame, starting the camera if necessary.

        Returns:
            A BGR NumPy array on success, or None on failure.
        """
        with self._lock:
            if not self.is_opened() and not self.start():
                return None

            return self.read()

    def _release_locked(self) -> None:
        """Release resources while the lock is held."""
        capture = self._capture
        self._capture = None
        self._running = False

        if capture is not None:
            try:
                capture.release()
            except Exception as exc:
                self._set_error(f"Camera release failed: {exc}")

    def release(self) -> None:
        """Safely release camera resources."""
        with self._lock:
            self._release_locked()
            logger.info("Camera resources released.")

    def __enter__(self) -> "CameraManager":
        """Support context-manager usage."""
        self.start()
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        """Release camera resources on context exit."""
        self.release()

    def __del__(self) -> None:
        """Attempt best-effort cleanup when the object is destroyed."""
        try:
            self.release()
        except Exception:
            pass
