from unittest.mock import patch

from odoo import Command
from odoo.tests.common import TransactionCase, new_test_user

from odoo.addons.elaf_dashboard_studio_lite.models import dash_engine
from odoo.addons.elaf_dashboard_studio_lite.models.dash_edition import ElafDashEdition


def lift_lite_limits(case_class):
    """Engine tests use several boards and items, whatever the edition: switch the Lite
    quantity caps off for the class (the limit tests leave them on)."""
    case_class.startClassPatcher(patch.object(ElafDashEdition, '_elaf_caps_active', return_value=False))


class DashCommon(TransactionCase):
    """Users, a clean slate of boards, and partners with known numbers."""

    elaf_lite_limits = False

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not cls.elaf_lite_limits:
            lift_lite_limits(cls)
        cls.env = cls.env(context=dict(cls.env.context, lang='en_US', tz='UTC'))
        cls.company = cls.env.company
        # Clean slate: existing boards would count for the Lite limits.
        cls.env['elaf.dash.board'].with_context(active_test=False).search([]).unlink()
        cls.env['ir.config_parameter'].sudo().set_bool('elaf_dashboard_studio_lite.first_prompt_done', False)
        kw = {'company_id': cls.company.id, 'company_ids': [Command.set(cls.company.ids)], 'tz': 'UTC'}
        base = 'base.group_user,base.group_partner_manager'
        cls.user = new_test_user(cls.env, login='dash_user', groups=base + ',elaf_dashboard_studio_lite.group_dash_user', **kw)
        cls.user2 = new_test_user(cls.env, login='dash_user2', groups=base + ',elaf_dashboard_studio_lite.group_dash_user', **kw)
        cls.manager = new_test_user(cls.env, login='dash_manager', groups=base + ',elaf_dashboard_studio_lite.group_dash_manager', **kw)
        cls.outsider = new_test_user(cls.env, login='dash_outsider', groups=base, **kw)
        Partner = cls.env['res.partner']
        # Odoo 20: is_company is computed (stored) from the VAT number, so the companies carry one.
        cls.partners = Partner.create([
            {'name': 'DashT Alpha', 'color': 1, 'is_company': True, 'vat': 'DT001'},
            {'name': 'DashT Beta', 'color': 2, 'is_company': True, 'vat': 'DT002'},
            {'name': 'DashT Gamma', 'color': 3, 'is_company': False},
            {'name': 'DashT Delta', 'color': 6, 'is_company': False},
        ])
        cls.domain = "[('name', '=like', 'DashT %')]"

    def setUp(self):
        super().setUp()
        dash_engine.cache_clear()

    @classmethod
    def rule_users(cls, prefix='dasht_rule'):
        """Record rules without any business app: users ``a`` and ``b`` of a test group only see the
        "DashT Own" partners they are responsible for; ``mgr`` (dashboard manager, not in the
        group) sees all. Three such partners: user_id = a, b, b. Returns (a, b, mgr, partners)."""
        group = cls.env['res.groups'].create({'name': 'DashT own partners'})
        kw = {'company_id': cls.company.id, 'company_ids': [Command.set(cls.company.ids)], 'tz': 'UTC'}
        groups = 'base.group_user,elaf_dashboard_studio_lite.group_dash_user'
        a = new_test_user(cls.env, login=prefix + '_a', groups=groups, email=prefix + '_a@example.com', **kw)
        b = new_test_user(cls.env, login=prefix + '_b', groups=groups, email=prefix + '_b@example.com', **kw)
        mgr = new_test_user(cls.env, login=prefix + '_mgr', groups='base.group_user,elaf_dashboard_studio_lite.group_dash_manager',
                            email=prefix + '_mgr@example.com', **kw)
        (a | b).write({'group_ids': [Command.link(group.id)]})
        # Odoo 20: a restriction (no group) whose domain applies only to members of the group.
        cls.env['ir.access'].create({
            'name': 'DashT: own partners only', 'model_id': cls.env['ir.model']._get_id('res.partner'),
            'operation': 'crud',
            'domain': "['|', ('name', 'not like', 'DashT Own'), ('user_id', '=', user.id)] "
                      "if %d in user.all_group_ids.ids else []" % group.id,
        })
        partners = cls.env['res.partner'].create([
            {'name': 'DashT Own 1', 'user_id': a.id},
            {'name': 'DashT Own 2', 'user_id': b.id},
            {'name': 'DashT Own 3', 'user_id': b.id},
        ])
        return a, b, mgr, partners

    def spec(self, **kw):
        spec = {'model': 'res.partner', 'domain': self.domain, 'aggregation': 'count'}
        spec.update(kw)
        return spec

    def compute(self, item_type='kpi', user=None, **kw):
        Engine = self.env['elaf.dash.engine']
        if user:
            Engine = Engine.with_user(user)
        return Engine._elaf_compute(self.spec(**kw), item_type)

    def make_board(self, user=None, name='Board', **vals):
        Board = self.env['elaf.dash.board'].with_user(user or self.manager)
        return Board.create(dict({'name': name}, **vals))

    def make_item(self, board, user=None, **spec):
        Item = self.env['elaf.dash.item'].with_user(user or board.owner_id)
        full = self.spec(**spec)
        full.setdefault('name', 'Item')
        return Item.create(Item._elaf_vals_from_spec(full, board))
