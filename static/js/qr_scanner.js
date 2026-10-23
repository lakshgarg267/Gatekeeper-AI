/**
 * GateKeeper AI
 * File: static/js/qr_scanner.js
 *
 * Purpose:
 * - Manage browser camera access for QR scanning.
 * - Display the live camera stream.
 * - Start and stop the scanner safely.
 * - Provide an integration point for future QR decoding.
 *
 * Note:
 * QR decoding and backend verification are intentionally not implemented.
 */

(() => {
    "use strict";

    let videoElement = null;
    let startButton = null;
    let stopButton = null;
    let statusElement = null;
    let stream = null;
    let isStarting = false;
    let pageIsLeaving = false;

    const STATUS = Object.freeze({
        READY: "Ready",
        STARTING: "Starting",
        SCANNING: "Scanning",
        UNAVAILABLE: "Camera unavailable"
    });

    /**
     * Initialize scanner elements and event listeners.
     */
    function initializeScanner() {
        videoElement = document.querySelector(
            "#qr-video, #scanner-video, video[data-qr-scanner]"
        );

        startButton = document.querySelector(
            "#start-camera, #start-scanner, [data-start-camera]"
        );

        stopButton = document.querySelector(
            "#stop-camera, #stop-scanner, [data-stop-camera]"
        );

        statusElement = document.querySelector(
            "#scanner-status, [data-scanner-status]"
        );

        if (!videoElement) {
            console.warn(
                "GateKeeper AI QR Scanner: Video element was not found."
            );
            return;
        }

        videoElement.autoplay = true;
        videoElement.playsInline = true;
        videoElement.muted = true;

        if (startButton) {
            startButton.addEventListener("click", startCamera);
        }

        if (stopButton) {
            stopButton.addEventListener("click", stopCamera);
        }

        setStatus(STATUS.READY);
        updateButtons(false);
    }

    /**
     * Update the scanner status in the interface.
     *
     * Supported statuses:
     * Ready, Starting, Scanning, Camera unavailable.
     */
    function setStatus(status, message = "") {
        if (!statusElement) return;

        statusElement.textContent = message
            ? `${status}: ${message}`
            : status;

        statusElement.dataset.status = status
            .toLowerCase()
            .replace(/\s+/g, "-");

        statusElement.setAttribute("role", "status");
        statusElement.setAttribute("aria-live", "polite");
    }

    /**
     * Enable or disable camera controls.
     */
    function updateButtons(cameraActive) {
        if (startButton) {
            startButton.disabled = cameraActive || isStarting;
        }

        if (stopButton) {
            stopButton.disabled = !cameraActive && !isStarting;
        }
    }

    /**
     * Request camera permission and display the live stream.
     */
    async function startCamera() {
        if (!videoElement || isStarting || stream || pageIsLeaving) {
            return;
        }

        if (
            !navigator.mediaDevices ||
            typeof navigator.mediaDevices.getUserMedia !== "function"
        ) {
            setStatus(
                STATUS.UNAVAILABLE,
                "Camera access is not supported. Use HTTPS or localhost."
            );
            updateButtons(false);
            return;
        }

        isStarting = true;
        setStatus(STATUS.STARTING);
        updateButtons(false);

        let requestedStream = null;

        try {
            requestedStream = await navigator.mediaDevices.getUserMedia({
                audio: false,
                video: {
                    facingMode: { ideal: "environment" }
                }
            });

            // The page may have been closed or the scan stopped
            // while the browser was waiting for camera permission.
            if (pageIsLeaving || !isStarting) {
                releaseStream(requestedStream);
                return;
            }

            stream = requestedStream;
            videoElement.srcObject = stream;

            await videoElement.play();

            if (pageIsLeaving || !isStarting) {
                stopCamera();
                return;
            }

            isStarting = false;
            setStatus(STATUS.SCANNING);
            updateButtons(true);

            /**
             * FUTURE QR DECODER INTEGRATION POINT
             *
             * The video stream is now available in videoElement.
             * A QR decoder can read videoElement frames and pass
             * decoded QR content to a separate verification handler.
             *
             * Example integration contract:
             * onQRCodeDetected(decodedText)
             *
             * Do not treat decoded content as verified until the
             * actual backend verification workflow is implemented.
             */
            if (typeof window.onQRScannerReady === "function") {
                window.onQRScannerReady(videoElement, stream);
            }
        } catch (error) {
            if (requestedStream && requestedStream !== stream) {
                releaseStream(requestedStream);
            }

            if (pageIsLeaving) return;

            isStarting = false;
            stream = null;

            if (videoElement) {
                videoElement.srcObject = null;
            }

            setStatus(
                STATUS.UNAVAILABLE,
                getCameraErrorMessage(error)
            );

            updateButtons(false);

            console.error(
                "GateKeeper AI QR Scanner: Camera initialization failed.",
                error
            );
        }
    }

    /**
     * Stop the live stream and release all camera tracks.
     */
    function stopCamera() {
        isStarting = false;

        if (stream) {
            releaseStream(stream);
            stream = null;
        }

        if (videoElement) {
            videoElement.pause();
            videoElement.srcObject = null;
        }

        if (!pageIsLeaving) {
            setStatus(STATUS.READY);
            updateButtons(false);
        }
    }

    /**
     * Release every track belonging to a MediaStream.
     */
    function releaseStream(mediaStream) {
        if (!mediaStream) return;

        mediaStream.getTracks().forEach((track) => {
            track.stop();
        });
    }

    /**
     * Translate common camera errors into readable messages.
     */
    function getCameraErrorMessage(error) {
        if (!error) {
            return "An unknown camera error occurred.";
        }

        switch (error.name) {
            case "NotAllowedError":
            case "PermissionDeniedError":
                return "Camera permission was denied. Allow camera access in your browser settings.";

            case "NotFoundError":
            case "DevicesNotFoundError":
                return "No camera was found on this device.";

            case "NotReadableError":
            case "TrackStartError":
                return "The camera is unavailable or being used by another application.";

            case "OverconstrainedError":
            case "ConstraintNotSatisfiedError":
                return "The requested camera configuration is not supported.";

            case "SecurityError":
                return "Camera access was blocked by browser security settings.";

            case "AbortError":
                return "Camera initialization was interrupted.";

            case "InvalidStateError":
                return "The page is not in a valid state to start the camera.";

            default:
                return error.message || "Unable to access the camera.";
        }
    }

    /**
     * Release camera resources when navigating away or closing the page.
     */
    function handlePageLeave() {
        pageIsLeaving = true;
        stopCamera();
    }

    /**
     * Handle browser tab visibility changes.
     * Stop the camera when the page is hidden to avoid leaving
     * the camera running unnecessarily.
     */
    function handleVisibilityChange() {
        if (document.hidden && stream) {
            stopCamera();
        }
    }

    /**
     * Initialize when the DOM is available.
     */
    if (document.readyState === "loading") {
        document.addEventListener(
            "DOMContentLoaded",
            initializeScanner,
            { once: true }
        );
    } else {
        initializeScanner();
    }

    window.addEventListener("pagehide", handlePageLeave);
    document.addEventListener(
        "visibilitychange",
        handleVisibilityChange
    );

    /**
     * Optional public interface for other frontend scripts.
     * No backend API calls or verification are performed here.
     */
    window.GateKeeperQRScanner = Object.freeze({
        start: startCamera,
        stop: stopCamera,
        getStream: () => stream,
        getVideoElement: () => videoElement,
        getStatus: () => {
            if (pageIsLeaving) return STATUS.READY;
            if (isStarting) return STATUS.STARTING;
            if (stream) return STATUS.SCANNING;
            return STATUS.READY;
        }
    });
})();