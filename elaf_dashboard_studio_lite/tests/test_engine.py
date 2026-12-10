import json
import re
import time
from datetime import date
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import new_test_user

from .common import DashCommon


@tagged('post_install', '-at_install')
class TestDashEngine(DashCommon):

    # ------------------------------------------------------------------ aggregations
    def test_aggregations(self):
        self.assertEqual(self.compute(aggregation='count')['value'], 4)
        self.assertEqual(self.compute(aggregation='sum', measure='color')['value'], 12)
        self.assertEqual(self.compute(aggregation='avg', measure='color')['value'], 3)
        self.assertEqual(self.compute(aggregation='min', measure='color')['value'], 1)
        self.assertEqual(self.compute(aggregation='max', measure='color')['value'], 6)

    def test_grouped_and_sorted(self):
        data = self.compute('bar', aggregation='sum', measure='color', groupby='is_company')
        self.assertEqual(data['labels'], ['No', 'Yes'])   # 9 (individuals) before 3 (companies)
        self.assertEqual(data['values'], [9, 3])
        data = self.compute('bar', aggregation='sum', measure='color', groupby='is_company', sort='value_asc')
        self.assertEqual(data['values'], [3, 9])
        data = self.compute('bar', aggregation='count', groupby='name', limit=2, sort='label_asc')
        self.assertEqual(data['labels'], ['DashT Alpha', 'DashT Beta'])
        # each group carries the exact domain of its records
        Partner = self.env['res.partner']
        self.assertEqual(Partner.search_count(data['domains'][0]), 1)

    def test_kpi_target_and_open_domain(self):
        data = self.compute(aggregation='sum', measure='color', target_value=24)
        self.assertEqual(data['target_pct'], 50.0)
        self.assertEqual(self.env['res.partner'].search_count(data['open_domain']), 4)
        self.assertTrue(data['domain_words'])

    def test_flat_list(self):
        data = self.compute('list', list_mode='flat', aggregation='sum', measure='color', limit=2,
                            list_fields=['name', 'color'])
        self.assertEqual(data['mode'], 'flat')
        self.assertEqual([r['cells'] for r in data['rows']], [['DashT Delta', 6], ['DashT Gamma', 3]])
        self.assertEqual(data['total'], 4)

    # ------------------------------------------------------------------ dates and time zone
    def _set_create_dates(self, values):
        for partner, stamp in zip(self.partners, values):
            self.env.cr.execute("UPDATE res_partner SET create_date = %s WHERE id = %s", (stamp, partner.id))
        self.partners.flush(['create_date'])
        self.partners.invalidate_cache(['create_date'], self.partners.ids)

    def test_date_buckets_company_timezone(self):
        self.company.partner_id.tz = 'Asia/Amman'   # UTC+3
        # 22:30 UTC on 31 January is already 1 February in Amman.
        self._set_create_dates(['2026-01-15 10:00:00', '2026-01-31 22:30:00',
                                '2026-02-10 10:00:00', '2026-03-01 08:00:00'])
        data = self.compute('line', groupby='create_date', granularity='month')
        self.assertEqual(data['labels'], ['2026-01', '2026-02', '2026-03'])
        self.assertEqual(data['values'], [1, 2, 1])
        # the drill domain of February selects the same two records
        self.assertEqual(self.env['res.partner'].search_count(data['domains'][1]), 2)
        # in UTC the same record falls in January
        self.company.partner_id.tz = 'UTC'
        data = self.compute('line', groupby='create_date', granularity='month')
        self.assertEqual(data['values'], [2, 1, 1])

    def test_period_filter_and_previous(self):
        self.company.partner_id.tz = 'UTC'
        Engine = self.env['elaf.dash.engine']
        with patch.object(type(Engine), '_elaf_today', return_value=date(2026, 3, 15)):
            self._set_create_dates(['2026-02-03 10:00:00', '2026-03-02 10:00:00',
                                    '2026-03-10 10:00:00', '2025-12-31 10:00:00'])
            data = self.compute(date_field='create_date', period='this_month', compare_previous=True)
            self.assertEqual(data['value'], 2)
            self.assertEqual(data['previous'], 1)
            self.assertEqual(data['delta_pct'], 100.0)
            # data-correctness-13: a running month compares with the same elapsed part of the last one
            self.assertEqual(data['previous_range'], ['2026-02-01', '2026-02-15'])
            data = self.compute(date_field='create_date', period='this_year')
            self.assertEqual(data['value'], 3)
            data = self.compute(date_field='create_date', period='custom', date_from='2025-12-01', date_to='2026-02-05')
            self.assertEqual(data['value'], 2)

    def test_period_ranges(self):
        Engine = self.env['elaf.dash.engine'].with_context(lang='en_US')
        self.startPatcher(patch.object(type(Engine), '_elaf_week_start', return_value=1))
        today = date(2026, 5, 20)   # a Wednesday
        rng = Engine._elaf_period_range
        self.assertEqual(rng('today', today=today), (today, today))
        self.assertEqual(rng('this_week', today=today), (date(2026, 5, 18), date(2026, 5, 24)))
        self.assertEqual(rng('this_month', today=today), (date(2026, 5, 1), date(2026, 5, 31)))
        self.assertEqual(rng('this_quarter', today=today), (date(2026, 4, 1), date(2026, 6, 30)))
        self.assertEqual(rng('this_year', today=today), (date(2026, 1, 1), date(2026, 12, 31)))
        self.assertEqual(rng('last_30', today=today), (date(2026, 4, 21), today))
        self.assertEqual(rng('all', today=today), (None, None))
        prev = Engine._elaf_previous_range
        self.assertEqual(prev('this_quarter', date(2026, 4, 1), date(2026, 6, 30)), (date(2026, 1, 1), date(2026, 3, 31)))
        self.assertEqual(prev('this_month', date(2026, 3, 1), date(2026, 3, 31)), (date(2026, 2, 1), date(2026, 2, 28)))
        self.assertEqual(prev('custom', date(2026, 3, 10), date(2026, 3, 19)), (date(2026, 2, 28), date(2026, 3, 9)))

    # ------------------------------------------------------------------ tokens
    def test_tokens(self):
        self.partners[:2].write({'user_id': self.user.id})
        data = self.compute(user=self.user, domain="[('name', '=like', 'DashT %'), ('user_id', '=', %UID)]")
        self.assertEqual(data['value'], 2)
        self.partners[0].company_id = self.company
        data = self.compute(domain="[('name', '=like', 'DashT %'), ('company_id', '=', %MYCOMPANY)]")
        self.assertEqual(data['value'], 1)
        self._set_create_dates(['2999-01-01 10:00:00', '2020-01-01 10:00:00', '2020-01-01 10:00:00',
                                '2021-06-01 10:00:00'])
        data = self.compute(domain="[('name', '=like', 'DashT %'), ('create_date', '<=', %TODAY)]")
        self.assertEqual(data['value'], 3)
        data = self.compute(domain="[('name', '=like', 'DashT %'), ('create_date', '>=', %PERIOD_START), "
                                   "('create_date', '<=', %PERIOD_END)]",
                            period='custom', date_from='2021-01-01', date_to='2021-12-31')
        self.assertEqual(data['value'], 1)

    # ------------------------------------------------------------------ security
    def test_record_rules_apply_base(self):
        """spec-coverage-07: record rules apply without any business app (res.partner rule)."""
        a, b, mgr, own = self.rule_users()
        spec = {'model': 'res.partner', 'domain': repr([('id', 'in', own.ids)])}
        Engine = self.env['elaf.dash.engine']
        for user, expected in ((a, 1), (b, 2), (mgr, 3)):
            self.assertEqual(Engine.with_user(user)._elaf_compute(dict(spec), 'kpi')['value'], expected)
        board = self.make_board(user=mgr)
        item = self.make_item(board, user=mgr, domain=spec['domain'])
        self.assertEqual(self.env['elaf.dash.item'].with_user(mgr).get_data(item.ids)[item.id]['value'], 3)
        board_a = self.make_board(user=a, name='A')
        item_a = self.make_item(board_a, user=a, domain=spec['domain'])
        self.assertEqual(self.env['elaf.dash.item'].with_user(a).get_data(item_a.ids)[item_a.id]['value'], 1)

    def test_record_rules_apply(self):
        """A salesperson sees only own orders in the same item where the manager sees all."""
        if 'sale.order' not in self.env:
            self.skipTest("sale not installed")
        kw = {'company_id': self.company.id, 'company_ids': [Command.set(self.company.ids)]}
        groups = 'base.group_user,elaf_dashboard_studio_lite.group_dash_user'
        sales_a = new_test_user(self.env, login='dash_sales_a', groups=groups + ',sales_team.group_sale_salesman', **kw)
        sales_b = new_test_user(self.env, login='dash_sales_b', groups=groups + ',sales_team.group_sale_salesman', **kw)
        sales_mgr = new_test_user(self.env, login='dash_sales_mgr', groups=groups.replace('group_dash_user', 'group_dash_manager') + ',sales_team.group_sale_manager', **kw)
        customer = self.env['res.partner'].create({'name': 'DashT Customer'})
        orders = self.env['sale.order'].create([
            {'partner_id': customer.id, 'user_id': sales_a.id},
            {'partner_id': customer.id, 'user_id': sales_b.id},
            {'partner_id': customer.id, 'user_id': sales_b.id},
        ])
        spec = {'model': 'sale.order', 'domain': repr([('id', 'in', orders.ids)])}
        Engine = self.env['elaf.dash.engine']
        self.assertEqual(Engine.with_user(sales_a)._elaf_compute(dict(spec), 'kpi')['value'], 1)
        self.assertEqual(Engine.with_user(sales_b)._elaf_compute(dict(spec), 'kpi')['value'], 2)
        self.assertEqual(Engine.with_user(sales_mgr)._elaf_compute(dict(spec), 'kpi')['value'], 3)
        # same through saved items and get_data (each user's own item)
        board = self.make_board(user=sales_a)
        item = self.make_item(board, user=sales_a, model='sale.order', domain=spec['domain'])
        self.assertEqual(self.env['elaf.dash.item'].with_user(sales_a).get_data(item.ids)[item.id]['value'], 1)
        self.assertEqual(self.env['elaf.dash.item'].with_user(sales_mgr).get_data(item.ids)[item.id]['value'], 3)

    def test_unreadable_field_is_item_error(self):
        board = self.make_board(user=self.user)
        good = self.make_item(board, name='Good')
        bad = self.make_item(board, name='Bad')
        # signup_type is restricted to Access Rights administrators.
        bad.sudo().domain = "[('signup_type', '=', 'reset')]"
        data = self.env['elaf.dash.item'].with_user(self.user).get_data([good.id, bad.id])
        self.assertTrue(data[good.id]['ok'])
        self.assertEqual(data[good.id]['value'], 4)
        self.assertFalse(data[bad.id]['ok'])
        self.assertEqual(data[bad.id]['error_kind'], 'access')
        with self.assertRaises(AccessError):
            self.compute(user=self.user, aggregation='count', groupby='signup_type', item_type='bar')

    def test_denied_models(self):
        Engine = self.env['elaf.dash.engine']
        for model in ('ir.config_parameter', 'res.users.apikeys', 'mail.message', 'ir.attachment',
                      'res.config.settings', 'bus.bus', 'elaf.dash.item', 'base.language.install'):
            self.assertFalse(Engine._elaf_model_allowed(model), model)
            with self.assertRaises(AccessError):
                Engine._elaf_compute({'model': model}, 'kpi')
        self.assertTrue(Engine._elaf_model_allowed('res.partner'))
        self.assertTrue(Engine._elaf_model_allowed('mail.activity'))
        # the manager's extra deny-list
        self.env['ir.config_parameter'].sudo().set_param('elaf_dashboard_studio_lite.extra_deny', 'res.part*')
        self.assertFalse(Engine._elaf_model_allowed('res.partner'))
        # a user without read access on the model
        self.assertFalse(Engine.with_user(self.outsider)._elaf_model_allowed('res.users.log'))

    def test_injected_domains_refused(self):
        for bad in ("__import__('os').system('id')", "eval('1')", "[('name', '=', open('/etc/passwd').read())]",
                    "{'a': 1}", "[('name', '=', x)]", "[('name', 'exec', 1)]", "[('__class__', '=', 1)]",
                    "[('name.__class__', '=', 1)]", "[(1, '=', 1)]", "lambda: 1", "[('name', '=', 'a')] + []",
                    "['&&', ('name', '=', 'a')]", "[('name', '=', 'a', 'b')]", "1"):
            with self.assertRaises(UserError, msg=bad):
                self.compute(domain=bad)
        # nothing was executed: the partner count is intact
        self.assertEqual(self.compute()['value'], 4)

    def test_traversal_checked(self):
        # a path through a readable relation works
        self.assertEqual(self.compute(domain="[('name', '=like', 'DashT %'), ('company_id.name', '!=', False)]")['value'], 0)
        # a path through a denied model is refused
        with self.assertRaises(AccessError):
            self.compute(domain="[('message_ids.body', 'ilike', 'secret')]")

    def test_currency_mixed_warning(self):
        if 'sale.order' not in self.env:
            self.skipTest("sale not installed")
        eur = self.env.ref('base.EUR')
        usd = self.env.ref('base.USD')
        (eur | usd).active = True
        customer = self.env['res.partner'].create({'name': 'DashT Customer'})
        pl_eur = self.env['product.pricelist'].create({'name': 'DashT EUR', 'currency_id': eur.id})
        pl_usd = self.env['product.pricelist'].create({'name': 'DashT USD', 'currency_id': usd.id})
        orders = self.env['sale.order'].create([
            {'partner_id': customer.id, 'pricelist_id': pl_eur.id},
            {'partner_id': customer.id, 'pricelist_id': pl_usd.id},
        ])
        spec = {'model': 'sale.order', 'domain': repr([('id', 'in', orders.ids)]), 'aggregation': 'sum',
                'measure': 'amount_total'}
        data = self.env['elaf.dash.engine']._elaf_compute(spec, 'kpi')
        self.assertIsNone(data['value'])
        self.assertTrue(data['warning'])
        spec['domain'] = repr([('id', '=', orders[0].id)])
        data = self.env['elaf.dash.engine']._elaf_compute(spec, 'kpi')
        self.assertFalse(data['warning'])
        self.assertEqual(data['currency']['name'], 'EUR')

    # ------------------------------------------------------------------ performance
    def test_board_query_count(self):
        """A board of 12 items: at most 3 queries per item, under 1 s."""
        board = self.make_board(user=self.manager)
        specs = [dict(aggregation='count'), dict(aggregation='sum', measure='color'),
                 dict(item_type='bar', groupby='is_company'), dict(item_type='pie', groupby='is_company'),
                 dict(item_type='line', groupby='create_date', granularity='month'),
                 dict(item_type='list', groupby='name')] * 2
        items = self.env['elaf.dash.item']
        for spec in specs:
            items |= self.make_item(board, **spec)
        Item = self.env['elaf.dash.item'].with_user(self.manager)
        Item.get_data(items.ids, force=True)   # warm the ORM caches (rules, fields)
        self.env['base'].flush()
        self.env['base'].invalidate_cache()
        with self.assertQueryCount(3 * 12):
            data = Item.get_data(items.ids, force=True)
        # Wall-clock time: best of 3 runs (the test host may be shared with other workloads).
        timings = []
        for _run in range(3):
            self.env['base'].flush()
            self.env['base'].invalidate_cache()
            start = time.monotonic()
            Item.get_data(items.ids, force=True)
            timings.append(time.monotonic() - start)
        self.assertLess(min(timings), 1.0, timings)
        self.assertTrue(all(d['ok'] for d in data.values()))
        # the cache answers without any per-item query (only the access check of the items)
        with self.assertQueryCount(4):
            Item.get_data(items.ids)


