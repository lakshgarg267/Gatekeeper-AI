/**
 * GateKeeper AI - Global JavaScript
 * File: static/js/main.js
 *
 * Reusable frontend functionality for the Flask + Bootstrap 5 application.
 * Uses vanilla JavaScript and does not assume any backend API endpoints.
 */

(function () {
    "use strict";

    /**
     * Safely execute code after the DOM is ready.
     */
    function onDOMReady(callback) {
        if (typeof callback !== "function") {
            return;
        }

        if (document.readyState === "loading") {
            document.addEventListener("DOMContentLoaded", callback, {
                once: true
            });
        } else {
            callback();
        }
    }

    /**
     * Safely find an element by ID.
     */
    function getElement(id) {
        if (typeof id !== "string" || !id.trim()) {
            return null;
        }

        return document.getElementById(id);
    }

    /**
     * Safely select multiple elements.
     */
    function getElements(selector, parent) {
        if (typeof selector !== "string" || !selector.trim()) {
            return [];
        }

        try {
            return Array.from(
                (parent || document).querySelectorAll(selector)
            );
        } catch (error) {
            console.warn("GateKeeper AI: Invalid selector.", error);
            return [];
        }
    }

    /**
     * Initialize Bootstrap tooltips.
     */
    function initializeTooltips() {
        if (
            typeof window.bootstrap === "undefined" ||
            typeof window.bootstrap.Tooltip !== "function"
        ) {
            return;
        }

        getElements('[data-bs-toggle="tooltip"]').forEach(function (element) {
            try {
                if (!window.bootstrap.Tooltip.getInstance(element)) {
                    new window.bootstrap.Tooltip(element);
                }
            } catch (error) {
                console.warn(
                    "GateKeeper AI: Could not initialize tooltip.",
                    error
                );
            }
        });
    }

    /**
     * Initialize Bootstrap popovers.
     */
    function initializePopovers() {
        if (
            typeof window.bootstrap === "undefined" ||
            typeof window.bootstrap.Popover !== "function"
        ) {
            return;
        }

        getElements('[data-bs-toggle="popover"]').forEach(function (element) {
            try {
                if (!window.bootstrap.Popover.getInstance(element)) {
                    new window.bootstrap.Popover(element);
                }
            } catch (error) {
                console.warn(
                    "GateKeeper AI: Could not initialize popover.",
                    error
                );
            }
        });
    }

    /**
     * Toggle the mobile sidebar.
     *
     * Supported optional selectors:
     *   #sidebar
     *   #sidebarToggle
     *   #sidebarOverlay
     *
     * Supported optional classes:
     *   .sidebar
     *   .sidebar-toggle
     *   .sidebar-overlay
     */
    function initializeSidebar() {
        var sidebar =
            getElement("sidebar") || getElements(".sidebar")[0];

        var toggleButton =
            getElement("sidebarToggle") ||
            getElements(".sidebar-toggle")[0];

        var overlay =
            getElement("sidebarOverlay") ||
            getElements(".sidebar-overlay")[0];

        if (!sidebar || !toggleButton) {
            return;
        }

        function isMobile() {
            return window.matchMedia("(max-width: 991.98px)").matches;
        }

        function setSidebarOpen(isOpen) {
            sidebar.classList.toggle("show", isOpen);
            sidebar.classList.toggle("sidebar-open", isOpen);

            toggleButton.setAttribute(
                "aria-expanded",
                String(isOpen)
            );

            if (overlay) {
                overlay.classList.toggle("show", isOpen);
                overlay.hidden = !isOpen;
            }

            if (isMobile()) {
                document.body.classList.toggle(
                    "sidebar-open",
                    isOpen
                );
            }
        }

        toggleButton.addEventListener("click", function (event) {
            event.preventDefault();

            var currentlyOpen =
                sidebar.classList.contains("show") ||
                sidebar.classList.contains("sidebar-open");

            setSidebarOpen(!currentlyOpen);
        });

        if (overlay) {
            overlay.addEventListener("click", function () {
                setSidebarOpen(false);
            });
        }

        document.addEventListener("keydown", function (event) {
            if (event.key === "Escape" && isMobile()) {
                setSidebarOpen(false);
            }
        });

        window.addEventListener("resize", function () {
            if (!isMobile()) {
                setSidebarOpen(false);
            }
        });

        getElements("a", sidebar).forEach(function (link) {
            link.addEventListener("click", function () {
                if (isMobile()) {
                    setSidebarOpen(false);
                }
            });
        });
    }

    /**
     * Automatically hide flash messages.
     *
     * Supports Flask flash message containers such as:
     *   #flashMessages
     *   .flash-message
     *   .alert[data-auto-dismiss]
     *
     * Set data-auto-dismiss="false" to prevent automatic dismissal.
     * Set data-dismiss-delay="5000" to customize the delay in milliseconds.
     */
    function initializeFlashMessages() {
        var messages = getElements(
            "#flashMessages .alert, " +
            ".flash-message, " +
            ".alert[data-auto-dismiss]"
        );

        messages.forEach(function (message) {
            if (
                message.dataset.autoDismiss === "false" ||
                message.dataset.autoDismiss === "off"
            ) {
                return;
            }

            var delay = Number(message.dataset.dismissDelay);

            if (!Number.isFinite(delay) || delay < 0) {
                delay = 5000;
            }

            if (delay === 0) {
                return;
            }

            window.setTimeout(function () {
                if (!message.isConnected) {
                    return;
                }

                if (
                    typeof window.bootstrap !== "undefined" &&
                    typeof window.bootstrap.Alert === "function"
                ) {
                    try {
                        var alertInstance =
                            window.bootstrap.Alert.getOrCreateInstance(
                                message
                            );

                        alertInstance.close();
                        return;
                    } catch (error) {
                        // Fall back to a simple DOM removal.
                    }
                }

                message.style.transition =
                    "opacity 250ms ease";

                message.style.opacity = "0";

                window.setTimeout(function () {
                    if (message.isConnected) {
                        message.remove();
                    }
                }, 300);
            }, delay);
        });
    }

    /**
     * Show or hide a password field.
     *
     * Supported button attributes:
     *   data-password-toggle
     *   data-target="#password"
     *
     * Alternatively, use:
     *   #togglePassword
     *   #password
     *
     * Optional icons can use:
     *   [data-password-icon]
     */
    function initializePasswordToggle() {
        var toggleButtons = getElements(
            "[data-password-toggle], " +
            "#togglePassword, " +
            ".toggle-password"
        );

        toggleButtons.forEach(function (button) {
            if (button.dataset.passwordToggleInitialized === "true") {
                return;
            }

            button.dataset.passwordToggleInitialized = "true";

            button.addEventListener("click", function (event) {
                event.preventDefault();

                var targetSelector = button.getAttribute("data-target");
                var passwordField = null;

                if (targetSelector) {
                    try {
                        passwordField =
                            document.querySelector(targetSelector);
                    } catch (error) {
                        passwordField = null;
                    }
                }

                if (!passwordField) {
                    var targetId =
                        button.getAttribute("aria-controls") ||
                        button.getAttribute("data-password-target");

                    if (targetId) {
                        passwordField = getElement(
                            targetId.replace(/^#/, "")
                        );
                    }
                }

                if (!passwordField && button.id === "togglePassword") {
                    passwordField = getElement("password");
                }

                if (!passwordField) {
                    var wrapper = button.closest(
                        ".password-wrapper, .input-group"
                    );

                    if (wrapper) {
                        passwordField = wrapper.querySelector(
                            'input[type="password"], input[type="text"]'
                        );
                    }
                }

                if (
                    !passwordField ||
                    passwordField.tagName !== "INPUT"
                ) {
                    return;
                }

                var isPassword =
                    passwordField.type === "password";

                passwordField.type = isPassword ? "text" : "password";

                button.setAttribute(
                    "aria-pressed",
                    String(isPassword)
                );

                button.setAttribute(
                    "aria-label",
                    isPassword ? "Hide password" : "Show password"
                );

                var icon = button.querySelector(
                    "[data-password-icon]"
                );

                if (icon) {
                    icon.classList.toggle("password-visible", isPassword);
                    icon.classList.toggle("password-hidden", !isPassword);
                }
            });
        });
    }

    /**
     * Confirm destructive actions before continuing.
     *
     * Supported:
     *   <button data-confirm="Delete this record?">
     *   <form data-confirm="Are you sure?">
     *   <a href="/example" data-confirm="Continue?">
     *
     * Forms are submitted normally after confirmation.
     * No backend endpoint is assumed.
     */
    function initializeConfirmations() {
        getElements("[data-confirm]").forEach(function (element) {
            if (element.dataset.confirmInitialized === "true") {
                return;
            }

            element.dataset.confirmInitialized = "true";

            var confirmationMessage =
                element.getAttribute("data-confirm") ||
                "Are you sure you want to continue?";

            if (element.tagName === "FORM") {
                element.addEventListener("submit", function (event) {
                    if (!window.confirm(confirmationMessage)) {
                        event.preventDefault();
                    }
                });

                return;
            }

            element.addEventListener("click", function (event) {
                if (!window.confirm(confirmationMessage)) {
                    event.preventDefault();
                    event.stopPropagation();
                }
            });
        });

        // Support common destructive-action buttons.
        getElements("[data-confirm-action]").forEach(function (element) {
            if (element.dataset.confirmActionInitialized === "true") {
                return;
            }

            element.dataset.confirmActionInitialized = "true";

            element.addEventListener("click", function (event) {
                var message =
                    element.getAttribute("data-confirm-action") ||
                    "Are you sure you want to perform this action?";

                if (!window.confirm(message)) {
                    event.preventDefault();
                    event.stopPropagation();
                }
            });
        });
    }

    /**
     * Generic loading-button behavior.
     *
     * Add data-loading-text="Processing..." to a button.
     * Buttons inside forms automatically enter the loading state
     * when the form is submitted, unless confirmation is cancelled.
     *
     * Buttons can also use data-loading-button.
     */
    function initializeLoadingButtons() {
        function setLoading(button, loadingText) {
            if (!button || button.disabled) {
                return;
            }

            if (button.dataset.loadingActive === "true") {
                return;
            }

            button.dataset.loadingActive = "true";
            button.dataset.originalHtml = button.innerHTML;
            button.dataset.originalDisabled = String(button.disabled);

            button.disabled = true;
            button.setAttribute("aria-busy", "true");

            var text =
                loadingText ||
                button.getAttribute("data-loading-text") ||
                "Loading...";

            var spinner = document.createElement("span");

            spinner.className =
                "spinner-border spinner-border-sm me-2";

            spinner.setAttribute("role", "status");
            spinner.setAttribute("aria-hidden", "true");

            button.replaceChildren(spinner);
            button.appendChild(document.createTextNode(text));
        }

        function resetLoading(button) {
            if (
                !button ||
                button.dataset.loadingActive !== "true"
            ) {
                return;
            }

            button.innerHTML = button.dataset.originalHtml || "";
            button.disabled =
                button.dataset.originalDisabled === "true";

            button.removeAttribute("aria-busy");

            delete button.dataset.loadingActive;
            delete button.dataset.originalHtml;
            delete button.dataset.originalDisabled;
        }

        getElements("form").forEach(function (form) {
            form.addEventListener("submit", function (event) {
                if (event.defaultPrevented) {
                    return;
                }

                var submitter = event.submitter;

                if (
                    !submitter &&
                    document.activeElement &&
                    document.activeElement.form === form
                ) {
                    submitter = document.activeElement;
                }

                if (
                    submitter &&
                    submitter.matches(
                        'button[type="submit"], ' +
                        'input[type="submit"], ' +
                        'button:not([type]), ' +
                        "[data-loading-button]"
                    )
                ) {
                    setLoading(
                        submitter,
                        submitter.getAttribute("data-loading-text")
                    );
                }
            });
        });

        getElements("[data-loading-button]").forEach(function (button) {
            if (button.closest("form")) {
                return;
            }

            button.addEventListener("click", function () {
                setLoading(
                    button,
                    button.getAttribute("data-loading-text")
                );
            });
        });

        // Expose helpers for manually controlled asynchronous operations.
        window.GateKeeperUI = window.GateKeeperUI || {};

        window.GateKeeperUI.setButtonLoading = setLoading;
        window.GateKeeperUI.resetButtonLoading = resetLoading;
    }

    /**
     * Update elements containing the current year.
     *
     * Supported:
     *   #currentYear
     *   [data-current-year]
     */
    function initializeCurrentYear() {
        var year = String(new Date().getFullYear());

        var yearElement = getElement("currentYear");

        if (yearElement) {
            yearElement.textContent = year;
        }

        getElements("[data-current-year]").forEach(function (element) {
            element.textContent = year;
        });
    }

    /**
     * Display a Bootstrap toast notification.
     *
     * Usage:
     *   GateKeeperUI.notify("Visitor registered successfully", "success");
     *   GateKeeperUI.notify("Unable to verify vehicle", "danger", 6000);
     *
     * Supported types:
     *   success, danger, warning, info, primary
     *
     * Uses Bootstrap Toast when available and a simple fallback otherwise.
     * Notification content is inserted as text, never interpreted as HTML.
     */
    function initializeNotifications() {
        window.GateKeeperUI = window.GateKeeperUI || {};

        window.GateKeeperUI.notify = function (
            message,
            type,
            duration
        ) {
            if (
                typeof message !== "string" ||
                !message.trim()
            ) {
                return null;
            }

            var allowedTypes = [
                "success",
                "danger",
                "warning",
                "info",
                "primary"
            ];

            type = allowedTypes.indexOf(type) !== -1
                ? type
                : "info";

            duration = Number(duration);

            if (!Number.isFinite(duration) || duration < 0) {
                duration = 4000;
            }

            var container =
                getElement("toastContainer") ||
                getElement("notificationContainer");

            if (!container) {
                container = document.createElement("div");

                container.id = "toastContainer";
                container.className =
                    "toast-container position-fixed top-0 end-0 p-3";

                container.style.zIndex = "1090";

                document.body.appendChild(container);
            }

            var toast = document.createElement("div");

            toast.className =
                "toast align-items-center border-0 text-bg-" + type;

            toast.setAttribute("role", "status");
            toast.setAttribute("aria-live", "polite");
            toast.setAttribute("aria-atomic", "true");

            var layout = document.createElement("div");
            layout.className = "d-flex";

            var body = document.createElement("div");
            body.className = "toast-body";
            body.textContent = message;

            var closeButton = document.createElement("button");

            closeButton.type = "button";
            closeButton.className = "btn-close btn-close-white me-2 m-auto";
            closeButton.setAttribute("aria-label", "Close");

            if (
                typeof window.bootstrap !== "undefined" &&
                typeof window.bootstrap.Toast === "function"
            ) {
                closeButton.setAttribute(
                    "data-bs-dismiss",
                    "toast"
                );
            } else {
                closeButton.addEventListener("click", function () {
                    toast.remove();
                });
            }

            layout.appendChild(body);
            layout.appendChild(closeButton);
            toast.appendChild(layout);
            container.appendChild(toast);

            if (
                typeof window.bootstrap !== "undefined" &&
                typeof window.bootstrap.Toast === "function"
            ) {
                var toastInstance = new window.bootstrap.Toast(toast, {
                    autohide: duration > 0,
                    delay: duration
                });

                toast.addEventListener("hidden.bs.toast", function () {
                    toast.remove();
                }, { once: true });

                toastInstance.show();

                return toast;
            }

            toast.style.display = "block";
            toast.style.opacity = "1";
            toast.style.padding = "0.75rem 1rem";
            toast.style.marginBottom = "0.5rem";
            toast.style.borderRadius = "0.375rem";

            if (duration > 0) {
                window.setTimeout(function () {
                    if (toast.isConnected) {
                        toast.remove();
                    }
                }, duration);
            }

            return toast;
        };
    }

    /**
     * Initialize reusable functionality after the DOM is ready.
     */
    onDOMReady(function () {
        initializeTooltips();
        initializePopovers();
        initializeSidebar();
        initializeFlashMessages();
        initializePasswordToggle();
        initializeConfirmations();
        initializeLoadingButtons();
        initializeCurrentYear();
        initializeNotifications();
    });

})();