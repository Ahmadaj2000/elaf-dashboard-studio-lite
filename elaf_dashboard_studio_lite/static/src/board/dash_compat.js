odoo.define("elaf_dashboard_studio_lite.compat", function (require) {
    "use strict";

    /**
     * Odoo 14 compatibility layer.
     *
     * Odoo 14 runs the legacy web client: no ES modules, no service-based action registry, no
     * `useService`, no dialog service, no `@web/core/registry`. The OWL 1 components of the 15.0
     * code are kept as they are and mounted by a legacy client action (`AbstractAction` +
     * `ComponentWrapper`, as in Access Studio 14 and Cash Flow 14). This module gives them the
     * small part of Odoo 15's API they use, with the same shapes:
     *
     *  - `useService(name)`: `orm`, `action`, `notification`, `dialog`. The client action builds
     *    the services on the legacy widget (`_rpc`, `do_action`, `displayNotification`) and passes
     *    them to the root component, which puts them in its sub-environment for its children.
     *  - `orm.call` rejects like Odoo 15 (`{message, data: {message, ...}}`) and marks the legacy
     *    RPC error handled; an error no component catches is shown as a notification.
     *  - `ElafDialog`: base class of the dialogs (15: subclasses of `@web/core/dialog/dialog`):
     *    same `bodyTemplate` / `footerTemplate` / `size` / `contentClass` / `title` / `close`
     *    contract, rendered in Odoo 14's OWL dialog (`web.OwlDialog`, a portal in `body`).
     *  - `ElafDialogHost`: renders the dialogs opened with `dialog.add(Class, props)`.
     *  - `ElafConfirmDialog`: 15's `ConfirmationDialog` (title, body, confirm, cancel).
     *  - `registry.category(name)`: add / get / contains / getAll / getEntries.
     *  - `useEffect` (15: `@web/core/utils/hooks`), `sprintf`, `isRtl`, `loadJS`.
     */
    const AbstractAction = require("web.AbstractAction");
    const ajax = require("web.ajax");
    const core = require("web.core");
    const OwlDialog = require("web.OwlDialog");
    const { ComponentWrapper } = require("web.OwlCompatibility");

    const { Component, QWeb } = owl;
    const { onMounted, onPatched, onWillPatch, onWillUnmount, useSubEnv } = owl.hooks;

    const sprintf = _.str.sprintf;

    // ------------------------------------------------------------------ registry
    class Category {
        constructor() {
            this.content = {};
        }
        add(key, value) {
            this.content[key] = value;
            return this;
        }
        get(key, defaultValue) {
            if (key in this.content) {
                return this.content[key];
            }
            if (arguments.length > 1) {
                return defaultValue;
            }
            throw new Error(`Cannot find ${key} in this registry!`);
        }
        contains(key) {
            return key in this.content;
        }
        getAll() {
            return Object.values(this.content);
        }
        getEntries() {
            return Object.entries(this.content);
        }
    }
    const categories = {};
    const registry = {
        category(name) {
            if (!categories[name]) {
                categories[name] = new Category();
            }
            return categories[name];
        },
    };

    // ------------------------------------------------------------------ helpers
    function isRtl() {
        return core._t.database.parameters.direction === "rtl";
    }

    function loadJS(url) {
        return ajax.loadJS(url);
    }

    /** Odoo 15's useEffect (@web/core/utils/hooks). */
    function useEffect(effect, computeDependencies = () => [NaN]) {
        const noop = () => {};
        let cleanup, dependencies;
        let applied = false;
        onMounted(() => {
            // Odoo 14: ``mounted`` may be called twice (ComponentWrapper.on_attach_callback)
            if (applied) {
                return;
            }
            applied = true;
            dependencies = computeDependencies();
            cleanup = effect(...dependencies) || noop;
        });
        let shouldReapplyOnPatch = false;
        onWillPatch(() => {
            const newDeps = computeDependencies();
            shouldReapplyOnPatch = newDeps.some((val, i) => val !== dependencies[i]);
            if (shouldReapplyOnPatch) {
                cleanup();
                dependencies = newDeps;
            }
        });
        onPatched(() => {
            if (shouldReapplyOnPatch) {
                cleanup = effect(...dependencies) || noop;
            }
        });
        onWillUnmount(() => {
            if (applied) {
                applied = false;
                cleanup();
            }
        });
    }

    // ------------------------------------------------------------------ services
    /** An Odoo 15 RPCError-like object from a legacy RPC rejection ({message, event}). */
    function rpcError(reason) {
        if (reason && reason.event && reason.event.preventDefault) {
            // handled here: no legacy crash dialog (an uncaught error is notified below)
            reason.event.preventDefault();
        }
        const err = reason && reason.message && typeof reason.message === "object" ? reason.message : reason;
        const data = (err && err.data) || {};
        const message = data.message || (err && typeof err.message === "string" && err.message) || String(err);
        return { elafDashRpcError: true, message, data: Object.assign({ message }, data) };
    }

    /** View type of the legacy view registry: actions built by the server say 'tree'. */
    function legacyAction(action) {
        if (action && typeof action === "object" && Array.isArray(action.views)) {
            return Object.assign({}, action, {
                views: action.views.map(([id, type]) => [id, type === "tree" ? "list" : type]),
            });
        }
        return action;
    }

    function makeDialogService() {
        let nextId = 1;
        const service = {
            list: [],
            hosts: new Set(),
            add(Class, props) {
                const id = nextId++;
                const close = () => {
                    const index = service.list.findIndex((d) => d.id === id);
                    if (index >= 0) {
                        service.list.splice(index, 1);
                        service.refresh();
                    }
                };
                service.list.push({ id, Class, props: Object.assign({}, props, { close }) });
                service.refresh();
                return close;
            },
            refresh() {
                for (const host of service.hosts) {
                    host.render();
                }
            },
            closeAll() {
                service.list.splice(0);
                service.refresh();
            },
        };
        return service;
    }

    function makeServices(widget) {
        const notify = (message, options) => {
            const o = options || {};
            return widget.displayNotification({
                message,
                title: o.title,
                type: o.type || "warning",
                sticky: !!o.sticky,
                buttons: (o.buttons || []).map((b) => ({
                    text: b.name,
                    primary: !!b.primary,
                    click: b.onClick,
                })),
            });
        };
        return {
            orm: {
                call(model, method, args, kwargs) {
                    return widget
                        ._rpc({ model, method, args: args || [], kwargs: kwargs || {} })
                        .then((result) => result, (reason) => Promise.reject(rpcError(reason)));
                },
            },
            action: {
                doAction(action, options) {
                    const opts = {};
                    if (options && options.onClose) {
                        opts.on_close = options.onClose;
                    }
                    return widget.do_action(legacyAction(action), opts);
                },
            },
            notification: { add: notify },
            dialog: makeDialogService(),
        };
    }

    // An RPC error no component catches: Odoo 15 shows it in an error dialog; here a notification
    // (the legacy crash manager only reports Error instances).
    window.addEventListener("unhandledrejection", (ev) => {
        if (ev.reason && ev.reason.elafDashRpcError) {
            ev.preventDefault();
            core.bus.trigger("elaf_dash_unhandled_error", ev.reason.message);
        }
    });

    /**
     * Odoo 15's useService for the components of a dashboard client action. The root component
     * receives the services in its props (from the client action) and shares them with its
     * children through its sub-environment.
     */
    function useService(name) {
        const component = Component.current;
        if (!component.env.elafDashServices) {
            const services = component.props.services;
            if (!services) {
                throw new Error("Dashboard Studio: no services for " + component.constructor.name);
            }
            useSubEnv({ elafDashServices: services });
        }
        return component.env.elafDashServices[name];
    }

    /** Legacy client action mounting an OWL 1 component (15: registry.category("actions")). */
    function makeClientAction(OwlComponent) {
        return AbstractAction.extend({
            hasControlPanel: false,

            init(parent, action) {
                this._super(...arguments);
                this.action = action;
            },

            async start() {
                await this._super(...arguments);
                this.services = makeServices(this);
                this._onUnhandled = (message) => this.services.notification.add(message, { type: "danger" });
                core.bus.on("elaf_dash_unhandled_error", this, this._onUnhandled);
                this.component = new ComponentWrapper(this, OwlComponent, {
                    action: this.action,
                    services: this.services,
                });
                await this.component.mount(this.el);
            },

            on_attach_callback() {
                this._super(...arguments);
                if (this.component) {
                    this.component.on_attach_callback();
                }
            },

            on_detach_callback() {
                if (this.component) {
                    this.component.on_detach_callback();
                }
                this._super(...arguments);
            },

            destroy() {
                core.bus.off("elaf_dash_unhandled_error", this, this._onUnhandled);
                if (this.services) {
                    this.services.dialog.closeAll();
                }
                if (this.component) {
                    this.component.destroy();
                    this.component = null;
                }
                this._super(...arguments);
            },
        });
    }

    // ------------------------------------------------------------------ dialogs
    // Odoo 14's OWL dialog, registered globally: subclasses of ElafDialog set their own
    // `components` (charts), which must not hide it.
    if (!QWeb.components.ElafDashOwlDialog) {
        QWeb.registerComponent("ElafDashOwlDialog", OwlDialog);
    }

    const OWL_SIZES = { "modal-xl": "extra-large", "modal-lg": "large", "modal-md": "medium", "modal-sm": "small" };

    /** Odoo 15's Dialog contract (bodyTemplate, footerTemplate, size, contentClass, title, close). */
    class ElafDialog extends Component {
        setup() {
            this.close = this.close.bind(this);
            this.contentClass = this.constructor.contentClass;
            this.size = this.constructor.size;
            this.title = this.constructor.title;
        }

        get owlSize() {
            return OWL_SIZES[this.size] || "large";
        }

        get owlContentClass() {
            return this.contentClass || "";
        }

        close() {
            this.props.close();
        }
    }
    ElafDialog.template = "elaf_dashboard_studio_lite.Dialog";
    ElafDialog.bodyTemplate = "elaf_dashboard_studio_lite.DialogBodyEmpty";
    ElafDialog.footerTemplate = "elaf_dashboard_studio_lite.DialogFooterDefault";
    ElafDialog.contentClass = null;
    ElafDialog.size = "modal-lg";
    ElafDialog.title = "Odoo";

    /** Odoo 15's ConfirmationDialog: props title, body, confirm, cancel. */
    class ElafConfirmDialog extends ElafDialog {
        setup() {
            super.setup();
            this.title = this.props.title || this.env._t("Confirmation");
        }

        async _confirm() {
            if (this.props.confirm) {
                await this.props.confirm();
            }
            this.close();
        }

        _cancel() {
            if (this.props.cancel) {
                this.props.cancel();
            }
            this.close();
        }
    }
    ElafConfirmDialog.bodyTemplate = "elaf_dashboard_studio_lite.ConfirmBody";
    ElafConfirmDialog.footerTemplate = "elaf_dashboard_studio_lite.ConfirmFooter";
    ElafConfirmDialog.size = "modal-md";

    /** Renders the dialogs of the dialog service (15: the web client's DialogContainer). */
    class ElafDialogHost extends Component {
        setup() {
            this.service = useService("dialog");
            this.service.hosts.add(this);
            onWillUnmount(() => this.service.hosts.delete(this));
        }

        get dialogs() {
            return this.service.list;
        }
    }
    ElafDialogHost.template = "elaf_dashboard_studio_lite.DialogHost";

    return {
        ElafConfirmDialog,
        ElafDialog,
        ElafDialogHost,
        isRtl,
        loadJS,
        makeClientAction,
        registry,
        sprintf,
        useEffect,
        useService,
    };
});
