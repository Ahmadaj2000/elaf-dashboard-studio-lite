odoo.define("elaf_dashboard_studio_lite.comparison", function (require) {
    "use strict";

    // Odoo 14: odoo.define module (15: @elaf_dashboard_studio_lite/comparison/dash_comparison)
    const core = require("web.core");
    const { makeClientAction, useService } = require("elaf_dashboard_studio_lite.compat");
    const { Component } = owl;
    const { onWillStart, useState } = owl.hooks;

    class ElafDashComparison extends Component {
        static template = "elaf_dashboard_studio_lite.Comparison";

        setup() {
            this.orm = useService("orm");
            this.action = useService("action");
            this.state = useState({ loading: true, error: null, data: null });
            onWillStart(() => this.load());
        }

        async load() {
            this.state.loading = true;
            this.state.error = null;
            try {
                this.state.data = await this.orm.call("elaf.dash.board", "get_edition_comparison", []);
            } catch (e) {
                this.state.error = (e && e.data && e.data.message) || (e && e.message) || String(e);
            } finally {
                this.state.loading = false;
            }
        }

        isBool(value) {
            return value === true || value === false;
        }

        retry() {
            this.load();
        }

        openDashboard() {
            this.action.doAction("elaf_dashboard_studio_lite.elaf_dash_board_action");
        }
    }

    // Odoo 14: legacy client action hosting the component (15: registry.category("actions"))
    core.action_registry.add("elaf_dashboard_studio_lite.comparison", makeClientAction(ElafDashComparison));

    return { ElafDashComparison };
});
