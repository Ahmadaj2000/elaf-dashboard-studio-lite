"""RPC endpoints of the board client action, the item editor and the comparison page.

Every method re-checks the caller's group and record access (they are reachable by
``orm.call`` from the browser). Data is always computed in the caller's environment.
"""
from odoo import api, models
from odoo.exceptions import AccessError, UserError

from .dash_edition import LITE_ITEM_TYPES, LITE_MAX_BOARDS, LITE_MAX_ITEMS, LITE_PERIODS, PRO_URL, SUPPORT_EMAIL
from .dash_engine import DATE_TYPES, GROUP_TYPES, MEASURE_TYPES

USER_GROUP = 'elaf_dashboard_studio_lite.group_dash_user'
MANAGER_GROUP = 'elaf_dashboard_studio_lite.group_dash_manager'


def _check_user(env):
    if not env.user.has_group(USER_GROUP):
        raise AccessError(env._("You need the Dashboards / User access right."))


class ElafDashBoardUi(models.Model):
    _inherit = 'elaf.dash.board'

    # ------------------------------------------------------------------ catalogue
    @api.model
    def _elaf_item_type_catalogue(self):
        """Every item type, Lite and Pro, with its lock state (Pro types visible but locked)."""
        _ = self.env._
        allowed = self.env['elaf.dash.edition']._elaf_allowed_item_types()
        # Dicts, not tuples: Odoo's term extractor mis-reads tuples that follow a _() call.
        labels = {
            'kpi': _("KPI card"),
            'bar': _("Bar"),
            'line': _("Line"),
            'pie': _("Pie"),
            'list': _("List"),
            'stacked_bar': _("Stacked bar"),
            'combo': _("Bar + line"),
            'funnel': _("Funnel"),
            'gauge': _("Gauge"),
            'heatmap': _("Heatmap"),
            'scatter': _("Scatter"),
            'radar': _("Radar"),
            'treemap': _("Treemap"),
            'map': _("By country"),
            'pivot': _("Pivot table"),
            'todo': _("To-do list"),
        }
        # Material Symbols names (Odoo 20 `oi` icons with data-icon).
        icons = {
            'kpi': 'tag',
            'bar': 'bar_chart',
            'line': 'show_chart',
            'pie': 'pie_chart',
            'list': 'format_list_bulleted',
            'stacked_bar': 'bar_chart',
            'combo': 'area_chart',
            'funnel': 'filter_alt',
            'gauge': 'speed',
            'heatmap': 'grid_view',
            'scatter': 'grain',
            'radar': 'crisis_alert',
            'treemap': 'view_module',
            'map': 'public',
            'pivot': 'table_chart',
            'todo': 'check_box',
        }
        return [{'key': k, 'label': labels[k], 'icon': icons[k], 'locked': k not in allowed} for k in labels]

    @api.model
    def _elaf_period_catalogue(self):
        _ = self.env._
        allowed = self.env['elaf.dash.edition']._elaf_allowed_periods()
        labels = {
            'all': _("All time"),
            'today': _("Today"),
            'this_week': _("This week"),
            'this_month': _("This month"),
            'this_quarter': _("This quarter"),
            'this_year': _("This year"),
            'yesterday': _("Yesterday"),
            'last_week': _("Last week"),
            'last_month': _("Last month"),
            'last_quarter': _("Last quarter"),
            'last_year': _("Last year"),
            'last_7': _("Last 7 days"),
            'last_30': _("Last 30 days"),
            'last_90': _("Last 90 days"),
            'last_365': _("Last 365 days"),
            'custom': _("Custom range"),
        }
        return [{'key': k, 'label': labels[k], 'locked': k not in allowed} for k in labels]

    @api.model
    def _elaf_pro_feature_labels(self):
        _ = self.env._
        return [
            _("Unlimited dashboards and items"),
            _("11 more item types: stacked bar, bar + line, funnel, gauge, heatmap, scatter, radar, treemap, "
              "by country, pivot table, to-do list"),
            _("Ask the AI for an item or a whole dashboard, and “Explain this chart” (your own API key)"),
            _("Share dashboards with users and groups (each sees their own numbers)"),
            _("Threshold alerts by e-mail, chatter and activity"),
            _("Scheduled PDF digests by e-mail"),
            _("Export items to Excel, CSV and PNG; dashboards to JSON"),
            _("Drill down by any second field"),
            _("8 ready templates for your installed apps"),
            _("TV mode with auto-refresh and rotation"),
            _("More date filters and a dashboard menu entry"),
            _("Multi-company dashboards"),
        ]

    @api.model
    def _elaf_features(self):
        """Feature switches of the client (Pro turns them on)."""
        return {'share': False, 'ai': False, 'alerts': False, 'schedules': False, 'export': False,
                'drill': False, 'templates': False, 'tv': False, 'pin': False, 'import': False}

    # ------------------------------------------------------------------ board loading
    def _elaf_board_meta(self):
        self.ensure_one()
        return {
            'id': self.id,
            'name': self.name,
            'palette': self.palette,
            'default_period': self.default_period,
            'default_date_from': self.default_date_from and str(self.default_date_from) or False,
            'default_date_to': self.default_date_to and str(self.default_date_to) or False,
            'owner': self.owner_id.name,
            'company': self.company_id.name or '',
            'can_edit': self._elaf_dash_can_edit(),
            'is_mine': self.owner_id == self.env.user,
        }

    @api.model
    def load_board(self, board_id=None, period=None, date_from=None, date_to=None, force=False):
        """Everything the board client action needs, in one RPC."""
        _check_user(self.env)
        edition = self.env['elaf.dash.edition']
        usage = edition._elaf_usage()
        boards = self.search([])
        board = self.browse(int(board_id)).exists() if board_id else self.browse()
        if board:
            board.check_access('read')
        else:
            board = boards[:1]
        result = {
            'boards': [{'id': b.id, 'name': b.name, 'owner': b.owner_id.name,
                        'is_mine': b.owner_id == self.env.user} for b in boards],
            'usage': usage,
            'milestone': edition._elaf_milestone(usage),
            'is_manager': self.env.user.has_group(MANAGER_GROUP),
            'can_create': self.has_access('create'),
            'locked_features': [] if usage['is_pro'] else self._elaf_pro_feature_labels(),
            'item_types': self._elaf_item_type_catalogue(),
            'periods': self._elaf_period_catalogue(),
            'features': self._elaf_features(),
            'board': False,
            'items': [],
            'data': {},
        }
        if not board:
            return result
        period = period or board.default_period or 'all'
        if period == 'custom' and not (date_from or date_to):
            date_from, date_to = board.default_date_from, board.default_date_to
        edition._elaf_check_period(period)
        Engine = self.env['elaf.dash.engine']
        start, end = Engine._elaf_period_range(period, date_from, date_to)
        result.update({
            'board': board._elaf_board_meta(),
            'period': {'key': period, 'start': start and str(start) or False, 'end': end and str(end) or False},
            'items': [item._elaf_config() for item in board.item_ids],
            'data': self.env['elaf.dash.item'].get_data(board.item_ids.ids, start and str(start), end and str(end),
                                                        period=period, force=force),
        })
        return self._elaf_load_board_extend(result, board)

    @api.model
    def _elaf_load_board_extend(self, result, board):
        """Hook: Pro adds its panels."""
        return result

    @api.model
    def create_board(self, name):
        _check_user(self.env)
        board = self.create({'name': (name or '').strip() or self.env._("My dashboard")})
        return board.id

    def rename_board(self, name, default_period=None):
        self.ensure_one()
        self._elaf_dash_check_edit()
        vals = {}
        if name and name.strip():
            vals['name'] = name.strip()
        if default_period:
            vals['default_period'] = default_period
        if vals:
            self.write(vals)
        return True

    # ------------------------------------------------------------------ comparison page
    @api.model
    def get_edition_comparison(self):
        _check_user(self.env)
        _ = self.env._
        usage = self.env['elaf.dash.edition']._elaf_usage()
        boards = self.search([])
        items = boards.item_ids
        yes, no = True, False
        features = [
            (_("Live items computed with each viewer's own access rights"), yes, yes),
            (_("KPI card with previous-period change and target"), yes, yes),
            (_("Bar, line, pie and list items"), yes, yes),
            (_("“Open records” with the filter in plain words"), yes, yes),
            (_("Drag and resize layout, Arabic right-to-left charts"), yes, yes),
            (_("Dashboards"), str(LITE_MAX_BOARDS), _("Unlimited")),
            (_("Items"), str(LITE_MAX_ITEMS), _("Unlimited")),
            (_("Date filters"), _("6"), _("15")),
            (_("Companies"), _("One"), _("Multi-company")),
            (_("Stacked bar, bar + line, funnel, gauge, heatmap, scatter, radar, treemap, by country"), no, yes),
            (_("Pivot table and to-do list items"), no, yes),
            (_("AI: ask for an item or a dashboard, explain a chart (your own Anthropic key)"), no, yes),
            (_("Sharing with users and groups"), no, yes),
            (_("Threshold alerts (e-mail, chatter, activity)"), no, yes),
            (_("Scheduled PDF digests"), no, yes),
            (_("Export to Excel, CSV, PNG; dashboard export and import"), no, yes),
            (_("Drill down by a second field"), no, yes),
            (_("8 ready templates"), _("Starter only"), yes),
            (_("TV mode with rotation"), no, yes),
            (_("Dashboard as its own menu entry"), no, yes),
        ]
        return {
            'usage': usage,
            'pro_url': PRO_URL,
            'support_email': SUPPORT_EMAIL,
            'features': [{'label': f[0], 'lite': f[1], 'pro': f[2]} for f in features],
            'limits': [
                _("%s dashboard in the database.", LITE_MAX_BOARDS),
                _("Up to %s items in total.", LITE_MAX_ITEMS),
                _("Item types: KPI, bar, line, pie and list."),
                _("One company."),
                _("No sharing: the dashboard is visible to its owner and to dashboard managers."),
                _("No AI, alerts, scheduled e-mails, exports, templates (except the Starter board), "
                  "drill-down by a second field or TV mode."),
                _("Existing items keep working when a limit is reached and can always be edited or removed."),
            ],
            'value': {
                'boards': len(boards),
                'items': len(items),
                'models': len(set(items.mapped('model_name'))),
                'kpis': len(items.filtered(lambda i: i.item_type == 'kpi')),
                'charts': len(items.filtered(lambda i: i.item_type in ('bar', 'line', 'pie'))),
                'lists': len(items.filtered(lambda i: i.item_type == 'list')),
            },
        }


