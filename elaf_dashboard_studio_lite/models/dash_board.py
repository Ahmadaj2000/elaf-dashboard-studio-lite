from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from .compat import read_group_rows
from .dash_engine import check_access, has_access

PALETTES = [
    ('elaf', 'ELAF'),
    ('ocean', 'Ocean'),
    ('sunset', 'Sunset'),
    ('forest', 'Forest'),
    ('mono', 'Monochrome'),
]

PERIODS = [
    ('all', 'All time'),
    ('today', 'Today'),
    ('this_week', 'This week'),
    ('this_month', 'This month'),
    ('this_quarter', 'This quarter'),
    ('this_year', 'This year'),
    ('custom', 'Custom range'),
]


class ElafDashBoard(models.Model):
    _name = 'elaf.dash.board'
    _description = 'Dashboard'
    _inherit = ['mail.thread']
    _order = 'sequence, id'

    name = fields.Char(required=True, translate=True, tracking=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True, tracking=True)
    company_id = fields.Many2one('res.company', string='Company', default=lambda self: self.env.company,
                                 index=True, tracking=True,
                                 help="Empty = every company the viewer has selected (Pro).")
    owner_id = fields.Many2one('res.users', string='Owner', required=True, index=True,
                               default=lambda self: self.env.user, tracking=True, ondelete='restrict')
    description = fields.Text()
    palette = fields.Selection(PALETTES, default='elaf', required=True)
    default_period = fields.Selection(PERIODS, string='Default date filter', default='this_year', required=True)
    default_date_from = fields.Date()
    default_date_to = fields.Date()
    item_ids = fields.One2many('elaf.dash.item', 'board_id', string='Items')
    item_count = fields.Integer(compute='_compute_item_count')

    def _compute_item_count(self):
        counts = dict(read_group_rows(self.env['elaf.dash.item'],
                                      [('board_id', 'in', self.ids)], ['board_id'], ['__count']))
        for board in self:
            board.item_count = counts.get(board, 0)

    # ------------------------------------------------------------------ limits
    @api.model_create_multi
    def create(self, vals_list):
        edition = self.env['elaf.dash.edition']
        edition._elaf_lock_limits()
        before = edition._elaf_snapshot()
        for vals in vals_list:
            vals.setdefault('company_id', self.env.company.id)
            company = self.env['res.company'].browse(vals['company_id']) if vals.get('company_id') else False
            edition._elaf_check_company(company)
            if edition._elaf_lite_limited() and not vals.get('company_id'):
                vals['company_id'] = edition._elaf_bound_company().id
            if vals.get('default_period'):
                edition._elaf_check_period(vals['default_period'])
        boards = super().create(vals_list)
        edition._elaf_check_limits(*before)
        return boards

    def write(self, vals):
        edition = self.env['elaf.dash.edition']
        before = edition._elaf_snapshot()
        if 'company_id' in vals and edition._elaf_lite_limited():
            if not vals['company_id']:
                edition._elaf_pro_only(_("A dashboard for every company"))
            edition._elaf_check_company(self.env['res.company'].browse(vals['company_id']))
        if vals.get('default_period'):
            edition._elaf_check_period(vals['default_period'])
        if 'owner_id' in vals and not self.env.user.has_group('elaf_dashboard_studio_lite.group_dash_manager'):
            raise AccessError(_("Only a dashboard manager can change the owner of a dashboard."))
        res = super().write(vals)
        if 'active' in vals:
            edition._elaf_check_limits(*before)
        return res

    def copy_data(self, default=None):
        vals_list = super().copy_data(default)
        for board, vals in zip(self, vals_list):
            vals['name'] = _("%s (copy)", board.name)
            vals['owner_id'] = self.env.uid
        return vals_list

    def copy(self, default=None):
        new = super().copy(default)
        for board, copy in zip(self, new):
            for item in board.item_ids:
                item.copy({'board_id': copy.id})
        return new

    # ------------------------------------------------------------------ actions
    def action_open(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.client',
            'tag': 'elaf_dashboard_studio_lite.board',
            'name': self.name,
            'params': {'board_id': self.id},
        }

    def _elaf_dash_check_edit(self):
        """Only the owner or a dashboard manager edits a board (also enforced by rules)."""
        for board in self:
            if board.owner_id != self.env.user and not self.env.user.has_group(
                    'elaf_dashboard_studio_lite.group_dash_manager'):
                raise AccessError(_("Only the owner of “%s” or a dashboard manager can change it.",
                                             board.name))
        check_access(self, 'write')

    def _elaf_dash_can_edit(self):
        self.ensure_one()
        if self.owner_id != self.env.user and not self.env.user.has_group(
                'elaf_dashboard_studio_lite.group_dash_manager'):
            return False
        return has_access(self, 'write')

    def save_layout(self, layout):
        """Save item positions: [{id, x, y, w, h}] (12-column grid)."""
        self.ensure_one()
        self._elaf_dash_check_edit()
        items = self.item_ids
        by_id = {item.id: item for item in items}
        for entry in layout or []:
            item = by_id.get(int(entry.get('id') or 0))
            if not item:
                continue
            item.write(item._elaf_clean_layout(entry))
        return True

    @api.model
    def action_create_starter(self):
        """Create the Starter board (base models only, plus apps that are installed)."""
        if not self.env.user.has_group('elaf_dashboard_studio_lite.group_dash_user'):
            raise AccessError(_("You need the Dashboards / User access right."))
        board = self.create({'name': _("Starter"), 'default_period': 'this_year'})
        Engine = self.env['elaf.dash.engine']
        specs = [
            {'name': _("Contacts"), 'item_type': 'kpi', 'model': 'res.partner', 'aggregation': 'count',
             'domain': "[('active', '=', True)]", 'date_field': 'create_date', 'compare_previous': True,
             'layout_x': 0, 'layout_y': 0, 'layout_w': 3, 'layout_h': 2},
            {'name': _("Companies"), 'item_type': 'kpi', 'model': 'res.partner', 'aggregation': 'count',
             'domain': "[('is_company', '=', True)]", 'layout_x': 3, 'layout_y': 0, 'layout_w': 3, 'layout_h': 2},
            {'name': _("New contacts per month"), 'item_type': 'line', 'model': 'res.partner',
             'aggregation': 'count', 'groupby': 'create_date', 'granularity': 'month', 'sort': 'label_asc',
             'date_field': 'create_date', 'layout_x': 6, 'layout_y': 0, 'layout_w': 6, 'layout_h': 4},
            {'name': _("Contacts by country"), 'item_type': 'bar', 'model': 'res.partner',
             'aggregation': 'count', 'groupby': 'country_id', 'limit': 8, 'bar_horizontal': True,
             'layout_x': 0, 'layout_y': 2, 'layout_w': 6, 'layout_h': 4},
            {'name': _("Companies and individuals"), 'item_type': 'pie', 'model': 'res.partner',
             'aggregation': 'count', 'groupby': 'is_company', 'pie_doughnut': True,
             'layout_x': 0, 'layout_y': 6, 'layout_w': 4, 'layout_h': 4},
            {'name': _("Latest contacts"), 'item_type': 'list', 'model': 'res.partner', 'list_mode': 'flat',
             'aggregation': 'count', 'date_field': 'create_date', 'limit': 8, 'sort': 'value_desc',
             'list_fields': ['name', 'email', 'country_id', 'create_date'],
             'layout_x': 4, 'layout_y': 6, 'layout_w': 8, 'layout_h': 4},
        ]
        if Engine._elaf_model_allowed('sale.order'):
            specs[1].update({'name': _("Confirmed sales"), 'model': 'sale.order', 'aggregation': 'sum',
                             'measure': 'amount_untaxed', 'domain': "[('state', '=', 'sale')]",
                             'date_field': 'date_order', 'compare_previous': True})
        Item = self.env['elaf.dash.item']
        for spec in specs:
            Item.create(Item._elaf_vals_from_spec(spec, board))
        return board.action_open()
