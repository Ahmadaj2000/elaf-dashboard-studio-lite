odoo.define("elaf_dashboard_studio_lite.editor", function (require) {
    "use strict";

    // Odoo 14: odoo.define module (15: @elaf_dashboard_studio_lite/editor/dash_editor)
    const { ElafDialog, useEffect, useService } = require("elaf_dashboard_studio_lite.compat");
    const { ElafDashChart } = require("elaf_dashboard_studio_lite.chart");
    const { chartBuilders, formatNumber, itemBodies } = require("elaf_dashboard_studio_lite.utils");
    const { onWillStart, onWillUnmount, useState } = owl.hooks;

    const DEFAULT_SPEC = {
        name: "",
        description: "",
        item_type: "kpi",
        model: "",
        domain: "[]",
        date_field: false,
        measure: false,
        aggregation: "count",
        groupby: false,
        granularity: "month",
        sort: "value_desc",
        limit: 10,
        compare_previous: false,
        invert_sign: false,
        target_value: 0,
        number_format: "auto",
        prefix: "",
        suffix: "",
        color: "",
        bar_horizontal: false,
        line_area: false,
        pie_doughnut: false,
        show_legend: true,
        list_mode: "grouped",
        list_fields: [],
        action_on_click: "open",
    };

    /**
     * Odoo 14: a subclass of ``ElafDialog`` (compat), Odoo 15's ``Dialog`` contract: its template
     * renders ``bodyTemplate`` and ``footerTemplate`` (16+: a ``Dialog`` component with slots).
     * Props: boardId, item (or null), itemTypes, palette, period, dateFrom, dateTo, onSaved,
     * onLocked, close, initialSpec, features.
     */
    class ElafDashItemEditor extends ElafDialog {
        static bodyTemplate = "elaf_dashboard_studio_lite.ItemEditor";
        static footerTemplate = "elaf_dashboard_studio_lite.ItemEditorFooter";
        static components = { ElafDashChart };
        static size = "modal-xl";
        static contentClass = "o_elaf_dash_editor_dialog";

        setup() {
            super.setup();
            this.title = this.props.item ? this.env._t("Edit item") : this.env._t("New item");
            this.orm = useService("orm");
            const item = this.props.item;
            const spec = { ...DEFAULT_SPEC };
            if (item) {
                Object.assign(spec, item.spec, {
                    name: item.name,
                    description: item.description,
                    item_type: item.item_type,
                    number_format: item.number_format,
                    prefix: item.prefix,
                    suffix: item.suffix,
                    color: item.color,
                    bar_horizontal: item.bar_horizontal,
                    line_area: item.line_area,
                    pie_doughnut: item.pie_doughnut,
                    show_legend: item.show_legend,
                    action_on_click: item.action_on_click,
                });
            }
            if (this.props.initialSpec) {
                Object.assign(spec, this.props.initialSpec);
            }
            this.state = useState({
                spec,
                modelLabel: item ? item.model_label : "",
                modelSearch: "",
                models: [],
                showModels: false,
                fields: { measures: [], groups: [], dates: [], columns: [] },
                words: [],
                domainError: "",
                preview: null,
                previewLoading: false,
                saving: false,
                error: "",
            });
            this.previewTimer = null;
            this.searchTimer = null;
            onWillStart(async () => {
                if (spec.model) {
                    await this.loadFields(spec.model);
                }
            });
            useEffect(
                () => {
                    this.schedulePreview();
                },
                () => [JSON.stringify(this.state.spec)]
            );
            onWillUnmount(() => {
                clearTimeout(this.previewTimer);
                clearTimeout(this.searchTimer);
            });
        }

        get modelPlaceholder() {
            return this.state.modelLabel || this.env._t("Search a model: Contacts, Sales Order, Invoice...");
        }

        get spec() {
            return this.state.spec;
        }

        get needsGroupby() {
            return !["kpi", "gauge", "todo"].includes(this.spec.item_type) && !(this.spec.item_type === "list" && this.spec.list_mode === "flat");
        }

        get groupIsDate() {
            const field = this.state.fields.groups.find((f) => f.name === this.spec.groupby);
            return Boolean(field && ["date", "datetime"].includes(field.type));
        }

        get previewCfg() {
            return { ...this.spec, id: 0, model_label: this.state.modelLabel };
        }

        get previewBoard() {
            return { palette: this.props.palette };
        }

        get previewIsChart() {
            return chartBuilders.contains(this.spec.item_type);
        }

        get previewBody() {
            return itemBodies.contains(this.spec.item_type) ? itemBodies.get(this.spec.item_type) : null;
        }

        fmt(value) {
            return formatNumber(value, this.spec, this.state.preview && this.state.preview.currency);
        }

        noop() {}

        // ------------------------------------------------------------------ type and model
        pickType(type) {
            if (type.locked) {
                this.props.onLocked(type.label);
                return;
            }
            this.spec.item_type = type.key;
            if (type.key !== "kpi" && !this.spec.groupby && this.state.fields.groups.length) {
                const date = this.state.fields.groups.find((f) => f.name === this.spec.date_field);
                this.spec.groupby = date ? date.name : this.state.fields.groups[0].name;
                this.syncSort();
            }
            if (!this.spec.name) {
                this.spec.name = type.label;
            }
        }

        onModelInput(ev) {
            this.state.modelSearch = ev.target.value;
            this.state.showModels = true;
            clearTimeout(this.searchTimer);
            this.searchTimer = setTimeout(() => this.searchModels(), 250);
        }

        async searchModels() {
            this.state.models = await this.orm.call("elaf.dash.item", "editor_models", [this.state.modelSearch || ""]);
        }

        async openModels() {
            this.state.showModels = true;
            if (!this.state.models.length) {
                await this.searchModels();
            }
        }

        async pickModel(model) {
            this.state.showModels = false;
            this.state.modelSearch = "";
            if (model.model === this.spec.model) {
                return;
            }
            this.state.modelLabel = model.name;
            Object.assign(this.spec, {
                model: model.model,
                domain: "[]",
                date_field: false,
                measure: false,
                aggregation: "count",
                groupby: false,
                list_fields: [],
            });
            await this.loadFields(model.model);
            const dates = this.state.fields.dates;
            const preferred = dates.find((f) => ["date", "date_order", "invoice_date", "create_date"].includes(f.name));
            this.spec.date_field = preferred ? preferred.name : false;
            if (this.spec.item_type !== "kpi" && this.state.fields.groups.length) {
                this.spec.groupby = this.spec.date_field || this.state.fields.groups[0].name;
                this.syncSort();
            }
        }

        /** A group-by on a date starts as a time axis (oldest first); any other one as a ranking. */
        syncSort() {
            const isDate = this.state.fields.dates.some((f) => f.name === this.spec.groupby);
            this.spec.sort = isDate ? "label_asc" : "value_desc";
        }

        async loadFields(model) {
            try {
                this.state.fields = await this.orm.call("elaf.dash.item", "editor_fields", [model]);
            } catch (e) {
                this.state.error = (e && e.data && e.data.message) || String(e);
            }
        }

        // ------------------------------------------------------------------ inputs
        setField(name, ev) {
            const target = ev.target;
            let value = target.type === "checkbox" ? target.checked : target.value;
            if (["limit"].includes(name)) {
                value = parseInt(value || "0", 10) || 0;
            } else if (["target_value"].includes(name)) {
                value = parseFloat(value || "0") || 0;
            } else if (["date_field", "measure", "groupby", "groupby2", "measure2"].includes(name) && !value) {
                value = false;
            }
            this.spec[name] = value;
            if (name === "groupby" && value) {
                this.syncSort();
            }
            if (name === "aggregation" && value === "count") {
                this.spec.measure = false;
                this.spec.invert_sign = false;
            }
            if (name === "measure" && value && this.spec.aggregation === "count") {
                this.spec.aggregation = "sum";
            }
        }

        setColumns(ev) {
            this.spec.list_fields = [...ev.target.selectedOptions].map((o) => o.value);
        }

        // ------------------------------------------------------------------ preview and save
        schedulePreview() {
            clearTimeout(this.previewTimer);
            this.previewTimer = setTimeout(() => this.preview(), 450);
        }

        async preview() {
            if (!this.spec.model) {
                this.state.preview = null;
                return;
            }
            // Only the latest preview may be shown (answers can arrive out of order).
            const seq = (this.previewSeq = (this.previewSeq || 0) + 1);
            this.state.previewLoading = true;
            try {
                const [words, data] = await Promise.all([
                    this.orm.call("elaf.dash.item", "editor_describe", [this.spec.model, this.spec.domain || "[]"]),
                    this.orm.call("elaf.dash.item", "editor_preview", [this.spec, this.props.boardId], {
                        period: this.props.period || "all",
                        date_from: this.props.period === "custom" ? this.props.dateFrom || false : false,
                        date_to: this.props.period === "custom" ? this.props.dateTo || false : false,
                    }),
                ]);
                if (seq !== this.previewSeq) {
                    return;
                }
                this.state.words = words.ok ? words.words : [];
                this.state.domainError = words.ok ? "" : words.message;
                this.state.preview = data;
            } catch (e) {
                if (seq === this.previewSeq) {
                    this.state.preview = { ok: false, message: (e && e.data && e.data.message) || String(e) };
                }
            } finally {
                if (seq === this.previewSeq) {
                    this.state.previewLoading = false;
                }
            }
        }

        async save() {
            if (!this.spec.model) {
                this.state.error = this.env._t("Choose a data source first.");
                return;
            }
            this.state.saving = true;
            this.state.error = "";
            try {
                await this.orm.call("elaf.dash.item", "editor_save", [
                    this.props.boardId,
                    this.props.item ? this.props.item.id : false,
                    this.spec,
                ]);
                this.props.onSaved();
                this.props.close();
            } catch (e) {
                this.state.error = (e && e.data && e.data.message) || String(e);
            } finally {
                this.state.saving = false;
            }
        }
    }

    return { ElafDashItemEditor };
});
