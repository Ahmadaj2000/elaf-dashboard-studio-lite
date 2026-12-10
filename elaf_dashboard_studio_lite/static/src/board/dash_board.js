odoo.define("elaf_dashboard_studio_lite.board", function (require) {
    "use strict";

    // Odoo 14: odoo.define module (15: @elaf_dashboard_studio_lite/board/dash_board). The board is
    // patchable with web.patchMixin (15: patch() from @web/core/utils/patch), the Pro edition extends it.
    const core = require("web.core");
    const patchMixin = require("web.patchMixin");
    const { ElafConfirmDialog, ElafDialogHost, isRtl, makeClientAction, sprintf, useService } = require("elaf_dashboard_studio_lite.compat");
    const { ElafDashChart } = require("elaf_dashboard_studio_lite.chart");
    const { chartBuilders, formatNumber, formatPercent, itemBodies, loadEcharts } = require("elaf_dashboard_studio_lite.utils");
    const { ElafDashItemEditor } = require("elaf_dashboard_studio_lite.editor");
    const { Component } = owl;
    const { onWillStart, useRef, useState } = owl.hooks;

    const GRID_COLUMNS = 12;
    const ROW_HEIGHT = 80;
    const GRID_GAP = 12;

    class ElafDashBoardBase extends Component {
        static template = "elaf_dashboard_studio_lite.Board";
        static components = { ElafDashChart, ElafDialogHost };

        setup() {
            this.orm = useService("orm");
            this.action = useService("action");
            this.notification = useService("notification");
            this.dialog = useService("dialog");
            this.gridRef = useRef("grid");
            const params = (this.props.action && this.props.action.params) || {};
            this.state = useState({
                loading: true,
                error: null,
                data: null,
                boardId: params.board_id || false,
                period: null,
                dateFrom: "",
                dateTo: "",
                editMode: false,
                layouts: {},
                details: {},
                newBoardName: "",
                creating: false,
            });
            this.charts = {};
            this.loadSeq = 0;
            onWillStart(async () => {
                await Promise.all([this.load(), loadEcharts()]);
            });
        }

        // ------------------------------------------------------------------ data
        async load(force = false) {
            // Only the latest request may update the board: a slower, older answer (period switched
            // twice, TV refresh and rotation at once) must not overwrite a newer one.
            const seq = ++this.loadSeq;
            this.state.loading = true;
            this.state.error = null;
            try {
                const custom = this.state.period === "custom";
                const data = await this.orm.call("elaf.dash.board", "load_board", [], {
                    board_id: this.state.boardId || false,
                    period: this.state.period || false,
                    date_from: custom ? this.state.dateFrom || false : false,
                    date_to: custom ? this.state.dateTo || false : false,
                    force,
                });
                if (seq === this.loadSeq) {
                    this.applyData(data);
                }
            } catch (e) {
                if (seq === this.loadSeq) {
                    this.state.error = (e && e.data && e.data.message) || (e && e.message) || String(e);
                }
            } finally {
                if (seq === this.loadSeq) {
                    this.state.loading = false;
                }
            }
        }

        applyData(data) {
            this.state.data = data;
            if (data.board) {
                this.state.boardId = data.board.id;
                this.state.period = data.period.key;
                if (data.period.key === "custom") {
                    this.state.dateFrom = data.period.start || "";
                    this.state.dateTo = data.period.end || "";
                }
            }
            const layouts = {};
            for (const item of data.items) {
                layouts[item.id] = { ...item.layout };
            }
            this.state.layouts = layouts;
            if (data.milestone === "first") {
                this.notification.add(this.env._t("Your first dashboard item is live. Every number uses each viewer's own access rights."), {
                    type: "success",
                    title: this.env._t("Dashboard Studio"),
                });
            }
        }

        get lockLabels() {
            return { ai: this.env._t("AI"), share: this.env._t("Sharing"), tv: this.env._t("TV mode"), export: this.env._t("Export"), alerts: this.env._t("Alerts") };
        }

        noop() {}

        get d() {
            return this.state.data;
        }

        get usage() {
            return this.d && this.d.usage;
        }

        get features() {
            return (this.d && this.d.features) || {};
        }

        get board() {
            return this.d && this.d.board;
        }

        get canEdit() {
            return Boolean(this.board && this.board.can_edit);
        }

        get periodOptions() {
            return (this.d && this.d.periods) || [];
        }

        itemData(item) {
            return (this.d && this.d.data[item.id]) || { ok: false, message: this.env._t("No data") };
        }

        isChart(item) {
            return chartBuilders.contains(item.item_type) && !(item.item_type === "list");
        }

        bodyComponent(item) {
            return itemBodies.contains(item.item_type) ? itemBodies.get(item.item_type) : null;
        }

        fmt(value, item, data) {
            return formatNumber(value, item, data && data.currency);
        }

        /** Only a validated hex colour reaches a style attribute (the server checks it too). */
        colorStyle(item) {
            return /^#[0-9a-fA-F]{3}([0-9a-fA-F]{3})?$/.test(item.color || "") ? `color: ${item.color}` : "";
        }

        previousTitle(data) {
            return data && data.previous_range ? `${data.previous_range[0]} → ${data.previous_range[1]}` : "";
        }

        pct(value) {
            return formatPercent(value);
        }

        // ------------------------------------------------------------------ layout
        itemStyle(item) {
            const l = this.state.layouts[item.id] || item.layout;
            return `grid-column: ${l.x + 1} / span ${l.w}; grid-row: ${l.y + 1} / span ${l.h}; --elaf-dash-h: ${l.h};`;
        }

        get gridStyle() {
            let rows = 1;
            for (const l of Object.values(this.state.layouts)) {
                rows = Math.max(rows, l.y + l.h);
            }
            return `grid-template-rows: repeat(${rows + (this.state.editMode ? 2 : 0)}, ${ROW_HEIGHT}px);`;
        }

        startDrag(item, mode, ev) {
            if (!this.state.editMode || !this.canEdit || ev.button > 0) {
                return;
            }
            ev.preventDefault();
            ev.stopPropagation();
            const rect = this.gridRef.el.getBoundingClientRect();
            const colW = (rect.width + GRID_GAP) / GRID_COLUMNS;
            const rowH = ROW_HEIGHT + GRID_GAP;
            const lay = this.state.layouts[item.id];
            const start = { ...lay };
            const sx = ev.clientX;
            const sy = ev.clientY;
            const dir = isRtl() ? -1 : 1;
            const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
            const onMove = (e) => {
                const dx = Math.round((dir * (e.clientX - sx)) / colW);
                const dy = Math.round((e.clientY - sy) / rowH);
                if (mode === "move") {
                    lay.x = clamp(start.x + dx, 0, GRID_COLUMNS - lay.w);
                    lay.y = Math.max(0, start.y + dy);
                } else {
                    lay.w = clamp(start.w + dx, 2, GRID_COLUMNS - lay.x);
                    lay.h = clamp(start.h + dy, 2, 12);
                }
            };
            const onUp = async () => {
                window.removeEventListener("pointermove", onMove);
                window.removeEventListener("pointerup", onUp);
                this.resolveLayout(item.id);
                await this.saveLayout();
            };
            window.addEventListener("pointermove", onMove);
            window.addEventListener("pointerup", onUp);
        }

        onHandleKey(item, mode, ev) {
            // Keyboard move/resize with the arrow keys (accessibility).
            const keys = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] };
            if (!this.state.editMode || !keys[ev.key]) {
                return;
            }
            ev.preventDefault();
            let [dx, dy] = keys[ev.key];
            if (isRtl()) {
                dx = -dx;
            }
            const lay = this.state.layouts[item.id];
            if (mode === "move") {
                lay.x = Math.max(0, Math.min(GRID_COLUMNS - lay.w, lay.x + dx));
                lay.y = Math.max(0, lay.y + dy);
            } else {
                lay.w = Math.max(2, Math.min(GRID_COLUMNS - lay.x, lay.w + dx));
                lay.h = Math.max(2, Math.min(12, lay.h + dy));
            }
            this.resolveLayout(item.id);
            this.saveLayout();
        }

        /** Push overlapping items down, then let everything float up. */
        resolveLayout(movedId) {
            const layouts = this.state.layouts;
            const overlap = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
            const moved = layouts[movedId];
            const others = Object.entries(layouts)
                .filter(([id]) => String(id) !== String(movedId))
                .map(([, l]) => l)
                .sort((a, b) => a.y - b.y || a.x - b.x);
            const placed = [moved];
            for (const other of others) {
                while (placed.some((p) => overlap(p, other))) {
                    other.y += 1;
                }
                placed.push(other);
            }
            const all = Object.values(layouts).sort((a, b) => a.y - b.y || a.x - b.x);
            for (const l of all) {
                while (l.y > 0 && !all.some((o) => o !== l && overlap(o, { ...l, y: l.y - 1 }))) {
                    l.y -= 1;
                }
            }
        }

        async saveLayout() {
            const layout = Object.entries(this.state.layouts).map(([id, l]) => ({ id: Number(id), ...l }));
            try {
                await this.orm.call("elaf.dash.board", "save_layout", [[this.board.id], layout]);
            } catch (e) {
                this.notification.add((e && e.data && e.data.message) || this.env._t("The layout could not be saved."), {
                    type: "danger",
                });
            }
        }

        toggleEdit() {
            this.state.editMode = !this.state.editMode;
        }

        // ------------------------------------------------------------------ toolbar
        selectBoard(ev) {
            this.state.boardId = Number(ev.target.value) || false;
            this.state.period = null;
            this.state.editMode = false;
            this.load();
        }

        setPeriod(ev) {
            const key = ev.target.value;
            const option = this.periodOptions.find((p) => p.key === key);
            if (option && option.locked) {
                ev.target.value = this.state.period;
                this.proLocked(option.label);
                return;
            }
            this.state.period = key;
            if (key !== "custom") {
                this.load();
            }
        }

        applyCustom() {
            if (this.state.dateFrom && this.state.dateTo) {
                this.load();
            }
        }

        refresh() {
            this.load(true);
        }

        retry() {
            this.load();
        }

        proLocked(feature) {
            this.notification.add(
                sprintf(this.env._t("%s is available in the Pro edition of Dashboard Studio."), feature),
                {
                    type: "info",
                    title: this.env._t("Pro feature"),
                    buttons: [{ name: this.env._t("Compare editions"), primary: true, onClick: () => this.openComparison() }],
                }
            );
        }

        openComparison() {
            this.action.doAction("elaf_dashboard_studio_lite.elaf_dash_comparison_action");
        }

        async createStarter() {
            if (this.state.creating) {
                return;   // a double click must not create two boards
            }
            this.state.creating = true;
            try {
                const action = await this.orm.call("elaf.dash.board", "action_create_starter", []);
                this.state.boardId = action.params.board_id;
                await this.load();
            } catch (e) {
                this.notification.add((e && e.data && e.data.message) || String(e), { type: "danger" });
            } finally {
                this.state.creating = false;
            }
        }

        async createBoard() {
            if (this.usage && this.usage.boards_full) {
                this.openComparison();
                return;
            }
            if (this.state.creating) {
                return;
            }
            this.state.creating = true;
            try {
                const name = this.state.newBoardName || this.env._t("My dashboard");
                this.state.boardId = await this.orm.call("elaf.dash.board", "create_board", [name]);
                this.state.newBoardName = "";
                this.state.period = null;
                await this.load();
            } catch (e) {
                this.notification.add((e && e.data && e.data.message) || String(e), { type: "danger" });
            } finally {
                this.state.creating = false;
            }
        }

        openBoardSettings() {
            this.action.doAction({
                type: "ir.actions.act_window",
                res_model: "elaf.dash.board",
                res_id: this.board.id,
                views: [[false, "form"]],
                target: "new",
            }, { onClose: () => this.load() });
        }

        // ------------------------------------------------------------------ items
        addItem() {
            if (this.usage && this.usage.items_full) {
                this.notification.add(
                    this.env._t("The Lite edition allows up to 6 items. Remove an item, or compare editions."),
                    { type: "warning" }
                );
                this.openComparison();
                return;
            }
            this.openEditor(null);
        }

        openEditor(item) {
            this.dialog.add(ElafDashItemEditor, {
                boardId: this.board.id,
                item: item,
                itemTypes: this.d.item_types,
                features: this.features,
                palette: this.board.palette,
                period: this.state.period,
                dateFrom: this.state.dateFrom,
                dateTo: this.state.dateTo,
                onSaved: () => this.load(true),
                onLocked: (label) => this.proLocked(label),
            });
        }

        deleteItem(item) {
            this.dialog.add(ElafConfirmDialog, {
                title: this.env._t("Remove item"),
                body: sprintf(this.env._t("Remove “%s” from this dashboard?"), item.name),
                confirm: async () => {
                    await this.orm.call("elaf.dash.item", "editor_delete", [[item.id]]);
                    await this.load();
                },
                cancel: () => {},
            });
        }

        toggleDetails(item) {
            this.state.details[item.id] = !this.state.details[item.id];
        }

        openRecords(item, domain = null, title = null) {
            const data = this.itemData(item);
            if (!data.ok || item.action_on_click === "none") {
                return;
            }
            this.action.doAction({
                type: "ir.actions.act_window",
                name: title || item.name,
                res_model: item.model,
                views: [
                    [false, "list"],
                    [false, "form"],
                ],
                domain: domain || data.open_domain,
                target: "current",
            });
        }

        /** Template handler (OWL 1 appends the event: never pass it as a domain). */
        openItemRecords(item) {
            this.openRecords(item);
        }

        /** Callbacks given to item body components (OWL 1 templates have no arrow functions). */
        openHandler(item) {
            return (domain, title) => this.openRecords(item, domain, title);
        }

        recordHandler(item) {
            return (id) => this.openRecord(item, id);
        }

        openRecord(item, id) {
            this.action.doAction({
                type: "ir.actions.act_window",
                res_model: item.model,
                res_id: id,
                views: [[false, "form"]],
                target: "current",
            });
        }

        onPointClick(item, index) {
            const data = this.itemData(item);
            if (!data.domains || data.domains[index] === undefined) {
                return;
            }
            this.openRecords(item, data.domains[index], `${item.name}: ${data.labels[index]}`);
        }

        pointClickHandler(item) {
            return (index, params) => this.onPointClick(item, index, params);
        }

        onKpiKey(item, ev) {
            if (ev.key === "Enter" || ev.key === " ") {
                ev.preventDefault();
                this.openRecords(item);
            }
        }

        barWidth(value, data) {
            const max = Math.max(...data.values.map((v) => Math.abs(v || 0)), 1);
            return `width: ${Math.round((Math.abs(value || 0) * 100) / max)}%`;
        }

        targetStyle(data) {
            return `width: ${Math.max(0, Math.min(100, data.target_pct || 0))}%`;
        }

        progressStyle(pct) {
            return `width: ${pct || 0}%`;
        }

        toneOf(pct) {
            return pct >= 100 ? "bad" : pct >= 80 ? "warn" : "";
        }

        periodText(data) {
            if (!data || !data.period || !data.period.start) {
                return this.env._t("All time");
            }
            return `${data.period.start} → ${data.period.end || "…"}`;
        }
    }

    // Odoo 14: patchable (web.patchMixin) so that the Pro edition can extend it with a subclass patch.
    const ElafDashBoard = patchMixin(ElafDashBoardBase);

    // Odoo 14: legacy client action hosting the component (15: registry.category("actions"))
    core.action_registry.add("elaf_dashboard_studio_lite.board", makeClientAction(ElafDashBoard));

    return { GRID_COLUMNS, ROW_HEIGHT, GRID_GAP, ElafDashBoard };
});
