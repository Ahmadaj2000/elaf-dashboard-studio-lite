import unittest
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from odoo.addons.elaf_dashboard_studio_lite.models.dash_edition import ElafDashEdition

from .common import DashCommon


@tagged('post_install', '-at_install')
class TestDashLiteLimits(DashCommon):
    elaf_lite_limits = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if cls.env['elaf.dash.edition']._elaf_dash_is_pro():
            raise unittest.SkipTest("Pro installed: Lite limits are off")

    def test_one_board(self):
        board = self.make_board(user=self.user)
        with self.assertRaisesRegex(UserError, "allows 1 dashboard"):
            with self.env.cr.savepoint():
                self.make_board(user=self.user2, name='Second')
        # lite-limits-01: an archived dashboard still counts (it can be opened and restored)
        board.active = False
        self.assertEqual(self.env['elaf.dash.edition']._elaf_usage()['boards_used'], 1)
        with self.assertRaisesRegex(UserError, "allows 1 dashboard"):
            with self.env.cr.savepoint():
                self.make_board(user=self.user2, name='Second')
        with self.assertRaisesRegex(UserError, "allows 1 dashboard"):
            with self.env.cr.savepoint():
                self.env['elaf.dash.board'].with_user(self.user2).create({'name': 'X', 'active': False})
        with self.assertRaisesRegex(UserError, "allows 1 dashboard"):
            with self.env.cr.savepoint():
                board.with_user(self.user).copy()
        self.assertEqual(self.env['elaf.dash.board'].with_context(active_test=False).search_count([]), 1)
        board.active = True

    def test_archived_board_items_count(self):
        """lite-limits-01: items of an archived dashboard count; deleting the board frees everything."""
        board = self.make_board(user=self.user)
        for index in range(6):
            self.make_item(board, name='Item %s' % index)
        board.active = False
        Edition = self.env['elaf.dash.edition']
        self.assertEqual(Edition._elaf_usage()['items_used'], 6)
        with self.assertRaisesRegex(UserError, "up to 6 items"):
            with self.env.cr.savepoint():
                self.make_item(board, name='Seventh')
        with self.assertRaisesRegex(UserError, "up to 6 items"):
            with self.env.cr.savepoint():
                self.env['elaf.dash.item'].with_user(self.user).editor_save(
                    board.id, False, dict(self.spec(), name='Seventh'))
        board.unlink()
        new = self.make_board(user=self.user)
        for index in range(6):
            self.make_item(new, name='New %s' % index)

    def test_move_item_between_boards(self):
        """lite-limits-03: moving items cannot pass the item cap."""
        with patch.object(ElafDashEdition, '_elaf_caps_active', return_value=False):
            a = self.make_board(user=self.user, name='A')
            b = self.make_board(user=self.user, name='B')
            for index in range(6):
                self.make_item(a, name='A %s' % index)
                self.make_item(b, name='B %s' % index)
        a.item_ids[:1].with_user(self.user).write({'board_id': b.id})   # 12 items, count unchanged: allowed
        self.assertEqual(len(b.item_ids), 7)
        b.item_ids[:2].with_user(self.user).unlink()
        a.item_ids[:2].with_user(self.user).unlink()
        self.assertEqual(self.env['elaf.dash.edition']._elaf_counts()[1], 8)
        with self.assertRaisesRegex(UserError, "up to 6 items"):
            with self.env.cr.savepoint():
                self.make_item(b, name='Over')

    def test_caps_switch_off_keeps_functional_limits(self):
        """lite-limits-03: ELAF_USAGE_CAPS_ENABLED = False lifts only the two quantity caps."""
        from odoo.addons.elaf_dashboard_studio_lite.models import dash_edition
        Edition = self.env['elaf.dash.edition']
        with patch.object(dash_edition, 'ELAF_USAGE_CAPS_ENABLED', False):
            self.assertFalse(Edition._elaf_caps_active())
            self.assertTrue(Edition._elaf_lite_limited())
            board = self.make_board(user=self.user)
            self.make_board(user=self.user2, name='Second')
            for index in range(7):
                self.make_item(board, name='Item %s' % index)
            usage = Edition._elaf_usage()
            self.assertFalse(usage['caps_enabled'] or usage['items_full'])
            self.assertFalse(Edition._elaf_milestone(usage))
            with self.assertRaisesRegex(UserError, "Pro edition"):
                self.env['elaf.dash.item'].with_user(self.user).create({
                    'board_id': board.id, 'name': 'G', 'item_type': 'gauge',
                    'model_id': self.env['ir.model']._get_id('res.partner')})
            with self.assertRaisesRegex(UserError, "Pro edition"):
                self.env['elaf.dash.item'].with_user(self.user).get_data(board.item_ids[:1].ids, period='last_30')

    def test_limit_lock(self):
        """lite-limits-02: operations that may increase usage take the guard row lock."""
        import psycopg2
        from odoo.tools import mute_logger
        from odoo.addons.elaf_dashboard_studio_lite.models.dash_edition import LIMIT_GUARD_KEY
        Edition = self.env['elaf.dash.edition']
        Edition._elaf_lock_limits()
        with self.env.registry.cursor() as cr2, mute_logger('odoo.sql_db'):
            # psycopg2 2.7 (Odoo 14 image) has no psycopg2.errors: check the SQLSTATE (lock_not_available)
            with self.assertRaises(psycopg2.OperationalError) as cm:
                cr2.execute("SELECT 1 FROM ir_config_parameter WHERE key = %s FOR UPDATE NOWAIT", (LIMIT_GUARD_KEY,))
            self.assertEqual(cm.exception.pgcode, '55P03')
            cr2.rollback()
        calls = []
        with patch.object(ElafDashEdition, '_elaf_lock_limits', lambda rec: calls.append(1)):
            board = self.make_board(user=self.user)
            self.assertEqual(len(calls), 1)
            item = self.make_item(board)
            self.assertEqual(len(calls), 2)
            board.with_user(self.user).save_layout([{'id': item.id, 'x': 0, 'y': 0, 'w': 4, 'h': 2}])
            item.with_user(self.user).name = 'Renamed'
            self.assertEqual(len(calls), 2)
            item.with_user(self.user).write({'board_id': board.id})
            self.assertEqual(len(calls), 3)
        # the guard row is recreated if someone deleted it
        self.env.cr.execute("DELETE FROM ir_config_parameter WHERE key = %s", (LIMIT_GUARD_KEY,))
        Edition._elaf_lock_limits()
        self.env.cr.execute("SELECT 1 FROM ir_config_parameter WHERE key = %s", (LIMIT_GUARD_KEY,))
        self.assertTrue(self.env.cr.fetchone())

    def test_six_items(self):
        board = self.make_board(user=self.user)
        for index in range(6):
            self.make_item(board, name='Item %s' % index)
        with self.assertRaisesRegex(UserError, "up to 6 items"):
            with self.env.cr.savepoint():
                self.make_item(board, name='Seventh')
        self.assertEqual(len(board.item_ids), 6)
        usage = self.env['elaf.dash.edition']._elaf_usage()
        self.assertEqual((usage['items_used'], usage['items_limit'], usage['items_full']), (6, 6, True))
        self.assertEqual(self.env['elaf.dash.edition']._elaf_milestone(usage), 'exhausted')
        # existing items keep working, can be edited and removed
        data = self.env['elaf.dash.item'].with_user(self.user).get_data(board.item_ids.ids)
        self.assertTrue(all(d['ok'] for d in data.values()))
        board.item_ids[0].with_user(self.user).write({'name': 'Renamed', 'aggregation': 'sum',
                                                      'measure_field_id': self.env['ir.model.fields']._get('res.partner', 'color').id})
        board.item_ids[0].with_user(self.user).unlink()
        self.make_item(board, name='Replacement')

    def test_pro_item_type_refused(self):
        board = self.make_board(user=self.user)
        Item = self.env['elaf.dash.item'].with_user(self.user)
        with self.assertRaisesRegex(UserError, "Pro edition"):
            Item._elaf_vals_from_spec(dict(self.spec(), item_type='gauge', name='G'), board)
        with self.assertRaisesRegex(UserError, "Pro edition"):
            Item.create({'board_id': board.id, 'name': 'G', 'item_type': 'gauge',
                         'model_id': self.env['ir.model']._get_id('res.partner')})
        item = self.make_item(board)
        with self.assertRaisesRegex(UserError, "Pro edition"):
            item.with_user(self.user).item_type = 'heatmap'

    def test_pro_period_refused(self):
        board = self.make_board(user=self.user)
        item = self.make_item(board)
        with self.assertRaisesRegex(UserError, "Pro edition"):
            self.env['elaf.dash.item'].with_user(self.user).get_data(item.ids, period='last_30')
        with self.assertRaisesRegex(UserError, "Pro edition"):
            board.with_user(self.user).default_period = 'last_month'

    def test_over_limit_only_goes_down(self):
        """Never hostage: above the limits (e.g. after uninstalling Pro) only increases are refused."""
        with patch.object(ElafDashEdition, '_elaf_caps_active', return_value=False):
            board = self.make_board(user=self.user)
            second = self.make_board(user=self.user, name='Second')
            for index in range(8):
                self.make_item(board, name='Item %s' % index)
        usage = self.env['elaf.dash.edition']._elaf_usage()
        self.assertEqual((usage['boards_used'], usage['items_used']), (2, 8))
        # everything keeps rendering and can be edited
        data = self.env['elaf.dash.item'].with_user(self.user).get_data(board.item_ids.ids)
        self.assertEqual(len(data), 8)
        board.item_ids[0].with_user(self.user).name = 'Still editable'
        second.with_user(self.user).name = 'Still editable'
        with self.assertRaisesRegex(UserError, "up to 6 items"):
            with self.env.cr.savepoint():
                self.make_item(board, name='Ninth')
        board.item_ids[:1].with_user(self.user).unlink()    # 7 left: still over the limit
        with self.assertRaisesRegex(UserError, "up to 6 items"):
            with self.env.cr.savepoint():
                self.make_item(second, name='Still over')
        board.item_ids[:2].with_user(self.user).unlink()    # 5 left
        self.make_item(second, name='Back under')    # 5 + 1 = 6
        second.with_user(self.user).unlink()   # going down is fine

    def test_one_company(self):
        company2 = self.env['res.company'].create({'name': 'DashT Second Company'})
        self.manager.write({'company_ids': [(4, company2.id)]})
        self.make_board(user=self.manager)
        with patch.object(ElafDashEdition, '_elaf_caps_active', return_value=False):
            with self.assertRaisesRegex(UserError, "one company"):
                self.env['elaf.dash.board'].with_user(self.manager).create({'name': 'Other', 'company_id': company2.id})
        board = self.env['elaf.dash.board'].search([], limit=1)
        with self.assertRaisesRegex(UserError, "one company"):
            board.with_user(self.manager).company_id = company2
        with self.assertRaisesRegex(UserError, "Pro edition"):
            board.with_user(self.manager).company_id = False

    def test_usage_rows_cannot_be_forged(self):
        """Limits count real records: a user cannot see or count other users' boards."""
        board = self.make_board(user=self.user)
        Board = self.env['elaf.dash.board']
        self.assertFalse(Board.with_user(self.user2).search([('id', '=', board.id)]))
        with self.assertRaises(AccessError):
            board.with_user(self.user2).read(['name'])
        with self.assertRaises(AccessError):
            board.with_user(self.user2).write({'name': 'Hijack'})
        self.assertTrue(Board.with_user(self.manager).search([('id', '=', board.id)]))
        usage = self.env['elaf.dash.edition'].with_user(self.user2)._elaf_usage()
        self.assertEqual(usage['boards_used'], 1)

    def test_first_milestone_once(self):
        board = self.make_board(user=self.user)
        self.make_item(board)
        Board = self.env['elaf.dash.board'].with_user(self.user)
        self.assertEqual(Board.load_board(board.id)['milestone'], 'first')
        self.assertFalse(Board.load_board(board.id)['milestone'])
        for index in range(4):
            self.make_item(board, name='More %s' % index)
        self.assertEqual(Board.load_board(board.id)['milestone'], 'warn')   # 5 of 6
