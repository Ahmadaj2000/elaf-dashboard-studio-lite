"""Edition hook and Lite limits of Dashboard Studio.

Dashboard Studio Lite has structural limits (number of dashboards, number of items, item
types, one company). They are checked by the ORM when boards and items are created or
changed. They are not DRM: anyone with SQL access can change local rows.
"""
from odoo import api, models
from odoo.exceptions import UserError

# Store compliance switch (docs/FREEMIUM_SPEC.md §C). When False, the two quantity caps
# (boards, items) are off; the functional limits (item types, one company) stay.
ELAF_USAGE_CAPS_ENABLED = True

# Lite edition limits (Python constants by design: not editable configuration).
LITE_MAX_BOARDS = 1
LITE_MAX_ITEMS = 6
LITE_ITEM_TYPES = ('kpi', 'bar', 'line', 'pie', 'list')
LITE_PERIODS = ('all', 'today', 'this_week', 'this_month', 'this_quarter', 'this_year', 'custom')
PRO_URL = 'https://apps.odoo.com/apps/modules/19.0/elaf_dashboard_studio'
SUPPORT_EMAIL = 'info@elaf-development.com'
FIRST_PROMPT_KEY = 'elaf_dashboard_studio_lite.first_prompt_done'
LIMIT_GUARD_KEY = 'elaf_dashboard_studio_lite.limit_guard'


