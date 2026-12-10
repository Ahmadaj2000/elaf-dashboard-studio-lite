odoo.define("elaf_dashboard_studio_lite.utils", function (require) {
    "use strict";

    // Odoo 14: odoo.define module (15: @elaf_dashboard_studio_lite/board/dash_utils)
    const core = require("web.core");
    const { isRtl, loadJS, registry } = require("elaf_dashboard_studio_lite.compat");
    const _lt = core._lt;

    const ECHARTS_URL = "/elaf_dashboard_studio_lite/static/lib/echarts/echarts.min.js";

    async function loadEcharts() {
        if (!window.echarts) {
            // Odoo 14: ajax.loadJS (memoized per URL), the vendored file of this module
            await loadJS(ECHARTS_URL);
        }
        return window.echarts;
    }

    const PALETTES = {
        elaf: ["#d6336c", "#1c7ed6", "#0ca678", "#f08c00", "#6741d9", "#1098ad", "#e8590c", "#495057", "#a61e4d", "#5c940d"],
        ocean: ["#1864ab", "#1098ad", "#3bc9db", "#4dabf7", "#0b7285", "#74c0fc", "#15aabf", "#364fc7", "#99e9f2", "#1971c2"],
        sunset: ["#e8590c", "#f08c00", "#fab005", "#d6336c", "#c2255c", "#ff922b", "#ffa94d", "#f76707", "#e64980", "#ffd43b"],
        forest: ["#2b8a3e", "#5c940d", "#0ca678", "#74b816", "#087f5b", "#94d82d", "#37b24d", "#66a80f", "#20c997", "#2f9e44"],
        mono: ["#212529", "#495057", "#868e96", "#adb5bd", "#343a40", "#6c757d", "#ced4da", "#1f2933", "#52606d", "#9aa5b1"],
    };

    function paletteOf(name, color) {
        const base = PALETTES[name] || PALETTES.elaf;
        return color ? [color, ...base.filter((c) => c !== color)] : base;
    }

    /** Escape text for the few places where ECharts renders a custom formatter's string as HTML. */
    function escapeHtml(text) {
        return String(text === null || text === undefined ? "" : text)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    /** Numbers are always shown with Western digits (en-US grouping). */
    function formatNumber(value, cfg = {}, currency = null) {
        if (value === null || value === undefined || value === false) {
            return "—";
        }
        const fmt = cfg.number_format || "auto";
        let opts;
        if (fmt === "compact") {
            opts = { notation: "compact", maximumFractionDigits: 1 };
        } else if (fmt === "integer") {
            opts = { maximumFractionDigits: 0 };
        } else if (fmt === "decimal") {
            opts = { minimumFractionDigits: 2, maximumFractionDigits: 2 };
        } else if (currency) {
            opts = { minimumFractionDigits: currency.digits, maximumFractionDigits: currency.digits };
        } else {
            opts = { maximumFractionDigits: Number.isInteger(value) ? 0 : 2 };
        }
        let text = new Intl.NumberFormat("en-US", opts).format(value);
        if (currency) {
            text = currency.position === "before" ? `${currency.symbol} ${text}` : `${text} ${currency.symbol}`;
        }
        return `${cfg.prefix || ""}${text}${cfg.suffix || ""}`;
    }

    function formatPercent(value) {
        if (value === null || value === undefined) {
            return "";
        }
        const sign = value > 0 ? "+" : "";
        return `${sign}${new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 }).format(value)}%`;
    }

    /** Types drawn with ECharts (the others have their own body). */
    const chartBuilders = registry.category("elaf_dash_chart_builders");

    function baseOption(ctx) {
        return {
            color: ctx.palette,
            textStyle: { fontFamily: "inherit" },
            animationDuration: 400,
            tooltip: {
                trigger: "item",
                confine: true,
                valueFormatter: (v) => formatNumber(v, ctx.cfg, ctx.data.currency),
            },
            grid: { containLabel: true, left: 12, right: 12, top: ctx.cfg.show_legend ? 34 : 14, bottom: 8 },
        };
    }

    function legendOption(ctx) {
        return ctx.cfg.show_legend
            ? { type: "scroll", top: 0, [ctx.rtl ? "right" : "left"]: 0, align: ctx.rtl ? "right" : "left" }
            : { show: false };
    }

    function categoryAxis(ctx, horizontal) {
        const axis = {
            type: "category",
            data: ctx.data.labels,
            axisLabel: { hideOverlap: true, width: 110, overflow: "truncate" },
            axisTick: { alignWithLabel: true },
        };
        if (horizontal) {
            // Largest first at the top; mirror to the right side in RTL.
            axis.inverse = true;
            axis.position = ctx.rtl ? "right" : "left";
        } else {
            axis.inverse = ctx.rtl;
        }
        return axis;
    }

    function valueAxis(ctx, horizontal) {
        const axis = {
            type: "value",
            axisLabel: { formatter: (v) => formatNumber(v, { number_format: "compact" }) },
            splitLine: { lineStyle: { color: "#e9ecef" } },
        };
        if (horizontal) {
            axis.inverse = ctx.rtl;
        } else {
            axis.position = ctx.rtl ? "right" : "left";
        }
        return axis;
    }

    function cartesian(ctx, series, { horizontal = false } = {}) {
        const option = baseOption(ctx);
        option.tooltip.trigger = "axis";
        option.legend = legendOption(ctx);
        option.xAxis = horizontal ? valueAxis(ctx, true) : categoryAxis(ctx, false);
        option.yAxis = horizontal ? categoryAxis(ctx, true) : valueAxis(ctx, false);
        option.series = series;
        return option;
    }

    chartBuilders.add("bar", (ctx) =>
        cartesian(
            ctx,
            [{ type: "bar", name: ctx.data.measure_label, data: ctx.data.values, barMaxWidth: 42, itemStyle: { borderRadius: 3 } }],
            { horizontal: ctx.cfg.bar_horizontal }
        )
    );

    chartBuilders.add("line", (ctx) =>
        cartesian(ctx, [
            {
                type: "line",
                name: ctx.data.measure_label,
                data: ctx.data.values,
                smooth: true,
                symbolSize: 6,
                areaStyle: ctx.cfg.line_area ? { opacity: 0.18 } : undefined,
            },
        ])
    );

    chartBuilders.add("pie", (ctx) => {
        const option = baseOption(ctx);
        option.legend = Object.assign(legendOption(ctx), { type: "scroll" });
        option.series = [
            {
                type: "pie",
                name: ctx.data.measure_label,
                radius: ctx.cfg.pie_doughnut ? ["45%", "72%"] : ["0%", "72%"],
                center: ["50%", ctx.cfg.show_legend ? "57%" : "50%"],
                data: ctx.data.labels.map((label, i) => ({ name: label, value: ctx.data.values[i] })),
                // {d} is the share of the slices drawn: only a true share of the whole when nothing
                // was cut by the Top N and the measure adds up (count, sum).
                label: {
                    show: ctx.data.labels.length <= 8,
                    formatter: ctx.data.additive && !ctx.data.truncated ? "{b}: {d}%" : "{b}",
                },
                itemStyle: { borderColor: "#fff", borderWidth: 1 },
            },
        ];
        return option;
    });

    /** Body components of non-ECharts types (KPI and list are in the board template). */
    const itemBodies = registry.category("elaf_dash_item_bodies");

    const LITE_TEXT = {
        noAccess: _lt("You don't have access to this data."),
    };

    return {
        ECHARTS_URL,
        LITE_TEXT,
        PALETTES,
        cartesian,
        chartBuilders,
        escapeHtml,
        formatNumber,
        formatPercent,
        isRtl,
        itemBodies,
        loadEcharts,
        paletteOf,
    };
});
