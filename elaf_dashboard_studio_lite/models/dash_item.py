import logging
import re

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from . import dash_engine
from .dash_engine import AGGREGATIONS, DATE_TYPES, GRANULARITIES, GROUP_TYPES, MEASURE_TYPES

_logger = logging.getLogger(__name__)

ITEM_TYPES = [
    ('kpi', 'KPI card'),
    ('bar', 'Bar chart'),
    ('line', 'Line chart'),
    ('pie', 'Pie chart'),
    ('list', 'List'),
]
GRID_COLUMNS = 12
# Fields that define what an item computes: validated as the user whenever they are written.
DEFINITION_FIELDS = {'model_id', 'domain', 'date_field_id', 'measure_field_id', 'groupby_field_id', 'list_columns',
                     'aggregation', 'granularity', 'item_type', 'list_mode'}
HEX_COLOR_RE = re.compile(r'#[0-9a-fA-F]{3}([0-9a-fA-F]{3})?')
# Technical names kept next to the ir.model.fields links: when a field is removed, the link is
# set to NULL by the database, and the stored name turns the silent change into an item error.
FIELD_NAME_COLUMNS = {'date_field_id': 'date_field_name', 'measure_field_id': 'measure_field_name',
                      'groupby_field_id': 'groupby_field_name'}


