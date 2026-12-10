from contextlib import ExitStack, contextmanager
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests.common import SavepointCase, new_test_user

from odoo.addons.elaf_dashboard_studio_lite.models import dash_engine
from odoo.addons.elaf_dashboard_studio_lite.models.dash_edition import ElafDashEdition


def lift_lite_limits(case_class):
    """Engine tests use several boards and items, whatever the edition: switch the Lite
    quantity caps off for the class (the limit tests leave them on)."""
    # Odoo 14/15 have no startClassPatcher: start the patcher and stop it with the class cleanups.
    patcher = patch.object(ElafDashEdition, '_elaf_caps_active', return_value=False)
    patcher.start()
    case_class.addClassCleanup(patcher.stop)


class SavepointAssertRaises:
    """Odoo 15's assertRaises: the block runs in a savepoint that is rolled back when the
    expected exception is raised (Odoo 14 only clears the environment), so a refused
    operation leaves nothing behind for the rest of the test (same mixin as Access Studio 14)."""

    @contextmanager
    def _assertRaises(self, exception, *, msg=None):
        with ExitStack() as init:
            if hasattr(self, 'env'):
                init.enter_context(self.env.cr.savepoint())
                if issubclass(exception, AccessError):
                    self.env['base'].invalidate_cache()
            with ExitStack() as inner:
                cm = inner.enter_context(super()._assertRaises(exception, msg=msg))
                inner.push(init.pop_all())
                yield cm


class DashCommon(SavepointAssertRaises, SavepointCase):
    """Users, a clean slate of boards, and partners with known numbers.

    Odoo 14: ``TransactionCase`` has no class-level environment (15+), ``SavepointCase`` has."""

    elaf_lite_limits = False

    def startPatcher(self, patcher):
        """Odoo 14/15 have no ``BaseCase.startPatcher`` (16+): same behaviour."""
        mock = patcher.start()
        self.addCleanup(patcher.stop)
        return mock

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if not cls.elaf_lite_limits:
            lift_lite_limits(cls)
        # Odoo 17: _() falls back to the user's language when the context language is not active,
        # and the 17 test template only has Arabic active: activate English for the assertions.
        cls.env['res.lang']._activate_lang('en_US')
        cls.env = cls.env(context=dict(cls.env.context, lang='en_US', tz='UTC'))
        cls.company = cls.env.company
        # Clean slate: existing boards would count for the Lite limits.
        cls.env['elaf.dash.board'].with_context(active_test=False).search([]).unlink()
        cls.env['ir.config_parameter'].sudo().set_param('elaf_dashboard_studio_lite.first_prompt_done', False)
        kw = {'company_id': cls.company.id, 'company_ids': [(6, 0, cls.company.ids)], 'tz': 'UTC'}
        base = 'base.group_user,base.group_partner_manager'
        cls.user = new_test_user(cls.env, login='dash_user', groups=base + ',elaf_dashboard_studio_lite.group_dash_user', **kw)
        cls.user2 = new_test_user(cls.env, login='dash_user2', groups=base + ',elaf_dashboard_studio_lite.group_dash_user', **kw)
        cls.manager = new_test_user(cls.env, login='dash_manager', groups=base + ',elaf_dashboard_studio_lite.group_dash_manager', **kw)
        cls.outsider = new_test_user(cls.env, login='dash_outsider', groups=base, **kw)
        Partner = cls.env['res.partner']
        cls.partners = Partner.create([
            {'name': 'DashT Alpha', 'color': 1, 'is_company': True},
            {'name': 'DashT Beta', 'color': 2, 'is_company': True},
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
        kw = {'company_id': cls.company.id, 'company_ids': [(6, 0, cls.company.ids)], 'tz': 'UTC'}
        groups = 'base.group_user,elaf_dashboard_studio_lite.group_dash_user'
        a = new_test_user(cls.env, login=prefix + '_a', groups=groups, email=prefix + '_a@example.com', **kw)
        b = new_test_user(cls.env, login=prefix + '_b', groups=groups, email=prefix + '_b@example.com', **kw)
        mgr = new_test_user(cls.env, login=prefix + '_mgr', groups='base.group_user,elaf_dashboard_studio_lite.group_dash_manager',
                            email=prefix + '_mgr@example.com', **kw)
        (a | b).write({'groups_id': [(4, group.id)]})
        # Odoo 16 only: internal users have a group rule on partners ("not a private address"), and
        # group rules are OR-ed, so it would grant every partner. Odoo 17 has no such rule.
        cls.env.ref('base.res_partner_rule_private_employee').active = False
        cls.env['ir.rule'].create({
            'name': 'DashT: own partners only', 'model_id': cls.env['ir.model']._get_id('res.partner'),
            'groups': [(4, group.id)],
            'domain_force': "['|', ('name', 'not like', 'DashT Own'), ('user_id', '=', user.id)]",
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