class ElafDashItemEditor(models.Model):
    _inherit = 'elaf.dash.item'

    @api.model
    def editor_models(self, search=''):
        """Models the user may build items on (name contains ``search``)."""
        _check_user(self.env)
        Engine = self.env['elaf.dash.engine']
        domain = [('transient', '=', False), ('abstract', '=', False)] if 'abstract' in self.env['ir.model']._fields \
            else [('transient', '=', False)]
        if search:
            domain += ['|', ('name', 'ilike', search), ('model', 'ilike', search)]
        # sudo: lists model names only; each one is then checked with the user's own rights.
        models_ = self.env['ir.model'].sudo().search(domain, order='name')
        result = []
        for rec in models_:
            if Engine._elaf_model_allowed(rec.model):
                result.append({'model': rec.model, 'name': rec.name})
            if len(result) >= 60:
                break
        return result

    @api.model
    def editor_fields(self, model_name):
        """Readable fields of a model, sorted by role."""
        _check_user(self.env)
        Engine = self.env['elaf.dash.engine']
        Model = Engine._elaf_check_model(model_name)
        readable = Engine._elaf_readable_fields(model_name)
        out = {'measures': [], 'groups': [], 'dates': [], 'columns': []}
        for fname, desc in sorted(readable.items(), key=lambda kv: (kv[1].get('string') or kv[0]).lower()):
            field = Model._fields.get(fname)
            if not field:
                continue
            entry = {'name': fname, 'label': desc.get('string') or fname, 'type': field.type}
            if field.type in MEASURE_TYPES and field.store and field.column_type and fname != 'id':
                out['measures'].append(entry)
            if field.type in DATE_TYPES and field.store:
                out['dates'].append(entry)
            if field.type in GROUP_TYPES and field.store and (field.type == 'many2many' or field.column_type) \
                    and (not field.relational or Engine._elaf_model_allowed(field.comodel_name)):
                out['groups'].append(entry)
            if field.type not in ('binary', 'html', 'json', 'properties', 'properties_definition', 'one2many') \
                    and (not field.relational or Engine._elaf_model_allowed(field.comodel_name)):
                out['columns'].append(entry)
        return out

    @api.model
    def editor_describe(self, model_name, domain):
        """The filter in plain words, or the reason it is refused."""
        _check_user(self.env)
        Engine = self.env['elaf.dash.engine']
        try:
            Engine._elaf_check_model(model_name)
            parsed = Engine._elaf_parse_domain(model_name, domain or '[]')
            return {'ok': True, 'words': Engine._elaf_describe_domain(model_name, parsed)}
        except (UserError, AccessError) as exc:
            return {'ok': False, 'message': exc.args[0] if exc.args else str(exc)}

    @api.model
    def editor_preview(self, spec, board_id=None, period=None, date_from=None, date_to=None):
        """Compute an unsaved spec (same validation as saving)."""
        _check_user(self.env)
        board = self.env['elaf.dash.board'].browse(int(board_id)).exists() if board_id else None
        if board:
            board.check_access('read')
        item_type = spec.get('item_type') or 'kpi'
        try:
            self.env['elaf.dash.edition']._elaf_check_item_type(item_type)
            self.env['elaf.dash.edition']._elaf_check_period(period or 'all')
            full = dict(spec, period=period or 'all', date_from=date_from, date_to=date_to)
            data = self.env['elaf.dash.engine']._elaf_compute(full, item_type, board)
            data['ok'] = True
            return data
        except AccessError as exc:
            return {'ok': False, 'error_kind': 'access', 'message': exc.args[0] if exc.args else str(exc)}
        except UserError as exc:
            return {'ok': False, 'error_kind': 'invalid', 'message': exc.args[0] if exc.args else str(exc)}

    @api.model
    def editor_save(self, board_id, item_id, spec):
        """Create or update an item from the editor. Returns its configuration."""
        _check_user(self.env)
        board = self.env['elaf.dash.board'].browse(int(board_id)).exists()
        if not board:
            raise UserError(self.env._("This dashboard no longer exists."))
        board._elaf_dash_check_edit()
        vals = self._elaf_vals_from_spec(spec, board)
        if item_id:
            item = self.browse(int(item_id)).exists()
            if not item or item.board_id != board:
                raise UserError(self.env._("This item no longer exists."))
            vals.pop('board_id', None)
            item.write(vals)
        else:
            if 'layout_y' not in vals:
                bottom = max([i.layout_y + i.layout_h for i in board.item_ids] or [0])
                vals.update({'layout_x': 0, 'layout_y': bottom,
                             'layout_w': 3 if vals.get('item_type') == 'kpi' else 6,
                             'layout_h': 2 if vals.get('item_type') == 'kpi' else 4})
            item = self.create(vals)
        return item._elaf_config()

    def editor_delete(self):
        _check_user(self.env)
        for item in self:
            item.board_id._elaf_dash_check_edit()
        self.unlink()
        return True