class ElafDashItem(models.Model):
    _name = 'elaf.dash.item'
    _description = 'Dashboard item'
    _order = 'board_id, layout_y, layout_x, id'

    board_id = fields.Many2one('elaf.dash.board', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='board_id.company_id', store=True, index=True)
    name = fields.Char(required=True)
    description = fields.Char(help="Shown as a tooltip on the item.")
    item_type = fields.Selection(ITEM_TYPES, string='Type', required=True, default='kpi')
    model_id = fields.Many2one('ir.model', string='Model', required=True, ondelete='cascade',
                               domain=[('transient', '=', False)])
    model_name = fields.Char(related='model_id.model', store=True, string='Model name')
    domain = fields.Char(string='Filter', default='[]',
                         help="Odoo domain. Tokens: %UID (you), %MYCOMPANY (current company), %TODAY, "
                              "%PERIOD_START and %PERIOD_END (the dashboard's date filter).")
    date_field_id = fields.Many2one('ir.model.fields', string='Date field', ondelete='set null',
                                    domain="[('model_id', '=', model_id), ('ttype', 'in', ('date', 'datetime'))]",
                                    help="The dashboard's date filter applies to this field.")
    measure_field_id = fields.Many2one('ir.model.fields', string='Measure', ondelete='set null',
                                       domain="[('model_id', '=', model_id), ('ttype', 'in', ('integer', 'float', 'monetary')), ('store', '=', True)]")
    aggregation = fields.Selection([
        ('count', 'Count'), ('sum', 'Sum'), ('avg', 'Average'), ('min', 'Minimum'), ('max', 'Maximum'),
    ], default='count', required=True)
    groupby_field_id = fields.Many2one('ir.model.fields', string='Group by', ondelete='set null',
                                       domain="[('model_id', '=', model_id), ('store', '=', True)]")
    granularity = fields.Selection([
        ('day', 'Day'), ('week', 'Week'), ('month', 'Month'), ('quarter', 'Quarter'), ('year', 'Year'),
    ], default='month', string='Date grouping')
    sort = fields.Selection([
        ('value_desc', 'Largest first'), ('value_asc', 'Smallest first'),
        ('label_asc', 'Label A→Z / oldest first'), ('label_desc', 'Label Z→A / newest first'),
    ], default='value_desc', string='Sort')
    limit = fields.Integer(default=10, help="Top N groups or rows (max 200).")
    compare_previous = fields.Boolean(string='Compare with previous period')
    invert_sign = fields.Boolean(string='Show as positive (reverse sign)',
                                 help="For amounts Odoo stores as negative numbers (e.g. vendor bills in company "
                                      "currency): the figures are shown with the opposite sign.")
    target_value = fields.Float(string='Target')
    color = fields.Char(help="Accent colour (hex), empty = palette colour.")
    number_format = fields.Selection([
        ('auto', 'Automatic'), ('integer', 'Integer'), ('decimal', '2 decimals'), ('compact', 'Compact (1.2K)'),
    ], default='auto', required=True)
    prefix = fields.Char()
    suffix = fields.Char()
    bar_horizontal = fields.Boolean(string='Horizontal bars')
    line_area = fields.Boolean(string='Fill area')
    pie_doughnut = fields.Boolean(string='Doughnut')
    show_legend = fields.Boolean(default=True)
    list_mode = fields.Selection([('grouped', 'Grouped'), ('flat', 'Records')], default='grouped')
    list_columns = fields.Char(string='List columns',
                               help="Technical names of the columns of a record list, in order, separated by commas.")
    action_on_click = fields.Selection([('open', 'Open records'), ('none', 'Nothing')],
                                       default='open', required=True)
    layout_x = fields.Integer(default=0)
    layout_y = fields.Integer(default=0)
    layout_w = fields.Integer(default=4)
    layout_h = fields.Integer(default=3)
    date_field_name = fields.Char(readonly=True, copy=True)
    measure_field_name = fields.Char(readonly=True, copy=True)
    groupby_field_name = fields.Char(readonly=True, copy=True)

    _limit_range = models.Constraint('CHECK ("limit" IS NULL OR ("limit" >= 0 AND "limit" <= 200))',
                                     'The limit must be between 0 and 200.')

    # ------------------------------------------------------------------ constraints
    @api.constrains('model_id', 'measure_field_id', 'groupby_field_id', 'date_field_id', 'aggregation', 'color')
    def _check_fields_model(self):
        for item in self:
            for field in (item.measure_field_id | item.groupby_field_id | item.date_field_id):
                if field.model_id != item.model_id:
                    raise ValidationError(self.env._("The field “%s” does not belong to the item's model.",
                                                     field.field_description))
            if item.measure_field_id and item.measure_field_id.ttype not in MEASURE_TYPES:
                raise ValidationError(self.env._("The measure must be a number field."))
            if item.date_field_id and item.date_field_id.ttype not in DATE_TYPES:
                raise ValidationError(self.env._("The date field must be a date or date-time field."))
            if item.groupby_field_id and item.groupby_field_id.ttype not in GROUP_TYPES:
                raise ValidationError(self.env._("Items cannot be grouped by this field."))
            if item.aggregation != 'count' and not item.measure_field_id:
                raise ValidationError(self.env._("Choose a measure to aggregate, or use Count."))
            if item.color and not HEX_COLOR_RE.fullmatch(item.color):
                raise ValidationError(self.env._("The colour must be a hex colour such as #d6336c."))

    @api.model
    def _elaf_clean_layout(self, entry):
        def _int(key, default, low, high):
            try:
                value = int(entry.get(key, default))
            except (TypeError, ValueError):
                value = default
            return max(low, min(high, value))
        w = _int('w', 4, 2, GRID_COLUMNS)
        return {
            'layout_w': w,
            'layout_h': _int('h', 3, 2, 12),
            'layout_x': _int('x', 0, 0, GRID_COLUMNS - w),
            'layout_y': _int('y', 0, 0, 500),
        }

    # ------------------------------------------------------------------ limits
    @api.model
    def _elaf_field_names(self, vals):
        """The technical names of the field links present in ``vals``."""
        names = {}
        for link, column in self._elaf_name_columns().items():
            if link in vals:
                # sudo: translates an ir.model.fields id into its name (the link was validated).
                names[column] = self.env['ir.model.fields'].sudo().browse(vals[link]).name if vals[link] else False
        return names

    @api.model
    def _elaf_name_columns(self):
        return FIELD_NAME_COLUMNS

    @api.model_create_multi
    def create(self, vals_list):
        edition = self.env['elaf.dash.edition']
        edition._elaf_lock_limits()
        before = edition._elaf_snapshot()
        for vals in vals_list:
            edition._elaf_check_item_type(vals.get('item_type') or 'kpi')
            vals.update(self._elaf_field_names(vals))
        items = super().create(vals_list)
        items.board_id.check_access('write')
        edition._elaf_check_limits(*before)
        items._elaf_validate_definition()
        return items

    def write(self, vals):
        edition = self.env['elaf.dash.edition']
        if 'item_type' in vals:
            for item in self:
                if item.item_type != vals['item_type']:
                    edition._elaf_check_item_type(vals['item_type'])
        if 'board_id' in vals:
            edition._elaf_lock_limits()
        before = edition._elaf_snapshot()
        vals = dict(vals, **self._elaf_field_names(vals))
        res = super().write(vals)
        if 'board_id' in vals:
            self.board_id.check_access('write')
            edition._elaf_check_limits(*before)
        if self._elaf_definition_fields() & set(vals):
            self._elaf_validate_definition()
        return res

    @api.model
    def _elaf_definition_fields(self):
        return DEFINITION_FIELDS

    def _elaf_validate_definition(self):
        """Every way of storing an item (form, RPC create/write, import) gets the editor's checks, as
        the user: model allowed (deny-list, read access), fields readable, domain literal."""
        if self.env.su:
            return
        Engine = self.env['elaf.dash.engine']
        for item in self:
            spec = dict(item._elaf_spec(), period='all')
            Engine._elaf_prepare(spec, item.board_id)
            for col in spec.get('list_fields') or []:
                Engine._elaf_check_field(spec['model'], col, 'column')

    # ------------------------------------------------------------------ spec <-> record
    def _elaf_spec(self):
        """The engine spec of a saved item (field names, not ids)."""
        self.ensure_one()
        return {
            'model': self.model_name,
            'domain': self.domain or '[]',
            'date_field': self.date_field_id.name or self.date_field_name or False,
            'measure': self.measure_field_id.name or self.measure_field_name or False,
            'aggregation': self.aggregation,
            'groupby': self.groupby_field_id.name or self.groupby_field_name or False,
            'granularity': self.granularity,
            'sort': self.sort,
            'limit': self.limit,
            'compare_previous': self.compare_previous,
            'invert_sign': self.invert_sign,
            'target_value': self.target_value,
            'list_mode': self.list_mode,
            'list_fields': [c.strip() for c in (self.list_columns or '').split(',') if c.strip()],
        }

    def _elaf_config(self):
        """Display options sent to the client (no data)."""
        self.ensure_one()
        return {
            'id': self.id,
            'name': self.name,
            'description': self.description or '',
            'item_type': self.item_type,
            'model': self.model_name,
            'model_label': self.model_id.name,
            'color': self.color or '',
            'number_format': self.number_format,
            'prefix': self.prefix or '',
            'suffix': self.suffix or '',
            'bar_horizontal': self.bar_horizontal,
            'line_area': self.line_area,
            'pie_doughnut': self.pie_doughnut,
            'show_legend': self.show_legend,
            'action_on_click': self.action_on_click,
            'layout': {'x': self.layout_x, 'y': self.layout_y, 'w': self.layout_w, 'h': self.layout_h},
            'spec': self._elaf_spec(),
        }

    @api.model
    def _elaf_field_id(self, model_name, fname):
        if not fname:
            return False
        field = self.env['ir.model.fields'].sudo()._get(model_name, fname)
        if not field:
            raise UserError(self.env._("The field “%(field)s” does not exist on “%(model)s”.",
                                       field=fname, model=model_name))
        return field.id

    @api.model
    def _elaf_vals_from_spec(self, spec, board=None):
        """Create/write values from an editor or AI spec (validated by the engine as the user).

        sudo on ir.model / ir.model.fields: only to translate already validated names into
        ids (the engine checked them with the user's rights first)."""
        Engine = self.env['elaf.dash.engine']
        model_name = spec.get('model')
        Engine._elaf_check_model(model_name)
        item_type = spec.get('item_type') or 'kpi'
        self.env['elaf.dash.edition']._elaf_check_item_type(item_type)
        if spec.get('aggregation', 'count') not in AGGREGATIONS:
            raise UserError(self.env._("The aggregation “%s” is not allowed.", spec.get('aggregation')))
        if spec.get('aggregation', 'count') != 'count' and not spec.get('measure'):
            raise UserError(self.env._("Choose a measure to aggregate, or use Count."))
        if spec.get('granularity') and spec['granularity'] not in GRANULARITIES:
            raise UserError(self.env._("Unknown date grouping “%s”.", spec['granularity']))
        # Full validation (fields readable, domain literal and valid) as the user.
        Engine._elaf_prepare(dict(spec, period='all'), board)
        for col in spec.get('list_fields') or []:
            Engine._elaf_check_field(model_name, col, 'column')
        vals = {
            'name': (spec.get('name') or '').strip() or self.env._("New item"),
            'item_type': item_type,
            'model_id': self.env['ir.model'].sudo()._get_id(model_name),
            'domain': spec.get('domain') if isinstance(spec.get('domain'), str) else repr(spec.get('domain') or []),
            'date_field_id': self._elaf_field_id(model_name, spec.get('date_field')),
            'measure_field_id': self._elaf_field_id(model_name, spec.get('measure')),
            'aggregation': spec.get('aggregation') or 'count',
            'groupby_field_id': self._elaf_field_id(model_name, spec.get('groupby')),
            'list_columns': ','.join(str(c) for c in spec.get('list_fields') or []) or False,
        }
        for key in ('description', 'granularity', 'sort', 'limit', 'compare_previous', 'invert_sign', 'target_value', 'color',
                    'number_format', 'prefix', 'suffix', 'bar_horizontal', 'line_area', 'pie_doughnut',
                    'show_legend', 'list_mode', 'action_on_click'):
            if key in spec:
                vals[key] = spec[key]
        if board:
            vals['board_id'] = board.id
        if any(k in spec for k in ('layout_x', 'layout_y', 'layout_w', 'layout_h')):
            vals.update(self._elaf_clean_layout({
                'x': spec.get('layout_x', 0), 'y': spec.get('layout_y', 0),
                'w': spec.get('layout_w', 4), 'h': spec.get('layout_h', 3)}))
        return vals

    # ------------------------------------------------------------------ data
    @api.model
    def _elaf_cache_key(self, item, period, date_from, date_to, extra_domain):
        return (self.env.cr.dbname, item.id, self.env.uid, tuple(self.env.companies.ids),
                period or 'all', str(date_from or ''), str(date_to or ''), repr(extra_domain or ''),
                repr(sorted(item._elaf_spec().items())), item.item_type, item.board_id.company_id.id,
                self.env.lang or '')

    @api.model
    def _elaf_error(self, item_id, kind, message):
        return {'id': item_id, 'ok': False, 'error_kind': kind, 'message': message}

    @api.model
    def get_data(self, item_ids, date_from=None, date_to=None, extra_domain=None, period=None, force=False):
        """JSON data of items, computed with the caller's rights (spec §4).

        One failing item never breaks the others: it returns an item-level error.
        """
        if not self.env.user.has_group('elaf_dashboard_studio_lite.group_dash_user'):
            raise AccessError(self.env._("You need the Dashboards / User access right."))
        if period is None:
            period = 'custom' if (date_from or date_to) else 'all'
        self.env['elaf.dash.edition']._elaf_check_period(period)
        items = self.browse([int(i) for i in item_ids or []]).exists()
        items.check_access('read')
        # One fields_get per model for the whole board (same user, same language).
        self = self.with_context(elaf_fields_cache={})
        result = {}
        for item in items:
            result[item.id] = self._elaf_item_data(item, period, date_from, date_to, extra_domain, force)
        return result

    @api.model
    def _elaf_item_data(self, item, period, date_from, date_to, extra_domain, force=False):
        key = self._elaf_cache_key(item, period, date_from, date_to, extra_domain)
        if not force:
            hit = dash_engine.cache_get(key)
            if hit is not None:
                return hit
        spec = dict(item._elaf_spec(), period=period, date_from=date_from, date_to=date_to,
                    extra_domain=extra_domain)
        try:
            self.env['elaf.dash.edition']._elaf_check_item_type(item.item_type)
            data = self.env['elaf.dash.engine']._elaf_compute(spec, item.item_type, item.board_id)
            data.update({'id': item.id, 'ok': True})
        except AccessError:
            data = self._elaf_error(item.id, 'access', self.env._("You don't have access to this data."))
        except (UserError, ValidationError) as exc:
            data = self._elaf_error(item.id, 'invalid', exc.args[0] if exc.args else str(exc))
        except (ValueError, KeyError, TypeError) as exc:
            _logger.info("Dashboard item %s could not be computed: %s", item.id, exc)
            data = self._elaf_error(item.id, 'invalid', self.env._("This item could not be computed. Check its "
                                                                  "settings."))
        dash_engine.cache_put(key, data)
        return data

    def action_open_records(self):
        """Open the records behind this item (exact domain)."""
        self.ensure_one()
        data = self.get_data([self.id])[self.id]
        if not data.get('ok'):
            raise UserError(data.get('message'))
        return {
            'type': 'ir.actions.act_window',
            'name': self.name,
            'res_model': self.model_name,
            'views': [[False, 'list'], [False, 'form']],
            'domain': data['open_domain'],
            'target': 'current',
        }