@tagged('post_install', '-at_install')
class TestDashEngineReview(DashCommon):
    """Regression tests of the review findings (C:/Claude/dash_review, qa/dash/REVIEW_FIXES.md)."""

    def _set_create_dates(self, values, partners=None):
        partners = partners or self.partners
        for partner, stamp in zip(partners, values):
            self.env.cr.execute("UPDATE res_partner SET create_date = %s WHERE id = %s", (stamp, partner.id))
        partners.flush(['create_date'])
        partners.invalidate_cache(['create_date'], partners.ids)

    def _null_colors(self, partners):
        self.env.cr.execute("UPDATE res_partner SET color = NULL WHERE id IN %s", (tuple(partners.ids),))
        partners.flush(['color'])
        partners.invalidate_cache(['color'], partners.ids)

    # data-correctness-01
    def test_missing_measure_is_an_error(self):
        board = self.make_board(user=self.user)
        kpi = self.make_item(board, aggregation='sum', measure='color', name='Sum')
        bar = self.make_item(board, item_type='bar', groupby='is_company', aggregation='sum', measure='color')
        self.env.cr.execute("UPDATE elaf_dash_item SET measure_field_id = NULL, measure_field_name = NULL "
                            "WHERE id IN %s", (tuple((kpi | bar).ids),))
        (kpi | bar).flush()
        (kpi | bar).invalidate_cache(ids=(kpi | bar).ids)
        data = self.env['elaf.dash.item'].with_user(self.user).get_data((kpi | bar).ids)
        for item in (kpi, bar):
            self.assertFalse(data[item.id]['ok'])
            self.assertEqual(data[item.id]['error_kind'], 'invalid')
            self.assertNotIn('value', data[item.id])
        from odoo.exceptions import ValidationError
        with self.assertRaises(ValidationError):
            kpi.write({'aggregation': 'avg'})

    def test_removed_date_field_is_an_error(self):
        """A removed field leaves its technical name: the item reports an error instead of
        silently ignoring the period."""
        board = self.make_board(user=self.user)
        item = self.make_item(board, date_field='create_date')
        self.assertEqual(item.date_field_name, 'create_date')
        self.env.cr.execute("UPDATE elaf_dash_item SET date_field_id = NULL, date_field_name = 'x_elaf_gone' "
                            "WHERE id = %s", (item.id,))
        item.flush()
        item.invalidate_cache(ids=item.ids)
        data = self.env['elaf.dash.item'].with_user(self.user).get_data(item.ids, period='this_month')[item.id]
        self.assertFalse(data['ok'])

    # data-correctness-02
    def test_null_measures_ranked_last(self):
        extra = self.env['res.partner'].create([{'name': 'DashN %s' % n, 'color': c}
                                                for n, c in (('A', 30), ('B', 20), ('C', 10), ('D', 0), ('E', 0))])
        self._null_colors(extra[3:])
        domain = "[('name', '=like', 'DashN %')]"
        for agg in ('sum', 'avg'):
            data = self.compute('bar', domain=domain, aggregation=agg, measure='color', groupby='name', limit=3)
            self.assertEqual(data['values'], [30, 20, 10], agg)
            self.assertEqual(data['labels'], ['DashN A', 'DashN B', 'DashN C'])
        data = self.compute('bar', domain=domain, aggregation='sum', measure='color', groupby='name', limit=5)
        self.assertEqual(data['values'][:3], [30, 20, 10])
        self.assertEqual(data['values'][3:], [0, 0])
        data = self.compute('list', domain=domain, list_mode='flat', aggregation='sum', measure='color', limit=3,
                            list_fields=['name', 'color'])
        self.assertEqual([r['cells'][0] for r in data['rows']], ['DashN A', 'DashN B', 'DashN C'])

    # data-correctness-03
    def test_saved_line_is_chronological(self):
        self._set_create_dates(['2026-01-15 10:00:00', '2026-02-10 10:00:00', '2026-02-11 10:00:00',
                                '2026-03-01 10:00:00'])
        board = self.make_board(user=self.user)
        line = self.make_item(board, item_type='line', groupby='create_date', granularity='month')
        self.assertEqual(line.sort, 'value_desc')    # the stored default
        Item = self.env['elaf.dash.item'].with_user(self.user)
        data = Item.get_data(line.ids, period='all')[line.id]
        self.assertEqual(data['labels'], ['2026-01', '2026-02', '2026-03'])
        self.assertEqual(data['values'], [1, 2, 1])
        line.sort = 'label_desc'
        self.assertEqual(Item.get_data(line.ids, period='all', force=True)[line.id]['labels'],
                         ['2026-03', '2026-02', '2026-01'])
        bar = self.make_item(board, item_type='bar', groupby='create_date', granularity='month', sort='value_desc',
                             limit=2)
        data = Item.get_data(bar.ids, period='all')[bar.id]
        self.assertEqual(data['values'], [2, 1])
        self.assertTrue(data['truncated'])

    # data-correctness-04
    def test_mixed_currencies_never_swap_the_measure(self):
        if 'sale.order' not in self.env:
            self.skipTest("sale not installed")
        eur, usd = self.env.ref('base.EUR'), self.env.ref('base.USD')
        (eur | usd).active = True
        customer = self.env['res.partner'].create({'name': 'DashT Customer'})
        pls = self.env['product.pricelist'].create([{'name': 'DashT %s' % c.name, 'currency_id': c.id} for c in (eur, usd)])
        orders = self.env['sale.order'].create([{'partner_id': customer.id, 'pricelist_id': pl.id} for pl in pls])
        Engine = type(self.env['elaf.dash.engine'])
        # Even when the model offers a company-currency twin, the item warns and names it.
        with patch.object(Engine, '_elaf_company_currency_alternative', return_value='amount_untaxed'):
            spec = {'model': 'sale.order', 'domain': repr([('id', 'in', orders.ids)]), 'aggregation': 'sum',
                    'measure': 'amount_total'}
            data = self.env['elaf.dash.engine']._elaf_compute(dict(spec), 'kpi')
            self.assertIsNone(data['value'])
            self.assertIn('Untaxed Amount', data['warning'])
            data = self.env['elaf.dash.engine']._elaf_compute(dict(spec, groupby='pricelist_id'), 'bar')
            self.assertTrue(data['warning'])
            self.assertEqual(data['values'], [None, None])

    def test_previous_window_in_another_currency_gives_no_delta(self):
        Engine = type(self.env['elaf.dash.engine'])
        eur, usd = self.env.ref('base.EUR'), self.env.ref('base.USD')
        calls = []
        original = Engine._elaf_measure

        def fake(engine, prep, spec, domain, groupby=()):
            rows, _cur, warning = original(engine, prep, spec, domain, groupby)
            cur = eur if not calls else usd
            calls.append(cur)
            return rows, {'symbol': cur.symbol, 'position': 'after', 'name': cur.name, 'digits': 2}, warning
        self.company.partner_id.tz = 'UTC'
        self._set_create_dates(['2026-02-03 10:00:00', '2026-03-02 10:00:00'])
        with patch.object(Engine, '_elaf_measure', fake), \
                patch.object(Engine, '_elaf_today', return_value=date(2026, 3, 31)):
            data = self.compute(date_field='create_date', period='this_month', compare_previous=True)
        self.assertIsNone(data['previous'])
        self.assertIsNone(data['delta_pct'])

    # data-correctness-07
    def test_period_tokens_with_open_bounds(self):
        self._set_create_dates(['2999-01-01 10:00:00', '2020-01-01 10:00:00', '2020-01-01 10:00:00',
                                '2021-06-01 10:00:00'])
        domain = ("[('name', '=like', 'DashT %'), ('create_date', '>=', %PERIOD_START), "
                  "('create_date', '<=', %PERIOD_END)]")
        data = self.compute(domain=domain, period='all')
        self.assertEqual(data['value'], 4)
        self.assertEqual(self.env['res.partner'].search_count(data['open_domain']), 4)
        self.assertFalse([leaf for leaf in data['open_domain']
                          if isinstance(leaf, tuple) and leaf[0] == 'create_date' and leaf[2] is False])
        self.assertEqual(self.compute(domain=domain, period='custom', date_from='2021-01-01')['value'], 2)
        self.assertEqual(self.compute(domain=domain, period='custom', date_to='2020-12-31')['value'], 2)
        self.assertTrue(any('any date' in w for w in data['domain_words']))

    def test_period_tokens_follow_the_previous_window(self):
        self.company.partner_id.tz = 'UTC'
        self._set_create_dates(['2026-02-03 10:00:00', '2026-03-02 10:00:00', '2026-03-10 10:00:00',
                                '2025-12-31 10:00:00'])
        domain = "[('name', '=like', 'DashT %'), ('create_date', '>=', %PERIOD_START)]"
        with patch.object(type(self.env['elaf.dash.engine']), '_elaf_today', return_value=date(2026, 3, 31)):
            data = self.compute(domain=domain, date_field='create_date', period='this_month', compare_previous=True)
        self.assertEqual((data['value'], data['previous']), (2, 1))

    # data-correctness-08
    def test_week_label_matches_odoo(self):
        """Odoo 16 buckets weeks from Monday (date_trunc 'week', as its own read_group): the bucket of
        Wed 2026-05-20 starts Mon 2026-05-18, and Odoo 16 labels it with the week number of the
        user's language, W21 2026 in en_US (Sunday-based weeks); around new year the label names
        the right year. (Odoo 17+ starts the en_US bucket on Sunday 2026-05-17, same label.)"""
        self._set_create_dates(['2026-05-20 10:00:00', '2027-01-05 10:00:00'])
        Engine = self.env['elaf.dash.engine'].with_context(lang='en_US')
        data = Engine._elaf_compute(self.spec(groupby='create_date', granularity='week', sort='label_asc',
                                              domain=repr([('id', 'in', self.partners[:2].ids)])), 'bar')
        self.assertEqual(data['keys'][0], '2026-05-18')
        self.assertEqual(data['labels'][0], 'W21 2026')
        self.assertEqual(data['labels'][-1], 'W02 2027')
        self.assertNotIn('W53 2026', data['labels'])

    # data-correctness-10
    def test_flat_list_datetimes_in_company_time_zone(self):
        self.company.partner_id.tz = 'Asia/Amman'
        self._set_create_dates(['2026-03-10 22:30:00'], self.partners[:1])
        domain = repr([('id', '=', self.partners[0].id)])
        data = self.compute('list', domain=domain, list_mode='flat', list_fields=['name', 'create_date'])
        self.assertEqual(data['rows'][0]['cells'][1], '2026-03-11 01:30:00')
        self.company.partner_id.tz = 'UTC'
        data = self.compute('list', domain=domain, list_mode='flat', list_fields=['name', 'create_date'])
        self.assertEqual(data['rows'][0]['cells'][1], '2026-03-10 22:30:00')

    # data-correctness-11
    def test_non_stored_currency_field_is_checked(self):
        # Odoo 17 cannot aggregate a non-stored (related) currency field in SQL: such amounts are
        # recognised as company-currency amounts instead, and the selected companies' currencies
        # are compared (a warning when they differ), which is the same check for these fields.
        Engine = self.env['elaf.dash.engine']
        if 'account.move' in self.env:
            Move = self.env['account.move']
            self.assertIsNone(Engine._elaf_currency_field(Move, 'amount_total_signed'))
            self.assertTrue(Engine._elaf_is_company_currency_amount(Move, 'amount_total_signed'))
            self.assertEqual(Engine._elaf_currency_field(Move, 'amount_total'), 'currency_id')
        if 'crm.lead' in self.env:
            self.assertTrue(Engine._elaf_is_company_currency_amount(self.env['crm.lead'], 'expected_revenue'))

    # data-correctness-12
    def test_invert_sign(self):
        self.assertEqual(self.compute(aggregation='sum', measure='color', invert_sign=True)['value'], -12)
        self.assertEqual(self.compute(aggregation='min', measure='color', invert_sign=True)['value'], -6)
        self.assertEqual(self.compute(aggregation='max', measure='color', invert_sign=True)['value'], -1)
        data = self.compute('bar', aggregation='sum', measure='color', groupby='name', invert_sign=True, limit=2)
        self.assertEqual(data['values'], [-1, -2])      # largest shown value first
        self.assertEqual(self.compute(aggregation='count', invert_sign=True)['value'], 4)

    # data-correctness-13
    def test_previous_range_of_a_running_period(self):
        prev = self.env['elaf.dash.engine']._elaf_previous_range
        self.assertEqual(prev('this_year', date(2027, 1, 1), date(2027, 12, 31), today=date(2027, 1, 3)),
                         (date(2026, 1, 1), date(2026, 1, 3)))
        self.assertEqual(prev('this_month', date(2026, 3, 1), date(2026, 3, 31), today=date(2026, 3, 30)),
                         (date(2026, 2, 1), date(2026, 2, 28)))
        self.assertEqual(prev('this_quarter', date(2026, 4, 1), date(2026, 6, 30), today=date(2026, 4, 10)),
                         (date(2026, 1, 1), date(2026, 1, 10)))
        self.assertEqual(prev('last_month', date(2026, 2, 1), date(2026, 2, 28), today=date(2026, 3, 15)),
                         (date(2026, 1, 1), date(2026, 1, 31)))
        self.assertEqual(prev('this_month', date(2026, 3, 1), date(2026, 3, 31), today=date(2026, 3, 31)),
                         (date(2026, 2, 1), date(2026, 2, 28)))

    # data-correctness-14
    def test_time_axis_shows_empty_periods(self):
        self._set_create_dates(['2026-01-15 10:00:00', '2026-02-10 10:00:00', '2026-05-11 10:00:00',
                                '2026-05-12 10:00:00'])
        data = self.compute('line', groupby='create_date', granularity='month')
        self.assertEqual(data['labels'], ['2026-01', '2026-02', '2026-03', '2026-04', '2026-05'])
        self.assertEqual(data['values'], [1, 1, 0, 0, 2])
        self.assertEqual(self.env['res.partner'].search_count(data['domains'][2]), 0)
        data = self.compute('line', groupby='create_date', granularity='month', aggregation='avg', measure='color')
        self.assertEqual((data['values'][2], data['values'][3]), (None, None))
        data = self.compute('bar', groupby='create_date', granularity='month', sort='label_desc')
        self.assertEqual(data['labels'][0], '2026-05')
        self.assertEqual(len(data['labels']), 5)
        data = self.compute('pie', groupby='create_date', granularity='month', sort='label_asc')
        self.assertEqual(len(data['labels']), 3)    # a pie is not filled
        data = self.compute('line', groupby='create_date', granularity='week')
        keys = [date.fromisoformat(k) for k in data['keys']]
        self.assertTrue(all((b - a).days == 7 for a, b in zip(keys, keys[1:])))

    # data-correctness-15
    def test_truncated_and_additive_flags(self):
        data = self.compute('pie', groupby='name', limit=2)
        self.assertEqual(len(data['labels']), 2)
        self.assertTrue(data['truncated'])
        self.assertTrue(data['additive'])
        self.assertFalse(self.compute('pie', groupby='name', limit=4)['truncated'])
        self.assertFalse(self.compute('pie', groupby='name', aggregation='avg', measure='color')['additive'])

    # data-correctness-16
    def test_query_count_per_item(self):
        """Spec §8: at most 3 queries per item (flat list with a many2one column included)."""
        self.partners[0].country_id = self.env.ref('base.us')
        self._set_create_dates(['2026-02-03 10:00:00', '2026-03-02 10:00:00', '2026-03-10 10:00:00',
                                '2025-12-31 10:00:00'])
        board = self.make_board(user=self.manager)
        Engine = self.env['elaf.dash.engine'].with_user(self.manager)
        specs = [
            ('list', self.spec(list_mode='flat', list_fields=['name', 'email', 'country_id', 'create_date'], limit=2,
                               date_field='create_date')),
            ('bar', self.spec(groupby='country_id')),
            ('kpi', self.spec(date_field='create_date', period='custom', date_from='2026-03-01',
                              date_to='2026-03-31', compare_previous=True)),
        ]
        for item_type, spec in specs:
            Engine._elaf_compute(dict(spec), item_type, board)
            self.env['base'].flush()
            self.env['base'].invalidate_cache()
            # what a board load reads once for all its items
            Engine._elaf_tz_name()
            board.with_user(self.manager).company_id.currency_id.name
            Engine.env.user.company_ids.ids
            with self.assertQueryCount(3):
                Engine._elaf_compute(dict(spec), item_type, board)

    # spec-coverage-11
    def test_western_digits_under_arabic(self):
        self.env['res.lang']._activate_lang('ar_001')
        self._set_create_dates(['2026-01-15 10:00:00', '2026-01-31 10:00:00', '2026-02-10 10:00:00',
                                '2026-03-01 08:00:00'])
        Engine = self.env['elaf.dash.engine'].with_context(lang='ar_001')
        arabic = re.compile('[\u0660-\u0669\u06f0-\u06f9]')
        for gran, expected in (('month', ['2026-01', '2026-02', '2026-03']), ('day', None), ('week', None),
                               ('quarter', ['Q1 2026']), ('year', ['2026'])):
            data = Engine._elaf_compute(self.spec(groupby='create_date', granularity=gran, date_field='create_date',
                                                  period='custom', date_from='2026-01-01', date_to='2026-03-31',
                                                  compare_previous=True), 'line')
            if expected:
                self.assertEqual(data['labels'], expected)
            self.assertNotRegex(json.dumps(data, ensure_ascii=False, default=str), arabic)
        data = Engine._elaf_compute(self.spec(date_field='create_date', period='custom', date_from='2026-02-01',
                                              date_to='2026-03-31', compare_previous=True), 'kpi')
        self.assertNotRegex(json.dumps(data, ensure_ascii=False, default=str), arabic)
