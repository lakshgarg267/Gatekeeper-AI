/* =========================================================
   GateKeeper AI - Dashboard JavaScript
   File: static/js/dashboard.js

   Features:
   - Animated statistics
   - System status indicators
   - Reusable Chart.js initialization
   - Entries / exits chart
   - Visitor trend chart
   - Verification methods chart
   - Security alerts chart

   Requirements:
   - Vanilla JavaScript
   - Chart.js loaded before this file
   - Chart data supplied through HTML data attributes
     or Jinja-generated JSON
   - No backend requests or fabricated business data
========================================================= */

"use strict";

(() => {
    const Dashboard = {};

    /* -----------------------------------------------------
       Helpers
    ----------------------------------------------------- */

    /**
     * Safely parse JSON data.
     */
    function parseJSON(value, fallback = []) {
        if (value === null || value === undefined || value === "") {
            return fallback;
        }

        if (typeof value !== "string") {
            return value;
        }

        try {
            return JSON.parse(value);
        } catch (error) {
            console.warn("GateKeeper AI: Invalid dashboard JSON data.", error);
            return fallback;
        }
    }

    /**
     * Read JSON data from an element's data attribute.
     */
    function readData(element, ...keys) {
        for (const key of keys) {
            if (!element || !element.dataset) {
                continue;
            }

            const value = element.dataset[key];

            if (value !== undefined && value !== "") {
                return parseJSON(value, []);
            }
        }

        return [];
    }

    /**
     * Return a safe array.
     */
    function asArray(value) {
        return Array.isArray(value) ? value : [];
    }

    /**
     * Convert a value to a finite number.
     */
    function toNumber(value) {
        if (typeof value === "number" && Number.isFinite(value)) {
            return value;
        }

        if (typeof value === "string" && value.trim() !== "") {
            const number = Number(value);

            if (Number.isFinite(number)) {
                return number;
            }
        }

        return 0;
    }

    /**
     * Read an optional JSON script element.
     *
     * Example:
     * <script id="dashboard-chart-data" type="application/json">
     *   {"entriesExits":{"labels":[],"entries":[],"exits":[]}}
     * </script>
     */
    function readJSONScript(id) {
        const element = document.getElementById(id);

        if (!element) {
            return {};
        }

        const parsed = parseJSON(element.textContent, {});

        return parsed && typeof parsed === "object" && !Array.isArray(parsed)
            ? parsed
            : {};
    }

    /**
     * Read chart configuration from a canvas.
     *
     * Supported attributes:
     * data-labels
     * data-values
     * data-entries
     * data-exits
     * data-chart-data
     *
     * JSON arrays and objects are supported.
     */
    function getCanvasData(canvas, chartKey) {
        const globalData = readJSONScript("dashboard-chart-data");
        const alternateGlobalData = readJSONScript("chart-data");

        const chartData = {
            ...alternateGlobalData,
            ...globalData
        };

        const configuredData = chartData[chartKey] || {};

        const elementData = readData(
            canvas,
            "chartData",
            "data"
        );

        const source = (
            elementData &&
            typeof elementData === "object" &&
            !Array.isArray(elementData)
        )
            ? elementData
            : {};

        return {
            ...configuredData,
            ...source,

            labels: readData(canvas, "labels").length
                ? readData(canvas, "labels")
                : (
                    source.labels !== undefined
                        ? source.labels
                        : configuredData.labels
                ),

            values: readData(canvas, "values").length
                ? readData(canvas, "values")
                : (
                    source.values !== undefined
                        ? source.values
                        : configuredData.values
                ),

            entries: readData(canvas, "entries").length
                ? readData(canvas, "entries")
                : (
                    source.entries !== undefined
                        ? source.entries
                        : configuredData.entries
                ),

            exits: readData(canvas, "exits").length
                ? readData(canvas, "exits")
                : (
                    source.exits !== undefined
                        ? source.exits
                        : configuredData.exits
                )
        };
    }

    /* -----------------------------------------------------
       1. Animate Dashboard Statistics
    ----------------------------------------------------- */

    /**
     * Animate numeric values without inventing statistics.
     *
     * Supported markup:
     * <span class="stat-number" data-count="125">125</span>
     *
     * Optional:
     * data-duration="1000"
     * data-decimals="0"
     * data-prefix=""
     * data-suffix=""
     *
     * Values must be provided by the backend or HTML.
     */
    Dashboard.animateStatistics = function (root = document) {
        const selectors = [
            "[data-count]",
            ".stat-number[data-value]",
            ".counter[data-value]",
            "[data-stat-value]"
        ].join(",");

        const elements = root.querySelectorAll(selectors);

        elements.forEach((element) => {
            if (element.dataset.animationInitialized === "true") {
                return;
            }

            const rawTarget =
                element.dataset.count ??
                element.dataset.value ??
                element.dataset.statValue;

            if (
                rawTarget === undefined ||
                rawTarget.trim() === ""
            ) {
                return;
            }

            const target = Number(rawTarget);

            if (!Number.isFinite(target)) {
                return;
            }

            element.dataset.animationInitialized = "true";

            const duration = Math.max(
                0,
                toNumber(element.dataset.duration || 1000)
            );

            const decimals = Math.min(
                10,
                Math.max(
                    0,
                    Math.floor(
                        toNumber(element.dataset.decimals || 0)
                    )
                )
            );

            const prefix = element.dataset.prefix || "";
            const suffix = element.dataset.suffix || "";

            const formatter = new Intl.NumberFormat(undefined, {
                minimumFractionDigits: decimals,
                maximumFractionDigits: decimals
            });

            const renderValue = (value) => {
                element.textContent =
                    prefix + formatter.format(value) + suffix;
            };

            if (
                duration === 0 ||
                typeof window.requestAnimationFrame !== "function"
            ) {
                renderValue(target);
                return;
            }

            const startTime = performance.now();

            const initialValue = Number(
                element.dataset.initialValue || 0
            );

            const startValue = Number.isFinite(initialValue)
                ? initialValue
                : 0;

            const animate = (currentTime) => {
                const elapsed = currentTime - startTime;
                const progress = Math.min(elapsed / duration, 1);

                // Ease-out cubic.
                const easedProgress = 1 - Math.pow(1 - progress, 3);

                const currentValue =
                    startValue +
                    (target - startValue) * easedProgress;

                renderValue(currentValue);

                if (progress < 1) {
                    window.requestAnimationFrame(animate);
                } else {
                    renderValue(target);
                }
            };

            renderValue(startValue);
            window.requestAnimationFrame(animate);
        });
    };

    /* -----------------------------------------------------
       2. System Status Indicators
    ----------------------------------------------------- */

    /**
     * Update indicators using status values already present
     * in the HTML. This function does not make network requests.
     *
     * Supported markup:
     * <span data-system-status="online">Online</span>
     *
     * Or:
     * <span data-system-status data-status="offline"></span>
     *
     * Supported statuses:
     * online, offline, warning, error, maintenance, unknown
     */
    Dashboard.updateSystemStatus = function (root = document) {
        const indicators = root.querySelectorAll(
            "[data-system-status]"
        );

        const validStatuses = new Set([
            "online",
            "offline",
            "warning",
            "error",
            "maintenance",
            "unknown"
        ]);

        indicators.forEach((indicator) => {
            const status = String(
                indicator.dataset.status ||
                indicator.dataset.systemStatus ||
                "unknown"
            ).trim().toLowerCase();

            const normalizedStatus = validStatuses.has(status)
                ? status
                : "unknown";

            indicator.dataset.status = normalizedStatus;

            indicator.classList.remove(
                "status-online",
                "status-offline",
                "status-warning",
                "status-error",
                "status-maintenance",
                "status-unknown"
            );

            indicator.classList.add(
                `status-${normalizedStatus}`
            );

            indicator.setAttribute(
                "aria-label",
                `System status: ${normalizedStatus}`
            );

            const dot = indicator.querySelector(
                "[data-status-dot]"
            );

            if (dot) {
                dot.classList.remove(
                    "bg-success",
                    "bg-danger",
                    "bg-warning",
                    "bg-secondary",
                    "bg-info"
                );

                const colorClasses = {
                    online: "bg-success",
                    offline: "bg-danger",
                    warning: "bg-warning",
                    error: "bg-danger",
                    maintenance: "bg-info",
                    unknown: "bg-secondary"
                };

                dot.classList.add(colorClasses[normalizedStatus]);
            }

            const label = indicator.querySelector(
                "[data-status-label]"
            );

            if (label) {
                label.textContent =
                    normalizedStatus.charAt(0).toUpperCase() +
                    normalizedStatus.slice(1);
            }
        });
    };

    /* -----------------------------------------------------
       3. Reusable Chart Initialization Helpers
    ----------------------------------------------------- */

    Dashboard.charts = new Map();

    /**
     * Check whether Chart.js is available.
     */
    Dashboard.isChartAvailable = function () {
        return typeof window.Chart === "function";
    };

    /**
     * Destroy an existing chart instance for a canvas.
     */
    Dashboard.destroyChart = function (canvas) {
        if (!canvas) {
            return;
        }

        const existing = Dashboard.charts.get(canvas);

        if (existing && typeof existing.destroy === "function") {
            existing.destroy();
        }

        Dashboard.charts.delete(canvas);

        if (Dashboard.isChartAvailable()) {
            const registeredChart = window.Chart.getChart?.(canvas);

            if (registeredChart) {
                registeredChart.destroy();
            }
        }
    };

    /**
     * Create or replace a chart safely.
     */
    Dashboard.createChart = function (
        canvas,
        type,
        data,
        options = {}
    ) {
        if (!canvas || typeof canvas.getContext !== "function") {
            return null;
        }

        if (!Dashboard.isChartAvailable()) {
            return null;
        }

        const context = canvas.getContext("2d");

        if (!context) {
            return null;
        }

        Dashboard.destroyChart(canvas);

        const defaultOptions = {
            responsive: true,
            maintainAspectRatio: false,
            animation: {
                duration: 700
            },
            plugins: {
                legend: {
                    display: true,
                    position: "bottom"
                },
                tooltip: {
                    enabled: true
                }
            }
        };

        const config = {
            type,
            data: data || {
                labels: [],
                datasets: []
            },
            options: {
                ...defaultOptions,
                ...options,
                plugins: {
                    ...defaultOptions.plugins,
                    ...(options.plugins || {})
                }
            }
        };

        try {
            const chart = new window.Chart(context, config);

            Dashboard.charts.set(canvas, chart);

            return chart;
        } catch (error) {
            console.error(
                "GateKeeper AI: Could not initialize chart.",
                error
            );

            return null;
        }
    };

    /**
     * Read labels and numeric values from HTML or Jinja JSON.
     */
    Dashboard.getChartSeries = function (
        canvas,
        chartKey,
        valueKey = "values"
    ) {
        const source = getCanvasData(canvas, chartKey);

        const labels = asArray(source.labels);
        const values = asArray(source[valueKey]);

        return {
            labels,
            values: values.map(toNumber)
        };
    };

    /**
     * Initialize a chart only when its canvas exists.
     */
    Dashboard.initializeChart = function (
        selector,
        chartKey,
        type,
        datasetBuilder,
        options = {}
    ) {
        const canvas = document.querySelector(selector);

        if (!canvas) {
            return null;
        }

        const source = getCanvasData(canvas, chartKey);

        const data = {
            labels: asArray(source.labels),
            datasets: datasetBuilder(source)
        };

        return Dashboard.createChart(
            canvas,
            type,
            data,
            options
        );
    };

    /* -----------------------------------------------------
       4. Entries / Exits Chart
    ----------------------------------------------------- */

    /**
     * Supported canvas:
     * <canvas id="entriesExitsChart"
     *         data-labels='["Mon","Tue"]'
     *         data-entries="[12,15]"
     *         data-exits="[8,10]"></canvas>
     *
     * Alternatively, provide Jinja-generated JSON through
     * #dashboard-chart-data.
     */
    Dashboard.initEntriesExitsChart = function () {
        const selector = [
            "#entriesExitsChart",
            "#entries-exits-chart",
            "[data-chart='entries-exits']"
        ].join(",");

        const canvas = document.querySelector(selector);

        if (!canvas) {
            return null;
        }

        const source = getCanvasData(canvas, "entriesExits");

        const entries = asArray(source.entries).map(toNumber);
        const exits = asArray(source.exits).map(toNumber);

        return Dashboard.createChart(
            canvas,
            "line",
            {
                labels: asArray(source.labels),
                datasets: [
                    {
                        label: "Entries",
                        data: entries,
                        borderColor: "#2563eb",
                        backgroundColor: "rgba(37, 99, 235, 0.12)",
                        fill: true,
                        tension: 0.35
                    },
                    {
                        label: "Exits",
                        data: exits,
                        borderColor: "#0d9488",
                        backgroundColor: "rgba(13, 148, 136, 0.10)",
                        fill: true,
                        tension: 0.35
                    }
                ]
            },
            {
                scales: {
                    y: {
                        beginAtZero: true,
                        ticks: {
                            precision: 0
                        }
                    }
                }
            }
        );
    };

    /* -----------------------------------------------------
       5. Visitor Trend Chart
    ----------------------------------------------------- */

    /**
     * Supported canvas:
     * <canvas id="visitorTrendChart"
     *         data-labels='["Mon","Tue"]'
     *         data-values="[20,25]"></canvas>
     *
     * Alternatively:
     * visitorTrend: { labels: [...], values: [...] }
     */
    Dashboard.initVisitorTrendChart = function () {
        const selector = [
            "#visitorTrendChart",
            "#visitor-trend-chart",
            "[data-chart='visitor-trend']"
        ].join(",");

        const canvas = document.querySelector(selector);

        if (!canvas) {
            return null;
        }

        const source = getCanvasData(canvas, "visitorTrend");

        const values = asArray(
            source.values !== undefined
                ? source.values
                : source.visitors
        ).map(toNumber);

        return Dashboard.createChart(
            canvas,
            "bar",
            {
                labels: asArray(source.labels),
                datasets: [
                    {
                        label: "Visitors",
                        data: values,
                        backgroundColor: "rgba(37, 99, 235, 0.75)",
                        borderColor: "#2563eb",
                        borderWidth: 1,
                        borderRadius: 5
                    }
                ]
            },
            {
                scales: {
                    y: {
                        beginAtZero: true,
                        ticks: {
                            precision: 0
                        }
                    }
                }
            }
        );
    };

    /* -----------------------------------------------------
       6. Verification Methods Chart
    ----------------------------------------------------- */

    /**
     * Supported canvas:
     * <canvas id="verificationMethodsChart"
     *         data-labels='["QR","Manual","ANPR"]'
     *         data-values="[20,10,15]"></canvas>
     *
     * Alternatively:
     * verificationMethods: { labels: [...], values: [...] }
     */
    Dashboard.initVerificationMethodsChart = function () {
        const selector = [
            "#verificationMethodsChart",
            "#verification-methods-chart",
            "[data-chart='verification-methods']"
        ].join(",");

        const canvas = document.querySelector(selector);

        if (!canvas) {
            return null;
        }

        const source = getCanvasData(
            canvas,
            "verificationMethods"
        );

        const values = asArray(
            source.values !== undefined
                ? source.values
                : source.counts
        ).map(toNumber);

        return Dashboard.createChart(
            canvas,
            "doughnut",
            {
                labels: asArray(source.labels),
                datasets: [
                    {
                        label: "Verifications",
                        data: values,
                        backgroundColor: [
                            "#2563eb",
                            "#0d9488",
                            "#f59e0b",
                            "#8b5cf6",
                            "#64748b"
                        ],
                        borderWidth: 2,
                        borderColor: "#ffffff"
                    }
                ]
            },
            {
                plugins: {
                    legend: {
                        display: true,
                        position: "bottom"
                    }
                }
            }
        );
    };

    /* -----------------------------------------------------
       7. Security Alerts Chart
    ----------------------------------------------------- */

    /**
     * Supported canvas:
     * <canvas id="alertChart"
     *         data-labels='["Blacklisted","Invalid QR"]'
     *         data-values="[2,3]"></canvas>
     *
     * Alternatively:
     * alerts: { labels: [...], values: [...] }
     */
    Dashboard.initAlertChart = function () {
        const selector = [
            "#alertChart",
            "#alertsChart",
            "#alert-chart",
            "[data-chart='alerts']"
        ].join(",");

        const canvas = document.querySelector(selector);

        if (!canvas) {
            return null;
        }

        const source = getCanvasData(canvas, "alerts");

        const values = asArray(
            source.values !== undefined
                ? source.values
                : source.counts
        ).map(toNumber);

        return Dashboard.createChart(
            canvas,
            "bar",
            {
                labels: asArray(source.labels),
                datasets: [
                    {
                        label: "Security Alerts",
                        data: values,
                        backgroundColor: "rgba(220, 38, 38, 0.75)",
                        borderColor: "#dc2626",
                        borderWidth: 1,
                        borderRadius: 5
                    }
                ]
            },
            {
                indexAxis: "y",
                scales: {
                    x: {
                        beginAtZero: true,
                        ticks: {
                            precision: 0
                        }
                    }
                },
                plugins: {
                    legend: {
                        display: false
                    }
                }
            }
        );
    };

    /* -----------------------------------------------------
       8. Initialize Available Dashboard Charts
    ----------------------------------------------------- */

    Dashboard.initializeCharts = function () {
        if (!Dashboard.isChartAvailable()) {
            const canvases = document.querySelectorAll(
                "#entriesExitsChart, " +
                "#entries-exits-chart, " +
                "#visitorTrendChart, " +
                "#visitor-trend-chart, " +
                "#verificationMethodsChart, " +
                "#verification-methods-chart, " +
                "#alertChart, " +
                "#alertsChart, " +
                "#alert-chart, " +
                "[data-chart='entries-exits'], " +
                "[data-chart='visitor-trend'], " +
                "[data-chart='verification-methods'], " +
                "[data-chart='alerts']"
            );

            if (canvases.length > 0) {
                console.warn(
                    "GateKeeper AI: Chart.js is not loaded. " +
                    "Dashboard charts were skipped."
                );
            }

            return;
        }

        Dashboard.initEntriesExitsChart();
        Dashboard.initVisitorTrendChart();
        Dashboard.initVerificationMethodsChart();
        Dashboard.initAlertChart();
    };

    /* -----------------------------------------------------
       9. Refresh Helpers
    ----------------------------------------------------- */

    /**
     * Refresh status indicators and statistics already
     * rendered in the page. No backend requests are made.
     */
    Dashboard.refresh = function (root = document) {
        Dashboard.animateStatistics(root);
        Dashboard.updateSystemStatus(root);

        if (root === document) {
            Dashboard.initializeCharts();
        }
    };

    /**
     * Destroy all charts initialized by this module.
     */
    Dashboard.destroyAllCharts = function () {
        Dashboard.charts.forEach((chart, canvas) => {
            if (chart && typeof chart.destroy === "function") {
                chart.destroy();
            }

            Dashboard.charts.delete(canvas);
        });
    };

    /* -----------------------------------------------------
       10. DOM Ready
    ----------------------------------------------------- */

    function initializeDashboard() {
        Dashboard.refresh(document);
    }

    if (document.readyState === "loading") {
        document.addEventListener(
            "DOMContentLoaded",
            initializeDashboard,
            { once: true }
        );
    } else {
        initializeDashboard();
    }

    // Expose reusable helpers for other frontend scripts.
    window.GateKeeperDashboard = Dashboard;
})();