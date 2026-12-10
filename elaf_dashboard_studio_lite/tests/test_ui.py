from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .common import DashCommon


@tagged('post_install', '-at_install')
class TestDashUi(DashCommon):

    def test_load_board_and_access(self):
        Board = self.env['elaf.dash.board'].with_user(self.user)
        empty = Board.load_board()
        self.assertFalse(empty['board'])
        self.assertTrue(any(t['locked'] for t in empty['item_types']) or empty['usage']['is_pro'])
        board = self.make_board(user=self.user)
        self.make_item(board, name='Count')
        data = Board.load_board(board.id)
        self.assertEqual(data['board']['id'], board.id)
        self.assertTrue(data['board']['can_edit'])
        self.assertEqual(len(data['items']), 1)
        item_id = data['items'][0]['id']
        self.assertEqual(data['data'][item_id]['value'], 4)
        # outsiders (no dashboard group) are refused
        with self.assertRaises(AccessError):
            self.env['elaf.dash.board'].with_user(self.outsider).load_board()
        with self.assertRaises(AccessError):
            self.env['elaf.dash.item'].with_user(self.outsider).get_data([item_id])
        # another user cannot load or compute someone else's board
        with self.assertRaises(AccessError):
            self.env['elaf.dash.board'].with_user(self.user2).load_board(board.id)
        with self.assertRaises(AccessError):
            self.env['elaf.dash.item'].with_user(self.user2).get_data([item_id])

    def test_editor_catalogue(self):
        Item = self.env['elaf.dash.item'].with_user(self.user)
        models_ = {m['model'] for m in Item.editor_models('')}
        self.assertNotIn('ir.config_parameter', models_)
        self.assertFalse([m for m in models_ if m.startswith('ir.') or m.startswith('elaf.dash')])
        self.assertIn('res.partner', {m['model'] for m in Item.editor_models('partner')})
        fields_ = Item.editor_fields('res.partner')
        self.assertIn('color', [f['name'] for f in fields_['measures']])
        self.assertIn('country_id', [f['name'] for f in fields_['groups']])
        self.assertIn('create_date', [f['name'] for f in fields_['dates']])
        every = [f['name'] for group in fields_.values() for f in group]
        self.assertFalse([f for f in every if 'signup' in f or 'password' in f])
        with self.assertRaises(AccessError):
            Item.editor_fields('ir.config_parameter')

    def test_editor_describe_preview_save(self):
        board = self.make_board(user=self.user)
        Item = self.env['elaf.dash.item'].with_user(self.user)
        words = Item.editor_describe('res.partner', "[('is_company', '=', True), ('country_id', '=', False)]")
        self.assertTrue(words['ok'])
        self.assertEqual(words['words'], ['Is a Company is yes', 'Country is empty'])
        refused = Item.editor_describe('res.partner', "__import__('os')")
        self.assertFalse(refused['ok'])
        spec = dict(self.spec(), item_type='bar', groupby='is_company', name='By kind')
        preview = Item.editor_preview(spec, board.id)
        self.assertTrue(preview['ok'])
        self.assertEqual(sum(preview['values']), 4)
        bad = Item.editor_preview(dict(spec, measure='signup_type', aggregation='sum'), board.id)
        self.assertFalse(bad['ok'])
        config = Item.editor_save(board.id, False, spec)
        self.assertEqual(config['name'], 'By kind')
        self.assertEqual(config['spec']['groupby'], 'is_company')
        config = Item.editor_save(board.id, config['id'], dict(spec, name='Renamed'))
        self.assertEqual(config['name'], 'Renamed')
        # another user cannot write into this board
        with self.assertRaises(AccessError):
            self.env['elaf.dash.item'].with_user(self.user2).editor_save(board.id, False, spec)
        Item.browse(config['id']).editor_delete()
        self.assertFalse(board.item_ids)

    def test_save_layout(self):
        board = self.make_board(user=self.user)
        item = self.make_item(board)
        board.with_user(self.user).save_layout([{'id': item.id, 'x': 11, 'y': 2, 'w': 6, 'h': 99}])
        self.assertEqual((item.layout_x, item.layout_y, item.layout_w, item.layout_h), (6, 2, 6, 12))
        with self.assertRaises(AccessError):
            board.with_user(self.user2).save_layout([{'id': item.id, 'x': 0, 'y': 0, 'w': 4, 'h': 3}])

    def test_starter_board(self):
        action = self.env['elaf.dash.board'].with_user(self.user).action_create_starter()
        board = self.env['elaf.dash.board'].browse(action['params']['board_id'])
        self.assertEqual(board.owner_id, self.user)
        self.assertLessEqual(len(board.item_ids), 6)
        data = self.env['elaf.dash.item'].with_user(self.user).get_data(board.item_ids.ids, period='this_year')
        self.assertTrue(all(d['ok'] for d in data.values()), data)
        # data-correctness-03: the line is stored and shown chronologically
        line = board.item_ids.filtered(lambda i: i.item_type == 'line')
        self.assertEqual(line.sort, 'label_asc')
        self.assertEqual(data[line.id]['keys'], sorted(data[line.id]['keys']))

    def test_comparison(self):
        board = self.make_board(user=self.user)
        self.make_item(board)
        comp = self.env['elaf.dash.board'].with_user(self.user).get_edition_comparison()
        self.assertEqual(comp['value']['items'], 1)
        self.assertTrue(comp['features'])
        self.assertIn('elaf_dashboard_studio', comp['pro_url'])
        # lite-limits-03: the disclosed limits are the enforced constants
        from odoo.addons.elaf_dashboard_studio_lite.models.dash_edition import LITE_MAX_BOARDS, LITE_MAX_ITEMS
        self.assertEqual((comp['usage']['boards_limit'], comp['usage']['items_limit']), (LITE_MAX_BOARDS, LITE_MAX_ITEMS))
        rows = {f['label']: f for f in comp['features']}
        self.assertEqual((rows['Dashboards']['lite'], rows['Items']['lite']), (str(LITE_MAX_BOARDS), str(LITE_MAX_ITEMS)))
        self.assertTrue(any(str(LITE_MAX_ITEMS) in line for line in comp['limits']))

    def test_open_records(self):
        board = self.make_board(user=self.user)
        item = self.make_item(board)
        action = item.with_user(self.user).action_open_records()
        self.assertEqual(self.env['res.partner'].search_count(action['domain']), 4)
        item.sudo().domain = "[('bad_field', '=', 1)]"
        with self.assertRaises(UserError):
            item.with_user(self.user).action_open_records()

    def test_uninstall_hook_removes_parameters(self):
        """Part 2c: no system parameter of the module is left after uninstalling."""
        ICP = self.env['ir.config_parameter'].sudo()
        ICP.set_param('elaf_dashboard_studio_lite.extra_deny', 'hr.payslip*')
        from odoo.addons.elaf_dashboard_studio_lite import uninstall_hook
        uninstall_hook(self.env.cr, self.env.registry)
        self.assertFalse(ICP.search_count([('key', '=like', 'elaf_dashboard_studio_lite.%')]))

    def test_sensitive_fields_never_offered(self):
        fields_ = self.env['elaf.dash.item'].with_user(self.manager).editor_fields('res.users')
        names = {f['name'] for group in fields_.values() for f in group}
        self.assertFalse({n for n in names if 'password' in n or 'token' in n or 'api_key' in n})
