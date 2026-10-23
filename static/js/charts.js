/* ============================================================
   GateKeeper AI - Reusable Dashboard Charts
   File: static/js/charts.js
   Dependency: Chart.js 4.x

   Provides:
   - Entry/Exit Line Chart
   - Visitor Statistics Bar Chart
   - Verification Method Doughnut Chart
   - Security Alert Severity Chart
   - Vehicle Activity Chart

   No hardcoded business data.
   All labels and datasets are supplied by the caller.
   ============================================================ */

(function (window, document) {
    "use strict";

    const GateKeeperCharts = (() => {
        const chartInstances = new Map();

        const COLORS = {
            primary: "#3B82F6",
            secondary: "#64748B",
            success: "#10B981",
            danger: "#EF4444",
            warning: "#F59E0B",
            info: "#06B6D4",
            purple: "#8B5CF6",
            pink: "#EC4899",
            grid: "rgba(148, 163, 184, 0.15)",
            text: "#94A3B8"
        };

        const PALETTE = [
            COLORS.primary,
            COLORS.success,
            COLORS.warning,
            COLORS.danger,
            COLORS.purple,
            COLORS.info,
            COLORS.pink,
            COLORS.secondary
        ];

        /**
         * Return a canvas element from an element or element ID.
         */
        function getCanvas(canvasOrId) {
            if (!canvasOrId) return null;

            if (typeof canvasOrId === "string") {
                const element = document.getElementById(canvasOrId);
                return element && element.tagName === "CANVAS"
                    ? element
                    : null;
            }

            return canvasOrId.tagName === "CANVAS"
                ? canvasOrId
                : null;
        }

        /**
         * Return a safely prepared Chart.js dataset array.
         */
        function normalizeDatasets(datasets) {
            if (!Array.isArray(datasets)) return [];

            return datasets
                .filter((dataset) => {
                    return dataset && typeof dataset === "object";
                })
                .map((dataset, index) => {
                    const prepared = { ...dataset };

                    if (!Array.isArray(prepared.data)) {
                        prepared.data = [];
                    }

                    if (
                        prepared.label !== undefined &&
                        typeof prepared.label !== "string"
                    ) {
                        prepared.label = String(prepared.label);
                    }

                    const color = PALETTE[index % PALETTE.length];

                    prepared.data = prepared.data.map((value) => {
                        if (value === null || value === undefined) {
                            return null;
                        }

                        const number = Number(value);

                        return Number.isFinite(number) ? number : null;
                    });

                    return { ...prepared, __defaultColor: color };
                });
        }

        /**
         * Apply default colors without overriding caller-provided colors.
         */
        function applyDatasetColors(datasets, type) {
            return datasets.map((dataset) => {
                const color = dataset.__defaultColor;
                const prepared = { ...dataset };

                delete prepared.__defaultColor;

                if (type === "line") {
                    prepared.borderColor =
                        prepared.borderColor || color;
                    prepared.backgroundColor =
                        prepared.backgroundColor || color + "22";
                    prepared.pointBackgroundColor =
                        prepared.pointBackgroundColor || color;
                    prepared.pointBorderColor =
                        prepared.pointBorderColor || "#FFFFFF";
                    prepared.pointHoverRadius =
                        prepared.pointHoverRadius ?? 6;
                    prepared.pointRadius =
                        prepared.pointRadius ?? 3;
                    prepared.borderWidth =
                        prepared.borderWidth ?? 2;
                    prepared.tension =
                        prepared.tension ?? 0.35;
                    prepared.fill =
                        prepared.fill ?? false;
                } else if (type === "doughnut" || type === "pie") {
                    prepared.backgroundColor =
                        prepared.backgroundColor || PALETTE;
                    prepared.borderColor =
                        prepared.borderColor || "#FFFFFF";
                    prepared.borderWidth =
                        prepared.borderWidth ?? 2;
                } else {
                    prepared.backgroundColor =
                        prepared.backgroundColor || color;
                    prepared.borderColor =
                        prepared.borderColor || color;
                    prepared.borderRadius =
                        prepared.borderRadius ?? 6;
                    prepared.borderSkipped =
                        prepared.borderSkipped ?? false;
                }

                return prepared;
            });
        }

        /**
         * Common options for all dashboard charts.
         */
        function getBaseOptions(customOptions = {}) {
            return {
                responsive: true,
                maintainAspectRatio: false,
                resizeDelay: 100,
                animation: {
                    duration: 650,
                    easing: "easeOutQuart"
                },
                interaction: {
                    mode: "index",
                    intersect: false
                },
                plugins: {
                    legend: {
                        display: true,
                        position: "top",
                        align: "end",
                        labels: {
                            color: COLORS.text,
                            usePointStyle: true,
                            pointStyle: "circle",
                            boxWidth: 8,
                            boxHeight: 8,
                            padding: 16,
                            font: {
                                family: "Inter, system-ui, sans-serif",
                                size: 12
                            }
                        }
                    },
                    tooltip: {
                        enabled: true,
                        backgroundColor: "#0F172A",
                        titleColor: "#F8FAFC",
                        bodyColor: "#CBD5E1",
                        borderColor: "rgba(148, 163, 184, 0.25)",
                        borderWidth: 1,
                        padding: 12,
                        cornerRadius: 8,
                        displayColors: true
                    }
                },
                scales: {
                    x: {
                        grid: {
                            display: false
                        },
                        border: {
                            display: false
                        },
                        ticks: {
                            color: COLORS.text,
                            maxRotation: 0,
                            autoSkip: true
                        }
                    },
                    y: {
                        beginAtZero: true,
                        grid: {
                            color: COLORS.grid,
                            drawTicks: false
                        },
                        border: {
                            display: false,
                            dash: [4, 4]
                        },
                        ticks: {
                            color: COLORS.text,
                            padding: 8,
                            precision: 0
                        }
                    }
                },
                ...customOptions
            };
        }

        /**
         * Create or update a chart without leaving duplicate instances.
         */
        function createChart(
            canvasOrId,
            type,
            labels,
            datasets,
            customOptions = {},
            extraConfig = {}
        ) {
            const canvas = getCanvas(canvasOrId);

            if (!canvas) {
                console.warn(
                    "[GateKeeper AI Charts] Canvas not found:",
                    canvasOrId
                );
                return null;
            }

            if (typeof window.Chart !== "function") {
                console.error(
                    "[GateKeeper AI Charts] Chart.js is not loaded."
                );
                return null;
            }

            const safeLabels = Array.isArray(labels)
                ? labels.map((label) =>
                    label === null || label === undefined
                        ? ""
                        : String(label)
                )
                : [];

            const safeDatasets = applyDatasetColors(
                normalizeDatasets(datasets),
                type
            );

            const existingChart =
                window.Chart.getChart(canvas) ||
                chartInstances.get(canvas);

            const options = getBaseOptions(customOptions);

            if (existingChart) {
                if (existingChart.config.type === type) {
                    existingChart.data.labels = safeLabels;
                    existingChart.data.datasets = safeDatasets;
                    existingChart.options = options;

                    if (extraConfig.cutout !== undefined) {
                        existingChart.options.cutout = extraConfig.cutout;
                    }

                    existingChart.update();

                    chartInstances.set(canvas, existingChart);
                    return existingChart;
                }

                existingChart.destroy();
                chartInstances.delete(canvas);
            }

            const config = {
                type,
                data: {
                    labels: safeLabels,
                    datasets: safeDatasets
                },
                options: {
                    ...options,
                    ...(extraConfig.cutout !== undefined
                        ? { cutout: extraConfig.cutout }
                        : {})
                }
            };

            let chart;

            try {
                chart = new window.Chart(canvas, config);
                chartInstances.set(canvas, chart);
                return chart;
            } catch (error) {
                console.error(
                    "[GateKeeper AI Charts] Could not initialize chart:",
                    error
                );
                return null;
            }
        }

        /**
         * 1. Entry/Exit line chart.
         *
         * @param {HTMLCanvasElement|string} canvas
         * @param {string[]} labels
         * @param {Object[]} datasets
         * @param {Object} options
         */
        function createEntryExitChart(
            canvas,
            labels,
            datasets,
            options = {}
        ) {
            return createChart(
                canvas,
                "line",
                labels,
                datasets,
                {
                    ...options,
                    scales: {
                        ...getBaseOptions().scales,
                        ...options.scales,
                        y: {
                            ...getBaseOptions().scales.y,
                            ...((options.scales || {}).y || {}),
                            title: {
                                display: true,
                                text: "Entries / Exits",
                                color: COLORS.text,
                                ...(((options.scales || {}).y || {}).title || {})
                            }
                        }
                    }
                }
            );
        }

        /**
         * 2. Visitor statistics bar chart.
         *
         * @param {HTMLCanvasElement|string} canvas
         * @param {string[]} labels
         * @param {Object[]} datasets
         * @param {Object} options
         */
        function createVisitorStatisticsChart(
            canvas,
            labels,
            datasets,
            options = {}
        ) {
            return createChart(
                canvas,
                "bar",
                labels,
                datasets,
                {
                    ...options,
                    scales: {
                        ...getBaseOptions().scales,
                        ...options.scales,
                        y: {
                            ...getBaseOptions().scales.y,
                            ...((options.scales || {}).y || {}),
                            title: {
                                display: true,
                                text: "Visitors",
                                color: COLORS.text,
                                ...(((options.scales || {}).y || {}).title || {})
                            }
                        }
                    }
                }
            );
        }

        /**
         * 3. Verification method doughnut chart.
         *
         * @param {HTMLCanvasElement|string} canvas
         * @param {string[]} labels
         * @param {Object[]} datasets
         * @param {Object} options
         */
        function createVerificationMethodChart(
            canvas,
            labels,
            datasets,
            options = {}
        ) {
            return createChart(
                canvas,
                "doughnut",
                labels,
                datasets,
                {
                    ...options,
                    cutout: options.cutout || "68%",
                    plugins: {
                        ...getBaseOptions().plugins,
                        ...options.plugins,
                        legend: {
                            ...getBaseOptions().plugins.legend,
                            position: "bottom",
                            align: "center",
                            ...((options.plugins || {}).legend || {})
                        }
                    }
                },
                {
                    cutout: options.cutout || "68%"
                }
            );
        }

        /**
         * 4. Security alert severity chart.
         *
         * Use labels such as Critical, High, Medium, Low if needed.
         * Supply the actual values and labels from the caller.
         *
         * @param {HTMLCanvasElement|string} canvas
         * @param {string[]} labels
         * @param {Object[]} datasets
         * @param {Object} options
         */
        function createSecurityAlertSeverityChart(
            canvas,
            labels,
            datasets,
            options = {}
        ) {
            const alertColors = {
                critical: COLORS.danger,
                high: "#F97316",
                medium: COLORS.warning,
                low: COLORS.success,
                info: COLORS.info
            };

            const preparedDatasets = normalizeDatasets(datasets).map(
                (dataset) => {
                    const colors = Array.isArray(labels)
                        ? labels.map((label, index) => {
                            const key = String(label).toLowerCase();
                            return alertColors[key] ||
                                PALETTE[index % PALETTE.length];
                        })
                        : PALETTE;

                    return {
                        ...dataset,
                        backgroundColor:
                            dataset.backgroundColor || colors,
                        borderColor:
                            dataset.borderColor || colors
                    };
                }
            );

            return createChart(
                canvas,
                "bar",
                labels,
                preparedDatasets,
                {
                    ...options,
                    plugins: {
                        ...getBaseOptions().plugins,
                        ...options.plugins,
                        legend: {
                            ...getBaseOptions().plugins.legend,
                            display: datasets?.length > 1,
                            ...((options.plugins || {}).legend || {})
                        }
                    },
                    scales: {
                        ...getBaseOptions().scales,
                        ...options.scales,
                        x: {
                            ...getBaseOptions().scales.x,
                            ...((options.scales || {}).x || {}),
                            grid: {
                                display: false,
                                ...(((options.scales || {}).x || {}).grid || {})
                            }
                        },
                        y: {
                            ...getBaseOptions().scales.y,
                            ...((options.scales || {}).y || {})
                        }
                    }
                }
            );
        }

        /**
         * 5. Vehicle activity chart.
         *
         * Supports bar or line charts through options.type.
         *
         * @param {HTMLCanvasElement|string} canvas
         * @param {string[]} labels
         * @param {Object[]} datasets
         * @param {Object} options
         */
        function createVehicleActivityChart(
            canvas,
            labels,
            datasets,
            options = {}
        ) {
            const type = options.type === "line" ? "line" : "bar";
            const chartOptions = { ...options };
            delete chartOptions.type;

            return createChart(
                canvas,
                type,
                labels,
                datasets,
                {
                    ...chartOptions,
                    scales: {
                        ...getBaseOptions().scales,
                        ...chartOptions.scales,
                        y: {
                            ...getBaseOptions().scales.y,
                            ...((chartOptions.scales || {}).y || {}),
                            title: {
                                display: true,
                                text: "Vehicle Activity",
                                color: COLORS.text,
                                ...(((chartOptions.scales || {}).y || {}).title || {})
                            }
                        }
                    }
                }
            );
        }

        /**
         * Update an existing chart using new labels and datasets.
         */
        function updateChart(canvasOrId, labels, datasets) {
            const canvas = getCanvas(canvasOrId);

            if (!canvas) return null;

            const chart =
                chartInstances.get(canvas) ||
                (window.Chart && window.Chart.getChart(canvas));

            if (!chart) return null;

            chart.data.labels = Array.isArray(labels) ? labels : [];
            chart.data.datasets = applyDatasetColors(
                normalizeDatasets(datasets),
                chart.config.type
            );

            chart.update();

            chartInstances.set(canvas, chart);
            return chart;
        }

        /**
         * Destroy one chart and release its resources.
         */
        function destroyChart(canvasOrId) {
            const canvas = getCanvas(canvasOrId);

            if (!canvas) return false;

            const chart =
                chartInstances.get(canvas) ||
                (window.Chart && window.Chart.getChart(canvas));

            if (!chart) return false;

            chart.destroy();
            chartInstances.delete(canvas);

            return true;
        }

        /**
         * Destroy all charts managed by this module.
         */
        function destroyAllCharts() {
            chartInstances.forEach((chart) => {
                if (chart) chart.destroy();
            });

            chartInstances.clear();
        }

        return {
            createEntryExitChart,
            createVisitorStatisticsChart,
            createVerificationMethodChart,
            createSecurityAlertSeverityChart,
            createVehicleActivityChart,
            updateChart,
            destroyChart,
            destroyAllCharts
        };
    })();

    // Expose reusable chart utilities globally.
    window.GateKeeperCharts = GateKeeperCharts;

})(window, document);