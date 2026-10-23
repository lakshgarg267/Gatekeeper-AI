/**
 * GateKeeper AI - Vehicle Verification Frontend
 * File: static/js/vehicle.js
 *
 * Responsibilities:
 * - Start and stop the vehicle camera.
 * - Capture and preview images.
 * - Display backend-provided vehicle verification results.
 * - Update verification status and ALLOW/DENY indicators.
 * - Handle loading states and errors.
 *
 * Note:
 * This file does not implement OCR, AI detection, or API endpoints.
 * Backend integration can be connected through the custom event:
 *   document.dispatchEvent(new CustomEvent("gatekeeper:vehicle-result", {
 *       detail: { vehicleNumber, status, message }
 *   }));
 */

"use strict";

(function () {
    const STATUS = Object.freeze({
        REGISTERED: "registered",
        UNREGISTERED: "unregistered",
        BLACKLISTED: "blacklisted",
        UNKNOWN: "unknown"
    });

    const DECISION = Object.freeze({
        ALLOW: "allow",
        DENY: "deny",
        UNKNOWN: "unknown"
    });

    const state = {
        stream: null,
        currentCameraIndex: 0,
        cameras: [],
        isStarting: false,
        isVerifying: false,
        capturedImage: null
    };

    const selectors = {
        video: [
            "#vehicleVideo",
            "#vehicleCamera",
            "#cameraVideo",
            "[data-vehicle-video]"
        ],
        canvas: [
            "#vehicleCanvas",
            "#captureCanvas",
            "[data-vehicle-canvas]"
        ],
        image: [
            "#capturedImage",
            "#vehicleCapturedImage",
            "#vehiclePreview",
            "[data-vehicle-preview]"
        ],
        startButton: [
            "#startVehicleCamera",
            "#startCamera",
            "[data-action='start-vehicle-camera']"
        ],
        stopButton: [
            "#stopVehicleCamera",
            "#stopCamera",
            "[data-action='stop-vehicle-camera']"
        ],
        captureButton: [
            "#captureVehicle",
            "#captureFrame",
            "[data-action='capture-vehicle']"
        ],
        switchButton: [
            "#switchVehicleCamera",
            "#switchCamera",
            "[data-action='switch-vehicle-camera']"
        ],
        verifyButton: [
            "#verifyVehicle",
            "[data-action='verify-vehicle']"
        ],
        number: [
            "#vehicleNumber",
            "#detectedVehicleNumber",
            "[data-vehicle-number]"
        ],
        status: [
            "#vehicleStatus",
            "#verificationStatus",
            "[data-vehicle-status]"
        ],
        decision: [
            "#accessDecision",
            "#vehicleDecision",
            "[data-access-decision]"
        ],
        loading: [
            "#vehicleLoading",
            "#verificationLoading",
            "[data-vehicle-loading]"
        ],
        error: [
            "#vehicleError",
            "#cameraError",
            "[data-vehicle-error]"
        ],
        message: [
            "#vehicleMessage",
            "[data-vehicle-message]"
        ],
        cameraStatus: [
            "#cameraStatus",
            "#vehicleCameraStatus",
            "[data-camera-status]"
        ]
    };

    function findElement(names) {
        for (const selector of names) {
            const element = document.querySelector(selector);
            if (element) {
                return element;
            }
        }

        return null;
    }

    function getElements() {
        const elements = {};

        for (const [name, names] of Object.entries(selectors)) {
            elements[name] = findElement(names);
        }

        return elements;
    }

    function setText(element, value) {
        if (element) {
            element.textContent = String(value ?? "");
        }
    }

    function setVisible(element, visible) {
        if (!element) {
            return;
        }

        element.hidden = !visible;
        element.setAttribute("aria-hidden", String(!visible));
    }

    function setDisabled(element, disabled) {
        if (element) {
            element.disabled = Boolean(disabled);
        }
    }

    function setLoading(loading, message = "Verifying vehicle...") {
        const elements = getElements();

        state.isVerifying = Boolean(loading);

        setVisible(elements.loading, loading);

        if (loading) {
            setText(elements.loading, message);
        }

        setDisabled(elements.verifyButton, loading);
        setDisabled(elements.captureButton, loading);
    }

    function showError(message) {
        const elements = getElements();

        setText(elements.error, message);
        setVisible(elements.error, Boolean(message));

        if (message) {
            console.error("[GateKeeper AI]", message);
        }
    }

    function clearError() {
        const elements = getElements();

        setText(elements.error, "");
        setVisible(elements.error, false);
    }

    function setCameraStatus(message, active = false) {
        const elements = getElements();

        setText(elements.cameraStatus, message);

        if (elements.cameraStatus) {
            elements.cameraStatus.dataset.state = active
                ? "active"
                : "inactive";
        }
    }

    function normalizeVehicleNumber(value) {
        if (typeof value !== "string") {
            return "";
        }

        return value
            .trim()
            .toUpperCase()
            .replace(/\s+/g, " ");
    }

    function setVehicleNumber(number) {
        const elements = getElements();
        const normalized = normalizeVehicleNumber(number);

        setText(elements.number, normalized || "Not detected");

        if (elements.number) {
            elements.number.dataset.vehicleNumber = normalized;
        }
    }

    function normalizeStatus(status) {
        if (typeof status !== "string") {
            return STATUS.UNKNOWN;
        }

        const normalized = status.trim().toLowerCase();

        return Object.values(STATUS).includes(normalized)
            ? normalized
            : STATUS.UNKNOWN;
    }

    function getDecision(status) {
        switch (status) {
            case STATUS.REGISTERED:
                return DECISION.ALLOW;

            case STATUS.UNREGISTERED:
            case STATUS.BLACKLISTED:
                return DECISION.DENY;

            default:
                return DECISION.UNKNOWN;
        }
    }

    function updateDecisionUI(decision, status) {
        const elements = getElements();

        const labels = {
            [DECISION.ALLOW]: "ALLOW",
            [DECISION.DENY]: "DENY",
            [DECISION.UNKNOWN]: "UNKNOWN"
        };

        const label = labels[decision] || labels[DECISION.UNKNOWN];

        setText(elements.decision, label);
        setText(elements.status, status);

        const targets = [
            elements.decision,
            elements.status
        ].filter(Boolean);

        targets.forEach((element) => {
            element.dataset.state = status;
            element.dataset.decision = decision;

            element.classList.remove(
                "allow",
                "deny",
                "unknown",
                "registered",
                "unregistered",
                "blacklisted"
            );

            element.classList.add(decision);
            element.classList.add(status);
        });

        if (elements.decision) {
            elements.decision.setAttribute(
                "aria-label",
                `Access decision: ${label}`
            );
        }
    }

    function displayVerificationResult(result = {}) {
        const status = normalizeStatus(result.status);
        const decision = getDecision(status);
        const elements = getElements();

        setVehicleNumber(result.vehicleNumber);
        updateDecisionUI(decision, status);

        const statusLabels = {
            [STATUS.REGISTERED]: "Registered",
            [STATUS.UNREGISTERED]: "Unregistered",
            [STATUS.BLACKLISTED]: "Blacklisted",
            [STATUS.UNKNOWN]: "Unknown"
        };

        setText(elements.status, statusLabels[status]);

        if (elements.message) {
            setText(
                elements.message,
                typeof result.message === "string"
                    ? result.message
                    : ""
            );
        }

        if (result.error) {
            showError(
                typeof result.error === "string"
                    ? result.error
                    : "Vehicle verification failed."
            );
        } else {
            clearError();
        }

        setLoading(false);

        document.dispatchEvent(
            new CustomEvent("gatekeeper:vehicle-result-displayed", {
                detail: {
                    vehicleNumber: normalizeVehicleNumber(
                        result.vehicleNumber
                    ),
                    status,
                    decision
                }
            })
        );
    }

    function resetVerificationUI() {
        const elements = getElements();

        setVehicleNumber("");
        setText(elements.status, "Not verified");
        setText(elements.decision, "UNKNOWN");
        setText(elements.message, "");

        updateDecisionUI(DECISION.UNKNOWN, STATUS.UNKNOWN);
        setLoading(false);
    }

    async function refreshCameras() {
        if (!navigator.mediaDevices?.enumerateDevices) {
            return [];
        }

        try {
            const devices = await navigator.mediaDevices.enumerateDevices();

            state.cameras = devices.filter(
                (device) => device.kind === "videoinput"
            );

            return state.cameras;
        } catch (error) {
            console.warn(
                "[GateKeeper AI] Unable to list cameras.",
                error
            );

            return [];
        }
    }

    function stopCamera() {
        const elements = getElements();

        if (state.stream) {
            state.stream.getTracks().forEach((track) => {
                try {
                    track.stop();
                } catch (error) {
                    console.warn(
                        "[GateKeeper AI] Unable to stop camera track.",
                        error
                    );
                }
            });

            state.stream = null;
        }

        if (elements.video) {
            elements.video.pause();

            if (elements.video.srcObject) {
                elements.video.srcObject = null;
            }
        }

        state.isStarting = false;

        setCameraStatus("Camera stopped", false);

        setDisabled(elements.startButton, false);
        setDisabled(elements.stopButton, true);
        setDisabled(elements.captureButton, true);
        setDisabled(elements.switchButton, true);

        document.dispatchEvent(
            new CustomEvent("gatekeeper:camera-stopped")
        );
    }

    async function startCamera(deviceId = null) {
        const elements = getElements();

        if (!elements.video) {
            showError("Camera video element was not found on this page.");
            return false;
        }

        if (!navigator.mediaDevices?.getUserMedia) {
            showError(
                "Camera access is unavailable. Use a supported browser and HTTPS or localhost."
            );
            setCameraStatus("Camera unavailable", false);
            return false;
        }

        if (state.isStarting) {
            return false;
        }

        state.isStarting = true;
        clearError();

        setCameraStatus("Requesting camera permission...", false);
        setDisabled(elements.startButton, true);

        try {
            stopExistingStreamOnly();

            const videoConstraints = deviceId
                ? { deviceId: { exact: deviceId } }
                : { facingMode: { ideal: "environment" } };

            const stream = await navigator.mediaDevices.getUserMedia({
                video: videoConstraints,
                audio: false
            });

            state.stream = stream;
            elements.video.srcObject = stream;
            elements.video.playsInline = true;
            elements.video.muted = true;

            await elements.video.play();

            await refreshCameras();

            const activeTrack = stream.getVideoTracks()[0];
            const activeSettings = activeTrack?.getSettings?.();

            if (activeSettings?.deviceId) {
                const activeIndex = state.cameras.findIndex(
                    (camera) => camera.deviceId === activeSettings.deviceId
                );

                if (activeIndex >= 0) {
                    state.currentCameraIndex = activeIndex;
                }
            }

            state.isStarting = false;

            setCameraStatus("Camera active", true);

            setDisabled(elements.startButton, true);
            setDisabled(elements.stopButton, false);
            setDisabled(elements.captureButton, false);
            setDisabled(
                elements.switchButton,
                state.cameras.length < 2
            );

            document.dispatchEvent(
                new CustomEvent("gatekeeper:camera-started", {
                    detail: {
                        cameraCount: state.cameras.length
                    }
                })
            );

            return true;
        } catch (error) {
            state.isStarting = false;

            stopExistingStreamOnly();

            setDisabled(elements.startButton, false);
            setDisabled(elements.stopButton, true);
            setDisabled(elements.captureButton, true);
            setDisabled(elements.switchButton, true);

            setCameraStatus("Camera unavailable", false);

            const messages = {
                NotAllowedError:
                    "Camera permission was denied. Allow camera access in your browser settings.",
                PermissionDeniedError:
                    "Camera permission was denied. Allow camera access in your browser settings.",
                NotFoundError:
                    "No camera was found on this device.",
                NotReadableError:
                    "The camera is already in use or cannot be accessed.",
                OverconstrainedError:
                    "The selected camera is unavailable. Try another camera.",
                SecurityError:
                    "Camera access requires a secure page, such as HTTPS or localhost."
            };

            showError(
                messages[error?.name] ||
                "Unable to start the camera. Check your camera connection and permissions."
            );

            document.dispatchEvent(
                new CustomEvent("gatekeeper:camera-error", {
                    detail: {
                        name: error?.name || "CameraError",
                        message: error?.message || "Camera startup failed."
                    }
                })
            );

            return false;
        }
    }

    function stopExistingStreamOnly() {
        if (!state.stream) {
            return;
        }

        state.stream.getTracks().forEach((track) => {
            try {
                track.stop();
            } catch (error) {
                console.warn(
                    "[GateKeeper AI] Camera track cleanup failed.",
                    error
                );
            }
        });

        state.stream = null;
    }

    async function switchCamera() {
        if (!state.stream) {
            showError("Start the camera before switching cameras.");
            return false;
        }

        const cameras = await refreshCameras();

        if (cameras.length < 2) {
            showError("No additional cameras are available.");
            return false;
        }

        state.currentCameraIndex =
            (state.currentCameraIndex + 1) % cameras.length;

        const nextCamera = cameras[state.currentCameraIndex];

        if (!nextCamera?.deviceId) {
            showError("Unable to select the next camera.");
            return false;
        }

        return startCamera(nextCamera.deviceId);
    }

    function captureFrame() {
        const elements = getElements();

        if (!state.stream || !elements.video) {
            showError("Start the vehicle camera before capturing an image.");
            return null;
        }

        if (
            elements.video.readyState <
            HTMLMediaElement.HAVE_CURRENT_DATA
        ) {
            showError("The camera is not ready. Please wait and try again.");
            return null;
        }

        const width =
            elements.video.videoWidth || 0;

        const height =
            elements.video.videoHeight || 0;

        if (!width || !height) {
            showError("Unable to capture the camera frame.");
            return null;
        }

        let canvas = elements.canvas;

        if (!canvas) {
            canvas = document.createElement("canvas");
        }

        canvas.width = width;
        canvas.height = height;

        const context = canvas.getContext("2d");

        if (!context) {
            showError("Unable to prepare the image capture canvas.");
            return null;
        }

        try {
            context.drawImage(elements.video, 0, 0, width, height);

            const imageData = canvas.toDataURL("image/jpeg", 0.92);

            state.capturedImage = imageData;

            if (elements.image) {
                elements.image.src = imageData;
                setVisible(elements.image, true);
                elements.image.alt = "Captured vehicle camera frame";
            }

            clearError();

            document.dispatchEvent(
                new CustomEvent("gatekeeper:vehicle-frame-captured", {
                    detail: {
                        imageData,
                        width,
                        height
                    }
                })
            );

            return {
                imageData,
                width,
                height,
                canvas
            };
        } catch (error) {
            showError("Unable to capture the image from the camera.");
            console.error("[GateKeeper AI] Frame capture failed.", error);
            return null;
        }
    }

    /**
     * Called by future backend integration when verification finishes.
     *
     * Expected result:
     * {
     *   vehicleNumber: "UP 16 AB 1234",
     *   status: "registered" | "unregistered" | "blacklisted" | "unknown",
     *   message: "Optional status message"
     * }
     *
     * This function does not send network requests.
     */
    function handleVerificationResult(result) {
        if (!result || typeof result !== "object") {
            setLoading(false);
            showError("The vehicle verification result is invalid.");
            return;
        }

        displayVerificationResult(result);
    }

    /**
     * Allows another frontend module to set the loading state
     * before it calls the backend.
     */
    function beginVerification() {
        clearError();
        setLoading(true, "Verifying vehicle...");
    }

    function handleVerificationError(error) {
        setLoading(false);

        showError(
            typeof error === "string"
                ? error
                : "Vehicle verification could not be completed. Please try again."
        );

        updateDecisionUI(DECISION.UNKNOWN, STATUS.UNKNOWN);

        document.dispatchEvent(
            new CustomEvent("gatekeeper:vehicle-verification-error", {
                detail: {
                    message:
                        typeof error === "string"
                            ? error
                            : error?.message || "Verification failed."
                }
            })
        );
    }

    function bindEvents() {
        const elements = getElements();

        if (elements.startButton) {
            elements.startButton.addEventListener("click", () => {
                startCamera();
            });
        }

        if (elements.stopButton) {
            elements.stopButton.addEventListener("click", stopCamera);
            setDisabled(elements.stopButton, true);
        }

        if (elements.captureButton) {
            elements.captureButton.addEventListener("click", captureFrame);
            setDisabled(elements.captureButton, true);
        }

        if (elements.switchButton) {
            elements.switchButton.addEventListener("click", switchCamera);
            setDisabled(elements.switchButton, true);
        }

        if (elements.verifyButton) {
            elements.verifyButton.addEventListener("click", () => {
                if (!state.capturedImage) {
                    showError("Capture a vehicle image before verification.");
                    return;
                }

                document.dispatchEvent(
                    new CustomEvent("gatekeeper:vehicle-verification-request", {
                        detail: {
                            imageData: state.capturedImage
                        }
                    })
                );
            });
        }

        document.addEventListener(
            "gatekeeper:vehicle-result",
            (event) => {
                handleVerificationResult(event.detail);
            }
        );

        document.addEventListener(
            "gatekeeper:vehicle-verification-start",
            beginVerification
        );

        document.addEventListener(
            "gatekeeper:vehicle-verification-error",
            (event) => {
                // Ignore errors emitted by this module itself.
                if (event.detail?.source === "vehicle.js") {
                    return;
                }

                handleVerificationError(event.detail?.message);
            }
        );

        document.addEventListener("visibilitychange", () => {
            if (document.hidden && state.stream) {
                // Release camera hardware when the page becomes hidden.
                stopCamera();
            }
        });

        window.addEventListener("pagehide", stopCamera);

        resetVerificationUI();
        setCameraStatus("Camera stopped", false);
    }

    const VehicleVerification = Object.freeze({
        startCamera,
        stopCamera,
        switchCamera,
        captureFrame,
        normalizeVehicleNumber,
        displayVerificationResult,
        handleVerificationResult,
        beginVerification,
        handleVerificationError,
        resetVerificationUI,

        getState() {
            return {
                cameraActive: Boolean(state.stream),
                isStarting: state.isStarting,
                isVerifying: state.isVerifying,
                capturedImage: state.capturedImage,
                cameraCount: state.cameras.length
            };
        }
    });

    window.GateKeeperVehicle = VehicleVerification;

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", bindEvents, {
            once: true
        });
    } else {
        bindEvents();
    }
})();