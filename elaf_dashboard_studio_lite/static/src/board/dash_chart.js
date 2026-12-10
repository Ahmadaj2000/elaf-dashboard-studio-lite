odoo.define("elaf_dashboard_studio_lite.chart", function (require) {
    "use strict";

    // Odoo 14: odoo.define module (15: @elaf_dashboard_studio_lite/board/dash_chart); OWL 1 as on 15
    const { chartBuilders, isRtl, loadEcharts, paletteOf } = require("elaf_dashboard_studio_lite.utils");
    const { Component } = owl;
    const { onMounted, onPatched, onWillUnmount, useRef } = owl.hooks;

    /**
     * One ECharts instance per item. Props: cfg (item display config), data (engine result),
     * palette (board palette key), onPointClick(index, params).
     */
    class ElafDashChart extends Component {
        static template = "elaf_dashboard_studio_lite.Chart";
        static props = {
            cfg: Object,
            data: Object,
            palette: { type: String, optional: true },
            onPointClick: { type: Function, optional: true },
            height: { type: String, optional: true },
        };

        setup() {
            this.root = useRef("chart");
            this.chart = null;
            // Odoo 14: the legacy action manager may call ``mounted`` again on a mounted component
            // (ComponentWrapper.on_attach_callback): initialise the chart once per mount.
            this.initializing = false;
            onMounted(async () => {
                if (this.chart || this.initializing) {
                    return;
                }
                this.initializing = true;
                let echarts;
                try {
                    echarts = await loadEcharts();
                } finally {
                    this.initializing = false;
                }
                if (!this.root.el || this.chart || this.__owl__.status !== 3) {
                    return;
                }
                this.chart = echarts.init(this.root.el, null, { renderer: "canvas" });
                this.chart.on("click", (params) => {
                    if (this.props.onPointClick) {
                        this.props.onPointClick(params.dataIndex, params);
                    }
                });
                this.observer = new ResizeObserver(() => this.chart && this.chart.resize());
                this.observer.observe(this.root.el);
                this.render_();
            });
            onPatched(() => this.render_());
            onWillUnmount(() => {
                if (this.observer) {
                    this.observer.disconnect();
                }
                if (this.chart) {
                    this.chart.dispose();
                    this.chart = null;
                }
            });
        }

        get style() {
            return `height: ${this.props.height || "100%"}; width: 100%; min-height: 120px;`;
        }

        buildOption() {
            const type = this.props.cfg.item_type;
            if (!chartBuilders.contains(type)) {
                return null;
            }
            const ctx = {
                cfg: this.props.cfg,
                data: this.props.data,
                rtl: isRtl(),
                palette: paletteOf(this.props.palette, this.props.cfg.color),
            };
            return chartBuilders.get(type)(ctx);
        }

        render_() {
            if (!this.chart) {
                return;
            }
            const option = this.buildOption();
            if (option) {
                this.chart.setOption(option, true);
            }
        }

        /** PNG of the current chart (used by the Pro export). */
        toDataURL() {
            return this.chart ? this.chart.getDataURL({ type: "png", pixelRatio: 2, backgroundColor: "#fff" }) : null;
        }
    }

    return { ElafDashChart };
});
