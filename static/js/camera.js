
/**
 * GateKeeper AI - Generic Browser Camera Utility
 * File: static/js/camera.js
 *
 * Features:
 * - Start and stop camera
 * - Switch between available cameras
 * - Display live video
 * - Handle camera permission errors
 * - Update camera status
 * - Capture video frames into canvas
 * - Return captured image data
 *
 * Requirements:
 * - Vanilla JavaScript
 * - Browser camera access requires HTTPS or localhost.
 * - No backend APIs, OCR, ANPR, or AI detection.
 */

(function () {
    "use strict";

    class CameraController {
        constructor(options = {}) {
            this.video = this.getElement(
                options.video,
                "video"
            );

            this.canvas = this.getElement(
                options.canvas,
                "canvas"
            );

            this.startButton = this.getElement(
                options.startButton,
                "start-camera"
            );

            this.stopButton = this.getElement(
                options.stopButton,
                "stop-camera"
            );

            this.switchButton = this.getElement(
                options.switchButton,
                "switch-camera"
            );

            this.statusElement = this.getElement(
                options.status,
                "camera-status"
            );

            this.deviceSelect = this.getElement(
                options.deviceSelect,
                "camera-device"
            );

            this.constraints = options.constraints || {
                audio: false,
                video: {
                    facingMode: "environment",
                    width: { ideal: 1280 },
                    height: { ideal: 720 }
                }
            };

            this.stream = null;
            this.devices = [];
            this.currentDeviceId = null;
            this.isStarting = false;
            this.isSwitching = false;
            this.startRequestId = 0;
            this.destroyed = false;

            this.onStatusChange =
                typeof options.onStatusChange === "function"
                    ? options.onStatusChange
                    : null;

            this.onError =
                typeof options.onError === "function"
                    ? options.onError
                    : null;

            this.onFrameCaptured =
                typeof options.onFrameCaptured === "function"
                    ? options.onFrameCaptured
                    : null;

            this.bindEvents();
            this.setStatus("idle", "Camera is not running.");
        }

        /**
         * Resolve an element or find it by ID.
         */
        getElement(elementOrId, fallbackId) {
            if (elementOrId instanceof Element) {
                return elementOrId;
            }

            if (typeof elementOrId === "string") {
                return document.querySelector(elementOrId) ||
                    document.getElementById(elementOrId);
            }

            return document.getElementById(fallbackId);
        }

        /**
         * Attach UI event handlers.
         */
        bindEvents() {
            this.handleStartClick = () => {
                this.start().catch(() => {});
            };

            this.handleStopClick = () => {
                this.stop();
            };

            this.handleSwitchClick = () => {
                this.switchCamera().catch(() => {});
            };

            this.handleDeviceChange = () => {
                const deviceId = this.deviceSelect?.value;

                if (
                    deviceId &&
                    deviceId !== this.currentDeviceId
                ) {
                    this.start({ deviceId }).catch(() => {});
                }
            };

            this.startButton?.addEventListener(
                "click",
                this.handleStartClick
            );

            this.stopButton?.addEventListener(
                "click",
                this.handleStopClick
            );

            this.switchButton?.addEventListener(
                "click",
                this.handleSwitchClick
            );

            this.deviceSelect?.addEventListener(
                "change",
                this.handleDeviceChange
            );

            this.handleDeviceChangeEvent = () => {
                this.refreshDevices().catch(() => {});
            };

            if (navigator.mediaDevices?.addEventListener) {
                navigator.mediaDevices.addEventListener(
                    "devicechange",
                    this.handleDeviceChangeEvent
                );
            }
        }

        /**
         * Update camera status and notify listeners.
         */
        setStatus(status, message) {
            if (this.statusElement) {
                this.statusElement.textContent = message;
                this.statusElement.dataset.status = status;
                this.statusElement.setAttribute(
                    "aria-live",
                    "polite"
                );
            }

            if (this.onStatusChange) {
                this.onStatusChange({
                    status,
                    message,
                    active: Boolean(this.stream)
                });
            }
        }

        /**
         * Display a readable camera error.
         */
        getErrorMessage(error) {
            const messages = {
                NotAllowedError:
                    "Camera permission denied. Allow camera access in your browser settings.",
                PermissionDeniedError:
                    "Camera permission denied. Allow camera access and try again.",
                NotFoundError:
                    "No camera was found on this device.",
                DevicesNotFoundError:
                    "No camera was found on this device.",
                NotReadableError:
                    "The camera is busy or cannot be accessed. Close other apps using it.",
                TrackStartError:
                    "The camera could not start. Check whether another application is using it.",
                OverconstrainedError:
                    "The selected camera does not support the requested settings.",
                SecurityError:
                    "Camera access is blocked by browser security settings. Use HTTPS or localhost.",
                AbortError:
                    "Camera startup was interrupted. Please try again.",
                InvalidStateError:
                    "The camera is not currently available."
            };

            if (!navigator.mediaDevices?.getUserMedia) {
                return "Camera access is unavailable. Use a supported browser over HTTPS or localhost.";
            }

            return messages[error?.name] ||
                error?.message ||
                "An unexpected camera error occurred.";
        }

        /**
         * Report an error through status and optional callback.
         */
        reportError(error) {
            const message = this.getErrorMessage(error);

            this.setStatus("error", message);

            if (this.onError) {
                this.onError({
                    error,
                    message,
                    name: error?.name || "CameraError"
                });
            }

            return error;
        }

        /**
         * Start the camera.
         *
         * Optional:
         * await camera.start({ deviceId: "camera-id" });
         */
        async start(options = {}) {
            if (this.destroyed) {
                throw new Error(
                    "Camera controller has been destroyed."
                );
            }

            if (!navigator.mediaDevices?.getUserMedia) {
                const error = new Error(
                    "Camera access requires a supported browser and HTTPS or localhost."
                );

                error.name = "NotSupportedError";
                this.reportError(error);
                throw error;
            }

            const requestId = ++this.startRequestId;
            this.isStarting = true;

            this.setStatus("starting", "Starting camera...");

            try {
                const constraints = this.buildConstraints(
                    options.deviceId
                );

                const newStream =
                    await navigator.mediaDevices.getUserMedia(
                        constraints
                    );

                // Discard streams from outdated start requests.
                if (
                    this.destroyed ||
                    requestId !== this.startRequestId
                ) {
                    newStream.getTracks().forEach(track => {
                        track.stop();
                    });

                    return false;
                }

                // Release the previous stream only after obtaining
                // the replacement stream successfully.
                this.releaseStream();

                this.stream = newStream;

                const videoTrack = newStream.getVideoTracks()[0];

                this.currentDeviceId =
                    videoTrack?.getSettings().deviceId ||
                    options.deviceId ||
                    null;

                if (this.video) {
                    this.video.autoplay = true;
                    this.video.muted = true;
                    this.video.playsInline = true;
                    this.video.srcObject = newStream;

                    await this.video.play();
                }

                if (
                    this.destroyed ||
                    requestId !== this.startRequestId
                ) {
                    this.releaseStream();
                    return false;
                }

                this.isStarting = false;

                this.setStatus("active", "Camera is active.");

                await this.refreshDevices();

                return true;
            } catch (error) {
                if (requestId !== this.startRequestId) {
                    return false;
                }

                this.isStarting = false;

                // Do not stop a previously working stream if a
                // replacement camera failed to start.
                this.reportError(error);
                throw error;
            }
        }

        /**
         * Build constraints for the requested camera.
         */
        buildConstraints(deviceId) {
            const baseVideo = this.constraints.video;

            if (deviceId) {
                return {
                    ...this.constraints,
                    video: {
                        ...(typeof baseVideo === "object"
                            ? baseVideo
                            : {}),
                        deviceId: { exact: deviceId },
                        facingMode: undefined
                    }
                };
            }

            return {
                ...this.constraints,
                video: baseVideo || true
            };
        }

        /**
         * Stop the camera and release all tracks.
         */
        stop() {
            // Invalidate pending startup requests.
            this.startRequestId++;
            this.isStarting = false;
            this.isSwitching = false;

            this.releaseStream();

            this.setStatus("idle", "Camera stopped.");

            return true;
        }

        /**
         * Release the current media stream safely.
         */
        releaseStream() {
            const oldStream = this.stream;

            this.stream = null;
            this.currentDeviceId = null;

            if (oldStream) {
                oldStream.getTracks().forEach(track => {
                    track.onended = null;

                    try {
                        track.stop();
                    } catch (error) {
                        console.warn(
                            "Unable to stop camera track:",
                            error
                        );
                    }
                });
            }

            if (
                this.video &&
                this.video.srcObject === oldStream
            ) {
                this.video.pause();
                this.video.srcObject = null;
            }
        }

        /**
         * List available video input devices.
         */
        async refreshDevices() {
            if (!navigator.mediaDevices?.enumerateDevices) {
                return [];
            }

            try {
                const allDevices =
                    await navigator.mediaDevices.enumerateDevices();

                this.devices = allDevices.filter(
                    device => device.kind === "videoinput"
                );

                if (this.deviceSelect) {
                    const previousValue =
                        this.currentDeviceId ||
                        this.deviceSelect.value;

                    this.deviceSelect.replaceChildren();

                    this.devices.forEach((device, index) => {
                        const option =
                            document.createElement("option");

                        option.value = device.deviceId;
                        option.textContent =
                            device.label || `Camera ${index + 1}`;

                        this.deviceSelect.appendChild(option);
                    });

                    if (
                        previousValue &&
                        this.devices.some(
                            device =>
                                device.deviceId === previousValue
                        )
                    ) {
                        this.deviceSelect.value = previousValue;
                    } else if (this.currentDeviceId) {
                        this.deviceSelect.value =
                            this.currentDeviceId;
                    }

                    this.deviceSelect.disabled =
                        this.devices.length < 2;
                }

                if (this.switchButton) {
                    this.switchButton.disabled =
                        this.devices.length < 2;
                }

                return [...this.devices];
            } catch (error) {
                console.warn(
                    "Unable to enumerate cameras:",
                    error
                );

                return [];
            }
        }

        /**
         * Switch to the next available camera.
         */
        async switchCamera() {
            if (this.isSwitching) {
                return false;
            }

            const devices = await this.refreshDevices();

            if (devices.length < 2) {
                this.setStatus(
                    this.stream ? "active" : "idle",
                    "No additional cameras are available."
                );

                return false;
            }

            const currentIndex = devices.findIndex(
                device =>
                    device.deviceId === this.currentDeviceId
            );

            const nextIndex =
                (currentIndex + 1) % devices.length;

            const nextDevice = devices[nextIndex];

            this.isSwitching = true;

            try {
                return await this.start({
                    deviceId: nextDevice.deviceId
                });
            } finally {
                this.isSwitching = false;
            }
        }

        /**
         * Capture the current video frame into the canvas.
         *
         * Returns the canvas element, or null when unavailable.
         */
        captureFrame(options = {}) {
            if (
                !this.video ||
                !this.canvas ||
                !this.stream ||
                this.video.readyState <
                    HTMLMediaElement.HAVE_CURRENT_DATA ||
                !this.video.videoWidth ||
                !this.video.videoHeight
            ) {
                this.setStatus(
                    this.stream ? "active" : "idle",
                    "Camera frame is not ready to capture."
                );

                return null;
            }

            const width = options.width ||
                this.video.videoWidth;

            const height = options.height ||
                this.video.videoHeight;

            this.canvas.width = width;
            this.canvas.height = height;

            const context = this.canvas.getContext("2d");

            if (!context) {
                const error = new Error(
                    "Unable to access the canvas rendering context."
                );

                this.reportError(error);
                return null;
            }

            context.drawImage(
                this.video,
                0,
                0,
                width,
                height
            );

            if (this.onFrameCaptured) {
                this.onFrameCaptured(this.canvas);
            }

            return this.canvas;
        }

        /**
         * Capture a frame and return its encoded image data URL.
         *
         * Example:
         * const imageData = camera.getCapturedImageData();
         * imageData can be sent to another frontend component.
         */
        getCapturedImageData(options = {}) {
            const canvas = this.captureFrame(options);

            if (!canvas) {
                return null;
            }

            const mimeType = options.mimeType || "image/jpeg";
            const quality = options.quality ?? 0.9;

            try {
                return canvas.toDataURL(mimeType, quality);
            } catch (error) {
                this.reportError(error);
                return null;
            }
        }

        /**
         * Capture a frame and return a Blob asynchronously.
         */
        async captureBlob(options = {}) {
            const canvas = this.captureFrame(options);

            if (!canvas) {
                return null;
            }

            const mimeType = options.mimeType || "image/jpeg";
            const quality = options.quality ?? 0.9;

            return new Promise(resolve => {
                canvas.toBlob(
                    blob => resolve(blob),
                    mimeType,
                    quality
                );
            });
        }

        /**
         * Return a copy of the available camera information.
         */
        getAvailableCameras() {
            return this.devices.map(device => ({
                deviceId: device.deviceId,
                label: device.label,
                kind: device.kind
            }));
        }

        /**
         * Check whether a camera stream is active.
         */
        isActive() {
            return Boolean(
                this.stream &&
                this.stream.getVideoTracks().some(
                    track => track.readyState === "live"
                )
            );
        }

        /**
         * Clean up resources and event listeners.
         */
        destroy() {
            if (this.destroyed) {
                return;
            }

            this.stop();
            this.destroyed = true;

            this.startButton?.removeEventListener(
                "click",
                this.handleStartClick
            );

            this.stopButton?.removeEventListener(
                "click",
                this.handleStopClick
            );

            this.switchButton?.removeEventListener(
                "click",
                this.handleSwitchClick
            );

            this.deviceSelect?.removeEventListener(
                "change",
                this.handleDeviceChange
            );

            if (navigator.mediaDevices?.removeEventListener) {
                navigator.mediaDevices.removeEventListener(
                    "devicechange",
                    this.handleDeviceChangeEvent
                );
            }
        }
    }

    // Export the reusable controller for other frontend scripts.
    window.CameraController = CameraController;

    /**
     * Optional convenience instance.
     *
     * Automatically creates a controller when the page contains
     * a video element with id="camera-video".
     *
     * For custom element IDs, instantiate CameraController directly.
     */
    function initializeDefaultCamera() {
        if (
            document.getElementById("camera-video") &&
            !window.gateKeeperCamera
        ) {
            window.gateKeeperCamera = new CameraController({
                video: "camera-video",
                canvas: "camera-canvas",
                startButton: "start-camera",
                stopButton: "stop-camera",
                switchButton: "switch-camera",
                status: "camera-status",
                deviceSelect: "camera-device"
            });
        }
    }

    if (document.readyState === "loading") {
        document.addEventListener(
            "DOMContentLoaded",
            initializeDefaultCamera,
            { once: true }
        );
    } else {
        initializeDefaultCamera();
    }
})();