class ElafDashEdition(models.AbstractModel):
    _name = 'elaf.dash.edition'
    _description = 'Dashboard Studio edition helpers'

    @api.model
    def _elaf_dash_is_pro(self):
        """Pro overrides this hook and returns True; every Lite limit checks it."""
        return False

    @api.model
    def _elaf_lite_limited(self):
        """True while the Lite limits apply (Pro not installed)."""
        return not self._elaf_dash_is_pro()

    @api.model
    def _elaf_caps_active(self):
        return ELAF_USAGE_CAPS_ENABLED and self._elaf_lite_limited()

    @api.model
    def _elaf_pro_only(self, feature):
        """Standard explanation when a Pro-only capability is attempted."""
        raise UserError(self.env._(
            "%(feature)s is available in the Pro edition of Dashboard Studio. "
            "Open Dashboards > Lite vs Pro to compare editions.", feature=feature))

    # ------------------------------------------------------------------ types and periods
    @api.model
    def _elaf_allowed_item_types(self):
        return LITE_ITEM_TYPES

    @api.model
    def _elaf_allowed_periods(self):
        return LITE_PERIODS

    @api.model
    def _elaf_check_item_type(self, item_type):
        if item_type and item_type not in self._elaf_allowed_item_types():
            self._elaf_pro_only(self.env._("The item type “%s”", item_type))

    @api.model
    def _elaf_check_period(self, period):
        if period and period not in self._elaf_allowed_periods():
            self._elaf_pro_only(self.env._("The date filter “%s”", period))

    # ------------------------------------------------------------------ company
    @api.model
    def _elaf_bound_company(self):
        """Lite works with one company: the company of the first dashboard, else the
        current company. sudo: reads which company the database's boards belong to, no
        business data."""
        board = self.env['elaf.dash.board'].sudo().with_context(active_test=False).search(
            [('company_id', '!=', False)], order='id', limit=1)
        return board.company_id or self.env.company

    @api.model
    def _elaf_check_company(self, company):
        """Refuse a second company in Lite (viewing existing data is never blocked)."""
        if not self._elaf_lite_limited() or not company:
            return
        bound = self._elaf_bound_company()
        if company != bound:
            raise UserError(self.env._(
                "The Lite edition works with one company: %(company)s. "
                "The Pro edition supports multi-company dashboards.", company=bound.name))

    @api.model
    def _elaf_data_companies(self, board=None):
        """Companies whose data an item is computed for. Lite: one company (the board's
        company when the user may access it, else the current company). Pro: every
        company selected in the company switcher."""
        if self._elaf_lite_limited():
            company = (board and board.company_id) or self._elaf_bound_company()
            if company not in self.env.user.company_ids:
                company = self.env.company
            return company
        return self.env.companies

    # ------------------------------------------------------------------ usage
    @api.model
    def _elaf_counts(self):
        """Database-wide counts (sudo: counting rows for the Lite limits, no business data).
        Archived dashboards and their items count too: an archived dashboard can still be opened
        and restored, so archiving must not free a slot."""
        Board = self.env['elaf.dash.board'].sudo().with_context(active_test=False)
        Item = self.env['elaf.dash.item'].sudo().with_context(active_test=False)
        return Board.search_count([]), Item.search_count([])

    @api.model
    def _elaf_lock_limits(self):
        """Serialise the operations that may increase Lite usage (FREEMIUM_SPEC §A.1): a real
        UPDATE of one guard row, so a concurrent transaction waits, then fails to serialise and
        is retried by Odoo with a snapshot that sees the other transaction's rows."""
        if not self._elaf_caps_active():
            return
        cr = self.env.cr
        cr.execute("UPDATE ir_config_parameter SET value = value WHERE key = %s", (LIMIT_GUARD_KEY,))
        if not cr.rowcount:
            cr.execute("INSERT INTO ir_config_parameter (key, value) VALUES (%s, '1') ON CONFLICT (key) DO NOTHING",
                       (LIMIT_GUARD_KEY,))
            cr.execute("UPDATE ir_config_parameter SET value = value WHERE key = %s", (LIMIT_GUARD_KEY,))

    @api.model
    def _elaf_usage(self):
        n_boards, n_items = self._elaf_counts()
        is_pro = self._elaf_dash_is_pro()
        caps = self._elaf_caps_active()

        def _pct(used, limit):
            return min(100, round(used * 100.0 / limit)) if limit else 0

        board_pct = _pct(n_boards, LITE_MAX_BOARDS)
        item_pct = _pct(n_items, LITE_MAX_ITEMS)
        top = item_pct   # one board is the normal Lite state: only items drive the prompts
        return {
            'is_pro': is_pro,
            'caps_enabled': caps,
            'boards_used': n_boards,
            'boards_limit': LITE_MAX_BOARDS,
            'boards_pct': board_pct,
            'items_used': n_items,
            'items_limit': LITE_MAX_ITEMS,
            'items_pct': item_pct,
            'items_left': max(0, LITE_MAX_ITEMS - n_items),
            'pct': top,
            'tone': 'bad' if top >= 100 else ('warn' if top >= 80 else ''),
            'boards_full': caps and n_boards >= LITE_MAX_BOARDS,
            'items_full': caps and n_items >= LITE_MAX_ITEMS,
            'company': self._elaf_bound_company().name if not is_pro else '',
        }

    @api.model
    def _elaf_milestone(self, usage):
        """Non-intrusive conversion prompt (FREEMIUM_SPEC §A.5); only on the dashboard."""
        if usage['is_pro'] or not usage['caps_enabled']:
            return False
        if usage['items_full']:
            return 'exhausted'
        if usage['pct'] >= 80 and usage['items_used']:
            return 'warn'
        ICP = self.env['ir.config_parameter'].sudo()
        if usage['items_used'] and not ICP.get_param(FIRST_PROMPT_KEY):
            # sudo: a one-time UI flag, not configuration.
            ICP.set_param(FIRST_PROMPT_KEY, '1')
            return 'first'
        return False

    # ------------------------------------------------------------------ limits
    @api.model
    def _elaf_check_limits(self, before_boards=None, before_items=None):
        """Raise when an operation increases usage beyond a Lite limit.

        Never hostage: a count that is already above the limit (for example after
        uninstalling Pro) may stay or go down; only increases are refused.
        """
        if not self._elaf_caps_active():
            return
        n_boards, n_items = self._elaf_counts()

        def _grew(now, before):
            return before is None or now > before

        if n_boards > LITE_MAX_BOARDS and _grew(n_boards, before_boards):
            raise UserError(self.env._(
                "The Lite edition allows %(limit)s dashboard (archived dashboards count too). Add items to the "
                "existing dashboard, or delete it first. The Pro edition has unlimited dashboards.",
                limit=LITE_MAX_BOARDS))
        if n_items > LITE_MAX_ITEMS and _grew(n_items, before_items):
            raise UserError(self.env._(
                "The Lite edition allows up to %(limit)s items in total. Remove an item first. "
                "The Pro edition has unlimited items.", limit=LITE_MAX_ITEMS))

    @api.model
    def _elaf_snapshot(self):
        if not self._elaf_caps_active():
            return None, None
        return self._elaf_counts()
