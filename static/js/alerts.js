/* ============================================================
   GateKeeper AI - Real-Time Security Alerts
   File: static/js/alerts.js

   Responsibilities:
   - Filter alerts by severity and read/unread status.
   - Mark alerts as read.
   - Update unread alert count.
   - Display toast notifications for new backend-provided alerts.
   - Apply severity-specific CSS classes.
   - Display a safe empty state.
   - Prepare reusable refresh integration without inventing endpoints.

   Requirements:
   - Vanilla JavaScript only.
   - No fake alerts or database logic.
   - No assumed API endpoints.
   ============================================================ */

"use strict";

(() => {
    const MODULE_NAME = "GateKeeperAlerts";

    const ALERT_TYPES = Object.freeze([
        "BLACKLISTED_VEHICLE",
        "UNKNOWN_VEHICLE",
        "EXPIRED_PASS",
        "INVALID_QR",
        "SYSTEM"
    ]);

    const SEVERITY_CLASSES = Object.freeze({
        critical: "alert-severity-critical",
        high: "alert-severity-high",
        medium: "alert-severity-medium",
        low: "alert-severity-low",
        info: "alert-severity-info"
    });

    const SELECTORS = Object.freeze({
        container: [
            "[data-alert-list]",
            "#alerts-list",
            "#alertList"
        ],
        severityFilter: [
            "[data-alert-severity-filter]",
            "#severityFilter"
        ],
        statusFilter: [
            "[data-alert-status-filter]",
            "#alertStatusFilter"
        ],
        unreadCount: [
            "[data-alert-unread-count]",
            "#unreadAlertCount"
        ],
        emptyState: [
            "[data-alert-empty]",
            "#alertsEmptyState"
        ],
        toastContainer: [
            "[data-alert-toast-container]",
            "#alertToastContainer"
        ],
        refreshButton: [
            "[data-alert-refresh]"
        ]
    });

    const state = {
        alerts: [],
        severityFilter: "all",
        statusFilter: "all",
        initialized: false,
        refreshHandler: null,
        toastContainer: null
    };

    /**
     * Find the first matching element from a list of selectors.
     */
    function findElement(selectors, root = document) {
        if (!root || typeof root.querySelector !== "function") {
            return null;
        }

        for (const selector of selectors) {
            const element = root.querySelector(selector);

            if (element) {
                return element;
            }
        }

        return null;
    }

    /**
     * Return a normalized string without executing HTML.
     */
    function normalizeString(value, fallback = "") {
        if (typeof value !== "string") {
            return fallback;
        }

        return value.trim();
    }

    /**
     * Safely normalize an alert severity.
     *
     * Expected severities:
     * critical, high, medium, low, info.
     *
     * Unknown severities receive the neutral "info" class.
     */
    function normalizeSeverity(severity) {
        const normalized = normalizeString(severity, "info")
            .toLowerCase();

        return Object.prototype.hasOwnProperty.call(
            SEVERITY_CLASSES,
            normalized
        )
            ? normalized
            : "info";
    }

    /**
     * Normalize an alert type against the supported types.
     */
    function normalizeAlertType(type) {
        const normalized = normalizeString(type).toUpperCase();

        return ALERT_TYPES.includes(normalized)
            ? normalized
            : "SYSTEM";
    }

    /**
     * Create a normalized alert from trusted application data.
     * Text is always inserted through textContent.
     */
    function normalizeAlert(alert) {
        if (!alert || typeof alert !== "object" || Array.isArray(alert)) {
            return null;
        }

        const id = alert.id;

        if (
            id === undefined ||
            id === null ||
            !["string", "number"].includes(typeof id) ||
            String(id).trim() === ""
        ) {
            return null;
        }

        const title = normalizeString(
            alert.title,
            normalizeAlertType(alert.type).replace(/_/g, " ")
        );

        const message = normalizeString(
            alert.message,
            "No additional details available."
        );

        return {
            id: String(id),
            type: normalizeAlertType(alert.type),
            severity: normalizeSeverity(alert.severity),
            title,
            message,
            timestamp: normalizeString(
                alert.timestamp || alert.created_at
            ),
            read: alert.read === true || alert.is_read === true
        };
    }

    /**
     * Determine whether an alert passes the active filters.
     */
    function matchesFilters(alert) {
        const severityMatches =
            state.severityFilter === "all" ||
            alert.severity === state.severityFilter;

        const statusMatches =
            state.statusFilter === "all" ||
            (state.statusFilter === "read" && alert.read) ||
            (state.statusFilter === "unread" && !alert.read);

        return severityMatches && statusMatches;
    }

    /**
     * Format a supplied timestamp safely.
     * Invalid or missing dates are not fabricated.
     */
    function formatTimestamp(timestamp) {
        if (!timestamp) {
            return "";
        }

        const date = new Date(timestamp);

        if (Number.isNaN(date.getTime())) {
            return "";
        }

        return new Intl.DateTimeFormat(undefined, {
            dateStyle: "medium",
            timeStyle: "short"
        }).format(date);
    }

    /**
     * Create an element using textContent for user/backend text.
     */
    function createTextElement(tagName, className, text) {
        const element = document.createElement(tagName);

        if (className) {
            element.className = className;
        }

        element.textContent = text;

        return element;
    }

    /**
     * Create an alert card without injecting HTML.
     */
    function createAlertElement(alert) {
        const card = document.createElement("article");

        card.classList.add(
            "security-alert",
            `severity-${alert.severity}`,
            SEVERITY_CLASSES[alert.severity]
        );

        card.dataset.alertId = alert.id;
        card.dataset.alertSeverity = alert.severity;
        card.dataset.alertType = alert.type;
        card.dataset.alertRead = String(alert.read);

        if (alert.read) {
            card.classList.add("is-read");
        } else {
            card.classList.add("is-unread");
        }

        const header = document.createElement("div");
        header.className = "security-alert-header";

        const heading = createTextElement(
            "h3",
            "security-alert-title",
            alert.title
        );

        const severityLabel = createTextElement(
            "span",
            `security-alert-severity ${SEVERITY_CLASSES[alert.severity]}`,
            alert.severity.toUpperCase()
        );

        header.append(heading, severityLabel);

        const typeLabel = createTextElement(
            "p",
            "security-alert-type",
            alert.type.replace(/_/g, " ")
        );

        const message = createTextElement(
            "p",
            "security-alert-message",
            alert.message
        );

        card.append(header, typeLabel, message);

        const timestamp = formatTimestamp(alert.timestamp);

        if (timestamp) {
            const time = document.createElement("time");
            time.className = "security-alert-timestamp";
            time.dateTime = alert.timestamp;
            time.textContent = timestamp;
            card.appendChild(time);
        }

        const footer = document.createElement("div");
        footer.className = "security-alert-footer";

        const status = createTextElement(
            "span",
            "security-alert-read-status",
            alert.read ? "Read" : "Unread"
        );

        footer.appendChild(status);

        if (!alert.read) {
            const markReadButton = document.createElement("button");

            markReadButton.type = "button";
            markReadButton.className = "btn btn-sm btn-outline-primary";
            markReadButton.dataset.alertMarkRead = alert.id;
            markReadButton.textContent = "Mark as read";
            markReadButton.setAttribute(
                "aria-label",
                `Mark alert ${alert.title} as read`
            );

            footer.appendChild(markReadButton);
        }

        card.appendChild(footer);

        return card;
    }

    /**
     * Update the unread count in the interface.
     */
    function updateUnreadCount() {
        const countElement = findElement(SELECTORS.unreadCount);

        if (!countElement) {
            return;
        }

        const unreadCount = state.alerts.filter(
            alert => !alert.read
        ).length;

        countElement.textContent = String(unreadCount);
        countElement.dataset.unreadCount = String(unreadCount);
        countElement.setAttribute(
            "aria-label",
            `${unreadCount} unread security alert${unreadCount === 1 ? "" : "s"}`
        );

        countElement.classList.toggle(
            "has-unread-alerts",
            unreadCount > 0
        );
    }

    /**
     * Display or hide the empty state.
     */
    function updateEmptyState(isEmpty) {
        const emptyElement = findElement(SELECTORS.emptyState);

        if (emptyElement) {
            emptyElement.hidden = !isEmpty;
        }
    }

    /**
     * Render all alerts that match the active filters.
     */
    function renderAlerts() {
        const container = findElement(SELECTORS.container);

        updateUnreadCount();

        if (!container) {
            return;
        }

        const visibleAlerts = state.alerts.filter(matchesFilters);
        const fragment = document.createDocumentFragment();

        visibleAlerts.forEach(alert => {
            fragment.appendChild(createAlertElement(alert));
        });

        container.replaceChildren(fragment);

        updateEmptyState(visibleAlerts.length === 0);

        container.setAttribute(
            "aria-live",
            "polite"
        );
    }

    /**
     * Change the severity filter.
     */
    function setSeverityFilter(severity) {
        const normalized = normalizeString(severity, "all").toLowerCase();

        state.severityFilter =
            normalized === "all" ||
            Object.prototype.hasOwnProperty.call(
                SEVERITY_CLASSES,
                normalized
            )
                ? normalized
                : "all";

        renderAlerts();
    }

    /**
     * Change the read/unread filter.
     */
    function setStatusFilter(status) {
        const normalized = normalizeString(status, "all").toLowerCase();

        state.statusFilter = [
            "all",
            "read",
            "unread"
        ].includes(normalized)
            ? normalized
            : "all";

        renderAlerts();
    }

    /**
     * Mark a specific alert as read.
     *
     * This updates frontend state only. Persisting the change is the
     * responsibility of a future backend integration.
     */
    function markAsRead(alertId) {
        if (alertId === undefined || alertId === null) {
            return false;
        }

        const id = String(alertId);

        const alert = state.alerts.find(
            item => item.id === id
        );

        if (!alert || alert.read) {
            return false;
        }

        alert.read = true;

        renderAlerts();

        document.dispatchEvent(
            new CustomEvent("gatekeeper:alert-read", {
                detail: {
                    id: alert.id,
                    type: alert.type
                }
            })
        );

        return true;
    }

    /**
     * Create or find the toast container.
     */
    function getToastContainer() {
        if (state.toastContainer && state.toastContainer.isConnected) {
            return state.toastContainer;
        }

        state.toastContainer = findElement(
            SELECTORS.toastContainer
        );

        if (state.toastContainer) {
            return state.toastContainer;
        }

        const container = document.createElement("div");

        container.className = "security-alert-toast-container";
        container.dataset.alertToastContainer = "";
        container.setAttribute("aria-live", "polite");
        container.setAttribute("aria-atomic", "false");

        document.body.appendChild(container);

        state.toastContainer = container;

        return container;
    }

    /**
     * Display a toast for a real alert supplied by integration code.
     * No toast is generated automatically for initial or fake data.
     */
    function showToast(alertData) {
        const alert = normalizeAlert(alertData);

        if (!alert) {
            return false;
        }

        const container = getToastContainer();
        const toast = document.createElement("div");

        toast.classList.add(
            "security-alert-toast",
            `severity-${alert.severity}`,
            SEVERITY_CLASSES[alert.severity]
        );

        toast.setAttribute("role", "status");

        const title = createTextElement(
            "strong",
            "security-alert-toast-title",
            alert.title
        );

        const message = createTextElement(
            "span",
            "security-alert-toast-message",
            alert.message
        );

        const closeButton = document.createElement("button");

        closeButton.type = "button";
        closeButton.className = "security-alert-toast-close";
        closeButton.textContent = "×";
        closeButton.setAttribute("aria-label", "Dismiss notification");

        closeButton.addEventListener("click", () => {
            toast.remove();
        });

        toast.append(title, message, closeButton);
        container.appendChild(toast);

        return true;
    }

    /**
     * Receive alert data from a future backend integration.
     *
     * Supported usage:
     *   GateKeeperAlerts.setAlerts(alertArray);
     *   GateKeeperAlerts.addAlert(newAlert);
     *
     * The source of the data is deliberately not assumed here.
     */
    function setAlerts(alertData, options = {}) {
        if (!Array.isArray(alertData)) {
            console.warn(
                `[${MODULE_NAME}] Expected an array of alerts.`
            );

            return;
        }

        const previousIds = new Set(
            state.alerts.map(alert => alert.id)
        );

        const normalizedAlerts = alertData
            .map(normalizeAlert)
            .filter(Boolean);

        const uniqueAlerts = new Map();

        normalizedAlerts.forEach(alert => {
            uniqueAlerts.set(alert.id, alert);
        });

        state.alerts = Array.from(uniqueAlerts.values());

        if (options.notifyNew === true) {
            state.alerts.forEach(alert => {
                if (!previousIds.has(alert.id)) {
                    showToast(alert);
                }
            });
        }

        renderAlerts();
    }

    /**
     * Add a new alert provided by an integration.
     * Duplicate IDs are not added again.
     */
    function addAlert(alertData, options = {}) {
        const alert = normalizeAlert(alertData);

        if (!alert) {
            return false;
        }

        const existingIndex = state.alerts.findIndex(
            item => item.id === alert.id
        );

        if (existingIndex !== -1) {
            state.alerts[existingIndex] = {
                ...state.alerts[existingIndex],
                ...alert
            };
        } else {
            state.alerts.unshift(alert);
        }

        renderAlerts();

        if (
            options.notify === true &&
            existingIndex === -1
        ) {
            showToast(alert);
        }

        document.dispatchEvent(
            new CustomEvent("gatekeeper:alert-received", {
                detail: {
                    id: alert.id,
                    type: alert.type,
                    severity: alert.severity
                }
            })
        );

        return true;
    }

    /**
     * Remove an alert from the current frontend state.
     */
    function removeAlert(alertId) {
        if (alertId === undefined || alertId === null) {
            return false;
        }

        const originalLength = state.alerts.length;

        state.alerts = state.alerts.filter(
            alert => alert.id !== String(alertId)
        );

        if (state.alerts.length === originalLength) {
            return false;
        }

        renderAlerts();

        return true;
    }

    /**
     * Register an optional refresh callback.
     *
     * No endpoint, polling interval, or network request is assumed.
     * An integration can provide its own function to retrieve data.
     */
    function setRefreshHandler(handler) {
        state.refreshHandler =
            typeof handler === "function" ? handler : null;
    }

    /**
     * Request a refresh only when integration code has supplied
     * a refresh handler.
     */
    async function refresh() {
        if (!state.refreshHandler) {
            return null;
        }

        try {
            const result = await state.refreshHandler();

            if (Array.isArray(result)) {
                setAlerts(result);
            }

            return result;
        } catch (error) {
            console.error(
                `[${MODULE_NAME}] Unable to refresh alerts.`,
                error
            );

            document.dispatchEvent(
                new CustomEvent("gatekeeper:alert-refresh-error", {
                    detail: {
                        message: "Unable to refresh security alerts."
                    }
                })
            );

            return null;
        }
    }

    /**
     * Bind filters and actions using delegated event handling.
     */
    function initialize() {
        if (state.initialized) {
            renderAlerts();
            return;
        }

        const severityFilter = findElement(
            SELECTORS.severityFilter
        );

        const statusFilter = findElement(
            SELECTORS.statusFilter
        );

        if (severityFilter) {
            severityFilter.addEventListener("change", event => {
                setSeverityFilter(event.target.value);
            });
        }

        if (statusFilter) {
            statusFilter.addEventListener("change", event => {
                setStatusFilter(event.target.value);
            });
        }

        const container = findElement(SELECTORS.container);

        if (container) {
            container.addEventListener("click", event => {
                const button = event.target.closest(
                    "[data-alert-mark-read]"
                );

                if (!button || !container.contains(button)) {
                    return;
                }

                markAsRead(button.dataset.alertMarkRead);
            });
        }

        const refreshButton = findElement(
            SELECTORS.refreshButton
        );

        if (refreshButton) {
            refreshButton.addEventListener("click", () => {
                void refresh();
            });
        }

        state.initialized = true;

        renderAlerts();
    }

    /**
     * Public API for frontend and future backend integration.
     */
    const api = Object.freeze({
        initialize,
        render: renderAlerts,
        setAlerts,
        addAlert,
        removeAlert,
        markAsRead,
        setSeverityFilter,
        setStatusFilter,
        updateUnreadCount,
        showToast,
        setRefreshHandler,
        refresh,

        getAlerts() {
            return state.alerts.map(alert => ({ ...alert }));
        },

        getUnreadCount() {
            return state.alerts.filter(
                alert => !alert.read
            ).length;
        },

        getSupportedTypes() {
            return [...ALERT_TYPES];
        }
    });

    window.GateKeeperAlerts = api;

    if (document.readyState === "loading") {
        document.addEventListener(
            "DOMContentLoaded",
            initialize,
            { once: true }
        );
    } else {
        initialize();
    }
})();