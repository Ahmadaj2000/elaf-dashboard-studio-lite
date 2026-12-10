"""Data engine of Dashboard Studio (security-critical).

Rules (docs/DASHBOARD_STUDIO_SPEC.md §4):
* every figure is computed in the caller's environment (``env.user``), never with
  ``sudo()``: access rights and record rules apply;
* a domain is a *literal*: tokens are substituted, then ``ast.literal_eval`` parses it
  (no Python evaluation), and every leaf's field path is checked with ``fields_get`` of
  the model as the user;
* technical models are refused by a deny-list (extendable by the manager);
* dates are bucketed in the company time zone.
"""
import ast
import calendar
import fnmatch
import logging
import re
import threading
import time
from collections import OrderedDict
from datetime import date, datetime, time as dtime, timedelta

import babel
import pytz

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools import date_utils
from odoo.tools.misc import get_lang

_logger = logging.getLogger(__name__)

# Models that can never feed a dashboard (technical, security or messaging internals).
DENY_PATTERNS = (
    'ir.*', 'base', 'base.*', 'base_import.*', 'bus.*', 'auth_*', 'auth.*', 'iap.*',
    'res.users.apikeys*', 'res.users.log', 'res.users.settings*', 'res.users.deletion',
    'res.users.identitycheck', 'res.device*', 'res.config*', 'change.password.*',
    'mail.*', 'discuss.*', 'sms.*', 'fetchmail.*', 'web_editor.*', 'web_tour.*',
    'html_editor.*', 'digest.*', 'portal.*', 'privacy.*', 'onboarding.*', 'report.*',
    'payment.provider', 'payment.token', 'account.online.*', 'certificate.*',
    'google.*', 'microsoft.*', 'spreadsheet.*', 'publisher_warranty.*', 'elaf.dash.*',
    'res.groups*', 'rule.*', 'decimal.precision', 'avatar.*', 'format.address.mixin',
    'account_edi_proxy_client.*', 'res.users.apikeys*',
)
# Explicit exceptions to the deny-list (useful business data).
ALLOW_EXCEPTIONS = ('mail.activity',)
EXTRA_DENY_PARAM = 'elaf_dashboard_studio_lite.extra_deny'
# Field names never offered nor accepted, whatever the field groups say.
SENSITIVE_FIELD_RE = re.compile(
    r'(password|passwd|secret|token|api_key|apikey|signup|totp|oauth|private_key|credential)', re.I)

MEASURE_TYPES = ('integer', 'float', 'monetary')
GROUP_TYPES = ('many2one', 'many2many', 'selection', 'char', 'boolean', 'date', 'datetime', 'integer')
DATE_TYPES = ('date', 'datetime')
AGGREGATIONS = ('count', 'sum', 'avg', 'min', 'max')
GRANULARITIES = ('day', 'week', 'month', 'quarter', 'year')
LOGIC_OPERATORS = ('&', '|', '!')
LEAF_OPERATORS = (
    '=', '!=', '<>', '>', '>=', '<', '<=', 'in', 'not in', 'like', 'not like', 'ilike',
    'not ilike', '=like', '=ilike', 'child_of', 'parent_of', 'any', 'not any',
)
TOKEN_RE = re.compile(r'%(UID|MYCOMPANY|TODAY|PERIOD_START|PERIOD_END)\b')
OPEN_START = '0001-01-01'
OPEN_END = '9999-12-31'
MAX_DOMAIN_LENGTH = 4000
MAX_POINTS = 200
LIST_LIMIT_MAX = 200

# Per-process result cache: (db, item, user, companies, range, item write date, ...) -> data.
# Never shared between users (the user id is part of the key). 60 s time to live.
CACHE_TTL = 60
CACHE_SIZE = 512
_CACHE = OrderedDict()
_CACHE_LOCK = threading.Lock()


def cache_clear():
    with _CACHE_LOCK:
        _CACHE.clear()


def cache_get(key):
    with _CACHE_LOCK:
        hit = _CACHE.get(key)
        if not hit:
            return None
        stamp, value = hit
        if time.monotonic() - stamp > CACHE_TTL:
            _CACHE.pop(key, None)
            return None
        _CACHE.move_to_end(key)
        return value


def cache_put(key, value):
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic(), value)
        _CACHE.move_to_end(key)
        while len(_CACHE) > CACHE_SIZE:
            _CACHE.popitem(last=False)


def check_access(records, operation):
    """Odoo 17 has no ``check_access``: access rights, then record rules (raises AccessError)."""
    records.check_access_rights(operation)
    records.check_access_rule(operation)


def has_access(records, operation):
    """Odoo 17 has no ``has_access``: True when ``check_access`` would not raise."""
    if not records.check_access_rights(operation, raise_exception=False):
        return False
    try:
        records.check_access_rule(operation)
    except AccessError:
        return False
    return True


def _shift_months(day, months):
    month = day.month - 1 + months
    year = day.year + month // 12
    month = month % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


class ElafDashEngine(models.AbstractModel):
    _name = 'elaf.dash.engine'
    _description = 'Dashboard Studio data engine'

    # ================================================================== time
    @api.model
    def _elaf_tz_name(self):
        """Company time zone (the company's partner), then the user's, then UTC."""
        tz = self.env.company.partner_id.tz or self.env.user.tz or 'UTC'
        return tz if tz in pytz.all_timezones_set else 'UTC'

    @api.model
    def _elaf_today(self):
        return datetime.now(pytz.timezone(self._elaf_tz_name())).date()

    @api.model
    def _elaf_week_start(self):
        try:
            lang = self.env['res.lang']._lang_get(self.env.lang or 'en_US')
            return int(lang.week_start or 1)  # 1 = Monday ... 7 = Sunday
        except (TypeError, ValueError, AttributeError):
            return 1

    @api.model
    def _elaf_period_range(self, period, date_from=None, date_to=None, today=None):
        """(start, end) inclusive dates for a period key, or (None, None) for all time."""
        today = today or self._elaf_today()
        period = period or 'all'
        if period == 'all':
            return None, None
        if period == 'custom':
            start = fields.Date.to_date(date_from) if date_from else None
            end = fields.Date.to_date(date_to) if date_to else None
            if start and end and start > end:
                start, end = end, start
            return start, end
        if period == 'today':
            return today, today
        if period == 'yesterday':
            day = today - timedelta(days=1)
            return day, day
        if period in ('this_week', 'last_week'):
            offset = (today.isoweekday() - self._elaf_week_start()) % 7
            start = today - timedelta(days=offset)
            if period == 'last_week':
                start -= timedelta(days=7)
            return start, start + timedelta(days=6)
        if period in ('this_month', 'last_month'):
            start = today.replace(day=1)
            if period == 'last_month':
                start = _shift_months(start, -1)
            return start, _shift_months(start, 1) - timedelta(days=1)
        if period in ('this_quarter', 'last_quarter'):
            start = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
            if period == 'last_quarter':
                start = _shift_months(start, -3)
            return start, _shift_months(start, 3) - timedelta(days=1)
        if period in ('this_year', 'last_year'):
            year = today.year - (1 if period == 'last_year' else 0)
            return date(year, 1, 1), date(year, 12, 31)
        match = re.fullmatch(r'last_(\d+)', period)
        if match:
            days = int(match.group(1))
            return today - timedelta(days=days - 1), today
        raise UserError(_("Unknown date filter: %s", period))

    @api.model
    def _elaf_previous_range(self, period, start, end, today=None):
        """The comparable previous period (calendar periods shift by their own unit).

        While the current period is still running (today inside it), the previous period is
        cut to the same elapsed length: 3 days of this year compare with the first 3 days of
        last year, not with the whole of last year."""
        if not start or not end:
            return None, None
        if period in ('this_month', 'last_month') and start.day == 1:
            p_start, p_end = _shift_months(start, -1), start - timedelta(days=1)
        elif period in ('this_quarter', 'last_quarter') and start.day == 1:
            p_start, p_end = _shift_months(start, -3), start - timedelta(days=1)
        elif period in ('this_year', 'last_year') and start.day == 1 and start.month == 1:
            p_start, p_end = date(start.year - 1, 1, 1), date(start.year - 1, 12, 31)
        else:
            length = (end - start).days + 1
            p_start, p_end = start - timedelta(days=length), start - timedelta(days=1)
        today = today or self._elaf_today()
        if start <= today < end:
            p_end = min(p_end, p_start + (today - start))
        return p_start, p_end

    @api.model
    def _elaf_utc_bound(self, day):
        """Naive UTC datetime of 00:00 of ``day`` in the company time zone."""
        tz = pytz.timezone(self._elaf_tz_name())
        local = tz.localize(datetime.combine(day, dtime.min))
        return local.astimezone(pytz.utc).replace(tzinfo=None)

    @api.model
    def _elaf_date_domain(self, fname, ftype, start, end):
        domain = []
        if ftype == 'datetime':
            if start:
                domain.append((fname, '>=', fields.Datetime.to_string(self._elaf_utc_bound(start))))
            if end:
                domain.append((fname, '<', fields.Datetime.to_string(self._elaf_utc_bound(end + timedelta(days=1)))))
        else:
            if start:
                domain.append((fname, '>=', fields.Date.to_string(start)))
            if end:
                domain.append((fname, '<=', fields.Date.to_string(end)))
        return domain

    # ================================================================== models and fields
    @api.model
    def _elaf_deny_patterns(self):
        # sudo: reads a configuration parameter (no business data).
        extra = self.env['ir.config_parameter'].sudo().get_param(EXTRA_DENY_PARAM) or ''
        extra = tuple(p.strip() for p in re.split(r'[,\s]+', extra) if p.strip())
        return DENY_PATTERNS + extra

    @api.model
    def _elaf_is_denied(self, model_name):
        if model_name in ALLOW_EXCEPTIONS:
            return False
        return any(fnmatch.fnmatchcase(model_name, pat) for pat in self._elaf_deny_patterns())

    @api.model
    def _elaf_model_allowed(self, model_name):
        """True when the current user may build items on ``model_name``."""
        if not model_name or model_name not in self.env:
            return False
        Model = self.env[model_name]
        if Model._transient or Model._abstract or not Model._auto:
            return False
        if self._elaf_is_denied(model_name):
            return False
        return has_access(Model, 'read')

    @api.model
    def _elaf_check_model(self, model_name):
        if not self._elaf_model_allowed(model_name):
            raise AccessError(_(
                "The model “%s” is not available for dashboards (unknown, technical or not readable "
                "by you).", model_name or ''))
        return self.env[model_name]

    @api.model
    def _elaf_readable_fields(self, model_name):
        """{name: description} of the fields the current user may read on a model."""
        Model = self.env[model_name]
        cache = self.env.context.get('elaf_fields_cache')
        if cache is not None and model_name in cache:
            return cache[model_name]
        # No 'groupable': nothing reads it, and on Odoo 17/18 it probes a GROUP BY (with the record
        # rules of the comodel) for every non-stored field of the model.
        desc = Model.fields_get(attributes=['type', 'string', 'relation', 'store', 'searchable',
                                            'selection'])
        result = {name: d for name, d in desc.items() if not SENSITIVE_FIELD_RE.search(name)}
        if cache is not None:
            cache[model_name] = result
        return result

    @api.model
    def _elaf_check_field(self, model_name, fname, role):
        """Validate a field for a role: 'measure', 'group', 'date' or 'column'."""
        readable = self._elaf_readable_fields(model_name)
        if fname not in readable:
            raise AccessError(_(
                "The field “%(field)s” does not exist on “%(model)s” or you may not read it.",
                field=fname, model=model_name))
        field = self.env[model_name]._fields[fname]
        if role == 'measure':
            if field.type not in MEASURE_TYPES or not field.store or not field.column_type:
                raise UserError(_("“%s” cannot be summed: choose a stored number field.", field.string))
        elif role == 'group':
            if field.type not in GROUP_TYPES or not field.store or (field.type != 'many2many' and not field.column_type):
                raise UserError(_("Items cannot be grouped by “%s”.", field.string))
            if field.relational and not self._elaf_model_allowed(field.comodel_name):
                raise AccessError(_("Items cannot be grouped by “%s”: its records are not "
                                             "available to you.", field.string))
        elif role == 'date':
            if field.type not in DATE_TYPES or not field.store:
                raise UserError(_("“%s” is not a stored date field.", field.string))
        return field

    # ================================================================== domains
    @api.model
    def _elaf_substitute_tokens(self, domain_str, start=None, end=None):
        today = self._elaf_today()
        values = {
            'UID': str(int(self.env.uid)),
            'MYCOMPANY': str(int(self.env.company.id)),
            'TODAY': repr(fields.Date.to_string(today)),
            # An open bound ("All time", a custom range with one date) means "unbounded", as in
            # the dashboard's own date filter: never False (a comparison with False matches nothing).
            'PERIOD_START': repr(fields.Date.to_string(start)) if start else repr(OPEN_START),
            'PERIOD_END': repr(fields.Date.to_string(end)) if end else repr(OPEN_END),
        }
        return TOKEN_RE.sub(lambda m: values[m.group(1)], domain_str)

    @api.model
    def _elaf_parse_domain(self, model_name, domain, start=None, end=None):
        """Parse and validate a domain (string or list). Returns a list.

        Only literals are accepted: no names, calls, attributes or operators.
        """
        if not domain:
            return []
        if isinstance(domain, str):
            if len(domain) > MAX_DOMAIN_LENGTH:
                raise UserError(_("The filter is too long."))
            text = self._elaf_substitute_tokens(domain.strip(), start, end)
            try:
                value = ast.literal_eval(text)
            except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
                raise UserError(_(
                    "The filter is not a valid domain: only a list of conditions with literal values "
                    "is accepted, for example [(\"state\", \"=\", \"sale\")]."))
        else:
            value = domain
        if isinstance(value, tuple):
            value = list(value)
        if not isinstance(value, list):
            raise UserError(_("The filter must be a list of conditions."))
        return self._elaf_validate_domain(model_name, value, depth=0)

    @api.model
    def _elaf_validate_value(self, value, depth=0):
        if depth > 2:
            raise UserError(_("The filter contains nested values that are not allowed."))
        if value is None or isinstance(value, (bool, int, float, str)):
            return value
        if isinstance(value, (list, tuple)):
            if len(value) > 1000:
                raise UserError(_("A value list of the filter is too long."))
            return [self._elaf_validate_value(v, depth + 1) for v in value]
        raise UserError(_("The filter contains a value that is not allowed."))

    @api.model
    def _elaf_validate_domain(self, model_name, domain, depth=0):
        if depth > 3:
            raise UserError(_("The filter is nested too deeply."))
        if len(domain) > 100:
            raise UserError(_("The filter has too many conditions."))
        result = []
        for element in domain:
            if isinstance(element, str):
                if element not in LOGIC_OPERATORS:
                    raise UserError(_("Unknown operator “%s” in the filter.", element))
                result.append(element)
                continue
            if isinstance(element, bool) and depth == 0 and len(domain) == 1:
                raise UserError(_("The filter must be a list of conditions."))
            if not isinstance(element, (list, tuple)) or len(element) != 3:
                raise UserError(_("Each condition of the filter must be (field, operator, value)."))
            path, operator, value = element
            if not isinstance(path, str) or not isinstance(operator, str):
                raise UserError(_("Each condition of the filter must be (field, operator, value)."))
            operator = operator.lower()
            if operator not in LEAF_OPERATORS:
                raise UserError(_("The operator “%s” is not allowed in a filter.", operator))
            comodel = self._elaf_check_path(model_name, path)
            if operator in ('any', 'not any'):
                if not comodel or not isinstance(value, (list, tuple)):
                    raise UserError(_("“any” needs a relational field and a list of conditions."))
                value = self._elaf_validate_domain(comodel, list(value), depth + 1)
            else:
                value = self._elaf_validate_value(value)
                self._elaf_check_leaf_value(model_name, path, operator, value)
            result.append((path, operator, value))
        return result

    @api.model
    def _elaf_check_leaf_value(self, model_name, path, operator, value):
        """Odoo 17 (like 18) sends a domain value to PostgreSQL as given (19 converts it to the field type
        first and raises ValueError). Refuse a value that does not fit a date, number or boolean
        field the same way, before any SQL runs (a failed SQL cast would abort the transaction)."""
        if operator not in ('=', '!=', '<>', '>', '>=', '<', '<=', 'in', 'not in'):
            return
        Model = self.env[model_name]
        field = None
        for fname in path.split('.'):
            field = Model._fields.get(fname)
            if field is None:
                return
            if field.relational:
                Model = self.env[field.comodel_name]
        if field is None or field.type not in ('date', 'datetime', 'integer', 'float', 'monetary', 'boolean'):
            return
        for item in (value if isinstance(value, list) else [value]):
            if item is None or item is False or (item is True and field.type == 'boolean'):
                continue
            if field.type == 'boolean':
                if item not in (0, 1):
                    raise ValueError("%r does not fit the boolean field %s" % (item, path))
            elif field.type in ('date', 'datetime'):
                if not isinstance(item, str):
                    raise ValueError("%r does not fit the date field %s" % (item, path))
                if field.type == 'date':
                    fields.Date.to_date(item)
                else:
                    fields.Datetime.to_datetime(item)
            elif isinstance(item, bool) or not isinstance(item, (int, float, str)):
                raise ValueError("%r does not fit the number field %s" % (item, path))
            elif isinstance(item, str):
                float(item)

    @api.model
    def _elaf_check_path(self, model_name, path):
        """Check a dotted field path as the current user; return the last comodel (or None)."""
        if not re.fullmatch(r'[a-z_][a-z0-9_]*(\.[a-z_][a-z0-9_]*){0,4}', path or ''):
            raise UserError(_("“%s” is not a valid field path.", path))
        current = model_name
        parts = path.split('.')
        comodel = None
        for index, fname in enumerate(parts):
            if fname == 'id':
                if index != len(parts) - 1:
                    raise UserError(_("“%s” is not a valid field path.", path))
                return None
            readable = self._elaf_readable_fields(current)
            if fname not in readable:
                raise AccessError(_(
                    "The field “%(field)s” does not exist on “%(model)s” or you may not read it.",
                    field=fname, model=current))
            if not readable[fname].get('searchable', True):
                raise UserError(_("The field “%s” cannot be used in a filter.", fname))
            relation = readable[fname].get('relation')
            comodel = None
            if relation:
                if not self._elaf_model_allowed(relation):
                    raise AccessError(_("The filter uses “%s”, whose records are not available "
                                                 "to you.", path))
                comodel = relation
            if index < len(parts) - 1:
                if not relation:
                    raise UserError(_("“%s” is not a valid field path.", path))
                current = relation
        return comodel

    @api.model
    def _elaf_describe_domain(self, model_name, domain):
        """The domain in plain words (one phrase per condition)."""
        op_words = {
            '=': _("is"), '!=': _("is not"), '<>': _("is not"), '>': _("is after / above"),
            '>=': _("is on or after / at least"), '<': _("is before / below"),
            '<=': _("is on or before / at most"), 'in': _("is one of"), 'not in': _("is none of"),
            'like': _("contains"), 'ilike': _("contains"), 'not like': _("does not contain"),
            'not ilike': _("does not contain"), '=like': _("matches"), '=ilike': _("matches"),
            'child_of': _("is under"), 'parent_of': _("is above"), 'any': _("has one matching"),
            'not any': _("has none matching"),
        }
        logic_words = {'&': _("and"), '|': _("or"), '!': _("not")}
        phrases = []
        for element in domain:
            if isinstance(element, str):
                phrases.append(logic_words.get(element, element).upper())
                continue
            path, operator, value = element
            label = self._elaf_path_label(model_name, path)
            if operator in ('any', 'not any'):
                text = _("(conditions)")
            elif value is False or value is None:
                text = _("set") if operator in ('!=', '<>') else _("empty")
                operator = '='
            elif value is True:
                text = _("yes")
            elif isinstance(value, (list, tuple)):
                text = ', '.join(str(v) for v in value)
            elif value in (OPEN_START, OPEN_END):
                text = _("any date")
            else:
                text = str(value)
            phrases.append('%s %s %s' % (label, op_words.get(operator, operator), text))
        return phrases

    @api.model
    def _elaf_path_label(self, model_name, path):
        labels = []
        current = model_name
        for fname in path.split('.'):
            field = self.env[current]._fields.get(fname) if current in self.env else None
            if not field:
                labels.append(fname)
                break
            labels.append(field._description_string(self.env))
            current = field.comodel_name
        return ' › '.join(labels)

    # ================================================================== computation
    @api.model
    def _elaf_currency_field(self, Model, fname):
        field = Model._fields[fname]
        if field.type != 'monetary':
            return None
        cfield = field.get_currency_field(Model)
        if not cfield or cfield not in Model._fields:
            return None
        cur_field = Model._fields[cfield]
        if not (cur_field.store and cur_field.column_type):
            # A non-stored currency (e.g. crm.lead.company_currency) can still be aggregated in SQL
            # when the model or a related path supports it: probe it as Odoo's own Monetary does.
            try:
                Model._read_group_select('%s:max' % cfield, Model._as_query(ordered=False))
            except (ValueError, AccessError):
                return None
        return cfield

    @api.model
    def _elaf_is_company_currency_amount(self, Model, fname):
        """A monetary field whose (non-stored) currency is the company currency."""
        field = Model._fields[fname]
        if field.type != 'monetary':
            return False
        cname = field.get_currency_field(Model)
        cfield = Model._fields.get(cname) if cname else None
        return bool(cfield and (cname == 'company_currency_id' or cfield.related in ('company_id.currency_id',)))

    @api.model
    def _elaf_company_currency_alternative(self, Model, fname):
        """A company-currency field Odoo provides for a foreign-currency amount."""
        for candidate in ('%s_signed' % fname, '%s_company_currency' % fname, 'company_%s' % fname):
            field = Model._fields.get(candidate)
            if field and field.type == 'monetary' and field.store:
                return candidate
        return None

    @api.model
    def _elaf_label(self, Model, fname, value, granularity=None):
        """Display label and drill key of a group value."""
        field = Model._fields[fname]
        if field.type in ('many2one', 'many2many'):
            if not value:
                return _("None"), False
            try:
                check_access(value, 'read')
                return value.display_name, value.id
            except AccessError:
                return _("Restricted #%s", value.id), value.id
        if field.type == 'selection':
            if value is False or value is None:
                return _("None"), False
            labels = dict(field._description_selection(self.env))
            return labels.get(value, str(value)), value
        if field.type == 'boolean':
            return (_("Yes") if value else _("No")), bool(value)
        if field.type in DATE_TYPES:
            if not value:
                return _("None"), False
            day = value.date() if isinstance(value, datetime) else value
            if granularity == 'year':
                label = '%04d' % day.year
            elif granularity == 'quarter':
                label = 'Q%d %04d' % ((day.month - 1) // 3 + 1, day.year)
            elif granularity == 'month':
                label = '%04d-%02d' % (day.year, day.month)
            elif granularity == 'week':
                # Same numbering as Odoo's own list/pivot/graph group label for this language.
                try:
                    year, week = date_utils.weeknumber(babel.Locale.parse(get_lang(self.env).code), day)
                except (ValueError, babel.UnknownLocaleError):
                    year, week = (day + timedelta(days=3)).isocalendar()[:2]
                label = 'W%02d %04d' % (week, year)
            else:
                label = fields.Date.to_string(day)
            return label, fields.Date.to_string(day)
        if value is False or value is None:
            return _("None"), False
        return str(value), value

    @api.model
    def _elaf_bucket_domain(self, Model, fname, key, granularity=None):
        """The domain selecting the records of one group (for 'Open records')."""
        field = Model._fields[fname]
        if field.type in DATE_TYPES:
            if not key:
                return [(fname, '=', False)]
            start = fields.Date.to_date(key)
            granularity = granularity or 'day'
            if granularity == 'day':
                end = start + timedelta(days=1)
            elif granularity == 'week':
                end = start + timedelta(days=7)
            elif granularity == 'month':
                end = _shift_months(start, 1)
            elif granularity == 'quarter':
                end = _shift_months(start, 3)
            else:
                end = date(start.year + 1, 1, 1)
            return self._elaf_date_domain(fname, field.type, start, end - timedelta(days=1))
        if field.type == 'many2many':
            return [(fname, 'in', [key])] if key else [(fname, '=', False)]
        return [(fname, '=', key)]

    @api.model
    def _elaf_aggregate_spec(self, spec):
        """(aggregate spec for _read_group, aggregation). With "show as positive" the minimum of
        the shown values is the maximum of the stored ones (and the other way round)."""
        agg = spec.get('aggregation') or 'count'
        if agg not in AGGREGATIONS:
            raise UserError(_("The aggregation “%s” is not allowed.", agg))
        if agg == 'count':
            return '__count', 'count'
        if not spec.get('measure'):
            # Never fall back to a count: that would show a record count under a money title.
            raise UserError(_("The measure of this item is missing (the field may have been removed). "
                                       "Choose a measure, or use Count."))
        sql_agg = {'min': 'max', 'max': 'min'}.get(agg, agg) if spec.get('invert_sign') else agg
        return '%s:%s' % (spec['measure'], sql_agg), agg

    @api.model
    def _elaf_inverted(self, spec, agg):
        return bool(spec.get('invert_sign')) and agg != 'count'

    @api.model
    def _elaf_prepare(self, spec, board=None):
        """Validate a spec and build the base context of a computation.

        ``spec`` keys: model, domain, date_field, measure, aggregation, groupby,
        granularity, groupby2, granularity2, sort, limit, list_fields, period, date_from,
        date_to, extra_domain.
        """
        Model = self._elaf_check_model(spec.get('model'))
        model_name = Model._name
        companies = self.env['elaf.dash.edition']._elaf_data_companies(board)
        shared_cache = self.env.context.get('elaf_fields_cache')
        ctx = dict(self.env.context, tz=self._elaf_tz_name(), allowed_company_ids=companies.ids,
                   active_test=True, elaf_fields_cache=shared_cache if shared_cache is not None else {})
        engine = self.with_context(ctx)
        Model = Model.with_context(ctx)
        period = spec.get('period') or 'all'
        start, end = engine._elaf_period_range(period, spec.get('date_from'), spec.get('date_to'))
        date_field = spec.get('date_field')
        if date_field:
            engine._elaf_check_field(model_name, date_field, 'date')
        measure = spec.get('measure')
        if measure:
            engine._elaf_check_field(model_name, measure, 'measure')
        for key in ('groupby', 'groupby2'):
            if spec.get(key):
                engine._elaf_check_field(model_name, spec[key], 'group')
        for gkey in ('granularity', 'granularity2'):
            if spec.get(gkey) and spec[gkey] not in GRANULARITIES:
                raise UserError(_("Unknown date grouping “%s”.", spec[gkey]))
        base_domain = engine._elaf_parse_domain(model_name, spec.get('domain') or '[]', start, end)
        if spec.get('extra_domain'):
            # Complete domains concatenate as an implicit AND.
            base_domain = base_domain + engine._elaf_parse_domain(model_name, spec['extra_domain'], start, end)
        if len(companies) and 'company_id' in Model._fields and Model._fields['company_id'].store:
            company_leaf = ['|', ('company_id', '=', False), ('company_id', 'in', companies.ids)]
        else:
            company_leaf = []
        return {
            'engine': engine, 'Model': Model, 'model': model_name, 'period': period,
            'start': start, 'end': end, 'date_field': date_field,
            'base_domain': base_domain, 'company_leaf': company_leaf, 'companies': companies,
            'domain_src': (spec.get('domain') or '[]', spec.get('extra_domain')),
        }

    @api.model
    def _elaf_base_domain_for(self, prep, start, end):
        """The item filter for another date range (only differs when it uses %PERIOD_START/END)."""
        domain_src, extra_src = prep['domain_src']
        uses_period = any(isinstance(src, str) and '%PERIOD_' in src for src in (domain_src, extra_src))
        if not uses_period:
            return prep['base_domain']
        domain = self._elaf_parse_domain(prep['model'], domain_src, start, end)
        if extra_src:
            domain = domain + self._elaf_parse_domain(prep['model'], extra_src, start, end)
        return domain

    @api.model
    def _elaf_full_domain(self, prep, start=None, end=None, use_period=True, base_domain=None):
        """Item filter + company + date range (complete domains concatenate as AND)."""
        base = prep['base_domain'] if base_domain is None else base_domain
        domain = list(base) + list(prep['company_leaf'])
        if use_period and prep['date_field'] and (start or end):
            ftype = prep['Model']._fields[prep['date_field']].type
            domain += prep['engine']._elaf_date_domain(prep['date_field'], ftype, start, end)
        return domain

    @api.model
    def _elaf_mixed_currency_warning(self, Model, measure):
        alternative = self._elaf_company_currency_alternative(Model, measure) if measure else None
        if alternative:
            return _(
                "These records are in several currencies. Choose the company-currency measure “%s” to get one "
                "total.", Model._fields[alternative]._description_string(self.env))
        return _(
            "These records are in several currencies and the model has no company-currency amount: the total "
            "is not shown to avoid a wrong figure.")

    @api.model
    def _elaf_measure(self, prep, spec, domain, groupby=()):
        """Run one aggregate query. Returns (rows, currency_info, warning).

        rows: list of (group values..., value). Monetary measures are checked for mixed
        currencies in the same query; mixed currencies give a warning (naming the company-
        currency field when Odoo provides one) instead of a wrong total. The measure is never
        swapped silently: the figure keeps its meaning and sign from one day to the next.
        """
        Model = prep['Model']
        agg_spec, agg = self._elaf_aggregate_spec(spec)
        measure = spec.get('measure') if agg != 'count' else None
        cfield = self._elaf_currency_field(Model, measure) if measure else None
        aggregates = [agg_spec]
        if cfield:
            # Odoo 17 has no array_agg_distinct: the lowest and highest currency id of each group
            # tell whether the group mixes currencies (and which one it is when it does not).
            aggregates += ['%s:min' % cfield, '%s:max' % cfield]
        order = spec.get('_order')
        rows = Model._read_group(domain, groupby=list(groupby), aggregates=aggregates,
                                 limit=spec.get('_limit'), order=order)
        currency = None
        warning = False
        if measure and not cfield and self._elaf_is_company_currency_amount(Model, measure):
            currencies = prep['companies'].currency_id
            if len(currencies) > 1:
                warning = self._elaf_mixed_currency_warning(Model, None)
            else:
                cur = currencies[:1] or self.env.company.currency_id
                currency = {'symbol': cur.symbol, 'position': cur.position, 'name': cur.name,
                            'digits': cur.decimal_places}
        if cfield:
            ids = set()
            for row in rows:
                ids.update(i for i in row[-2:] if i)
            if len(ids) > 1:
                warning = self._elaf_mixed_currency_warning(Model, measure)
            elif ids:
                cur = self.env['res.currency'].browse(ids.pop())
                currency = {'symbol': cur.symbol, 'position': cur.position, 'name': cur.name,
                            'digits': cur.decimal_places}
            rows = [row[:-2] for row in rows]
        if self._elaf_inverted(spec, agg):
            rows = [tuple(row[:-1]) + ((-row[-1] if row[-1] else row[-1]),) for row in rows]
        return rows, currency, warning

    # ---------------------------------------------------------------- public helpers
    @api.model
    def _elaf_compute(self, spec, item_type, board=None):
        """Compute the data of one item spec (already access-checked)."""
        prep = self._elaf_prepare(spec, board)
        engine = prep['engine']
        method = getattr(engine, '_elaf_data_%s' % item_type, None)
        if method is None:
            raise UserError(_("Unknown item type “%s”.", item_type))
        result = method(prep, spec)
        result.setdefault('type', item_type)
        result.setdefault('model', prep['model'])
        open_domain = result.pop('_open_domain', None)
        if open_domain is None:
            open_domain = engine._elaf_full_domain(prep, prep['start'], prep['end'])
        result['open_domain'] = open_domain
        result['domain_words'] = engine._elaf_describe_domain(prep['model'], prep['base_domain'])
        result['period'] = {
            'key': prep['period'],
            'start': fields.Date.to_string(prep['start']) if prep['start'] else False,
            'end': fields.Date.to_string(prep['end']) if prep['end'] else False,
        }
        return result

    # ---------------------------------------------------------------- KPI
    @api.model
    def _elaf_data_kpi(self, prep, spec):
        domain = self._elaf_full_domain(prep, prep['start'], prep['end'])
        rows, currency, warning = self._elaf_measure(prep, spec, domain)
        value = (rows[0][0] if rows else 0) or 0
        result = {'value': value, 'currency': currency, 'warning': warning, 'previous': None,
                  'delta_pct': None, 'target': spec.get('target_value') or None, 'target_pct': None}
        if warning:
            result['value'] = None
        if spec.get('compare_previous') and prep['date_field'] and prep['start'] and prep['end'] and not warning:
            p_start, p_end = self._elaf_previous_range(prep['period'], prep['start'], prep['end'])
            p_domain = self._elaf_full_domain(prep, p_start, p_end,
                                              base_domain=self._elaf_base_domain_for(prep, p_start, p_end))
            p_rows, p_currency, p_warning = self._elaf_measure(prep, spec, p_domain)
            previous = (p_rows[0][0] if p_rows else 0) or 0
            same_currency = not (currency and p_currency) or currency['name'] == p_currency['name']
            if not p_warning and same_currency:
                result['previous'] = previous
                result['previous_range'] = [fields.Date.to_string(p_start), fields.Date.to_string(p_end)]
                result['delta_pct'] = round((value - previous) * 100.0 / abs(previous), 1) if previous else None
        if result['target'] and result['value'] is not None:
            result['target_pct'] = round(value * 100.0 / result['target'], 1)
        return result

    # ---------------------------------------------------------------- grouped (bar, line, pie, list)
    @api.model
    def _elaf_groupby_spec(self, prep, fname, granularity):
        field = prep['Model']._fields[fname]
        if field.type in DATE_TYPES:
            return '%s:%s' % (fname, granularity or 'month'), granularity or 'month'
        return fname, None

    @api.model
    def _elaf_value_order(self, agg_spec, descending, invert=False):
        """ORDER BY on the aggregate. Groups without any value (NULL aggregate, shown as 0) are
        listed last in both directions: they never push real groups out of a Top N."""
        if invert:
            descending = not descending
        return '%s %s nulls last' % (agg_spec, 'desc' if descending else 'asc')

    @api.model
    def _elaf_bucket_step(self, day, granularity):
        if granularity == 'day':
            return day + timedelta(days=1)
        if granularity == 'week':
            return day + timedelta(days=7)
        if granularity == 'month':
            return _shift_months(day, 1)
        if granularity == 'quarter':
            return _shift_months(day, 3)
        return date(day.year + 1, 1, 1)

    @api.model
    def _elaf_bucket_sequence(self, first, last, granularity, limit=MAX_POINTS):
        """Bucket start dates from ``first`` to ``last`` (both returned by _read_group, so the week
        alignment is the framework's), at most ``limit`` (the most recent ones)."""
        days = []
        day = first
        while day <= last:
            days.append(day)
            day = self._elaf_bucket_step(day, granularity)
            if len(days) > 10 * MAX_POINTS:
                break
        return days[-limit:]

    @api.model
    def _elaf_grouped(self, prep, spec, default_sort='value_desc', chronological=False, fill=False):
        """One level of grouping. ``chronological``: a date grouping is always a time axis (line,
        bar + line). ``fill``: empty periods of a time axis are shown (0, or empty for avg/min/max)
        so the axis is not compressed, like Odoo's own graph view."""
        Model = prep['Model']
        fname = spec.get('groupby')
        if not fname:
            raise UserError(_("Choose a field to group by."))
        gb_spec, granularity = self._elaf_groupby_spec(prep, fname, spec.get('granularity'))
        is_time = granularity is not None
        agg_spec, agg = self._elaf_aggregate_spec(spec)
        invert = self._elaf_inverted(spec, agg)
        sort = spec.get('sort') or ('label_asc' if is_time else default_sort)
        if is_time and chronological and sort in ('value_desc', 'value_asc'):
            sort = 'label_asc'
        limit = max(1, min(int(spec.get('limit') or 10), MAX_POINTS))
        if sort in ('value_desc', 'value_asc'):
            order = self._elaf_value_order(agg_spec, sort == 'value_desc', invert)
        elif sort == 'label_desc':
            order = '%s desc' % gb_spec
        else:
            order = '%s asc' % gb_spec
        # A time axis keeps every bucket (cut at MAX_POINTS); a ranking keeps the Top N (one extra
        # row tells whether groups were left out).
        time_axis = is_time and sort in ('label_asc', 'label_desc')
        spec = dict(spec, _order=order, _limit=None if time_axis else limit + 1)
        domain = self._elaf_full_domain(prep, prep['start'], prep['end'])
        rows, currency, warning = self._elaf_measure(prep, spec, domain, groupby=[gb_spec])
        if time_axis:
            dated = [row for row in rows if row[0]]
            undated = [row for row in rows if not row[0]]
            if fill and dated:
                by_key = {}
                for group_value, value in dated:
                    day = group_value.date() if isinstance(group_value, datetime) else group_value
                    by_key[day] = value
                first, last = min(by_key), max(by_key)
                empty = 0 if agg in ('count', 'sum') else None
                dated = [(day, by_key.get(day, empty)) for day in self._elaf_bucket_sequence(
                    first, last, granularity, limit=10 * MAX_POINTS)]
                if sort == 'label_desc':
                    dated.reverse()
            truncated = len(dated) > MAX_POINTS
            if truncated:
                dated = dated[-MAX_POINTS:] if sort == 'label_asc' else dated[:MAX_POINTS]
            rows = dated + undated
        else:
            truncated = len(rows) > limit
            rows = rows[:limit]
        labels, values, keys, domains = [], [], [], []
        for group_value, value in rows:
            label, key = self._elaf_label(Model, fname, group_value, granularity)
            labels.append(label)
            if warning:
                values.append(None)
            elif value is None and agg not in ('count', 'sum'):
                values.append(None)
            else:
                values.append(value or 0)
            keys.append(key)
            bucket = self._elaf_bucket_domain(Model, fname, key, granularity)
            domains.append(domain + bucket)
        return {
            'labels': labels, 'values': values, 'keys': keys, 'domains': domains,
            'currency': currency, 'warning': warning, 'is_time': is_time,
            'groupby': fname, 'granularity': granularity,
            'groupby_label': Model._fields[fname]._description_string(self.env),
            'measure_label': self._elaf_measure_label(prep, spec),
            'truncated': truncated, 'additive': agg in ('count', 'sum'),
        }

    @api.model
    def _elaf_measure_label(self, prep, spec):
        _agg_spec, agg = self._elaf_aggregate_spec(spec)
        if agg == 'count':
            return _("Count")
        label = prep['Model']._fields[spec['measure']]._description_string(self.env)
        names = {'sum': _("Sum"), 'avg': _("Average"), 'min': _("Minimum"),
                 'max': _("Maximum")}
        return '%s (%s)' % (label, names[agg])

    @api.model
    def _elaf_data_bar(self, prep, spec):
        return self._elaf_grouped(prep, spec, fill=True)

    @api.model
    def _elaf_data_line(self, prep, spec):
        return self._elaf_grouped(prep, spec, default_sort='label_asc', chronological=True, fill=True)

    @api.model
    def _elaf_data_pie(self, prep, spec):
        return self._elaf_grouped(prep, spec)

    @api.model
    def _elaf_data_list(self, prep, spec):
        if spec.get('list_mode') != 'flat':
            result = self._elaf_grouped(prep, spec)
            result['mode'] = 'grouped'
            return result
        return self._elaf_flat_list(prep, spec)

    @api.model
    def _elaf_flat_list(self, prep, spec):
        Model = prep['Model']
        columns = [c for c in (spec.get('list_fields') or []) if c]
        if not columns:
            columns = [Model._rec_name or 'display_name'] if (Model._rec_name or 'display_name') in Model._fields else ['display_name']
            if spec.get('measure'):
                columns.append(spec['measure'])
            if prep['date_field']:
                columns.append(prep['date_field'])
        readable = self._elaf_readable_fields(prep['model'])
        for col in columns:
            if col != 'display_name' and col not in readable:
                raise AccessError(_(
                    "The field “%(field)s” does not exist on “%(model)s” or you may not read it.",
                    field=col, model=prep['model']))
        limit = max(1, min(int(spec.get('limit') or 10), LIST_LIMIT_MAX))
        order_field = spec.get('measure') or prep['date_field']
        sort = spec.get('sort') or 'value_desc'
        if order_field and sort in ('value_desc', 'value_asc'):
            # Records without a value are listed last, whatever the direction.
            order = '%s %s nulls last, id desc' % (order_field, 'desc' if sort == 'value_desc' else 'asc')
        else:
            order = 'id desc'
        domain = self._elaf_full_domain(prep, prep['start'], prep['end'])
        # One query for ids and values (search + read would cost two).
        rows_data = Model.search_read(domain, [c for c in columns if c != 'display_name' or 'display_name' in Model._fields],
                                      order=order, limit=limit)
        headers = []
        for col in columns:
            field = Model._fields.get(col)
            headers.append({'name': col, 'label': field._description_string(self.env) if field else col,
                            'type': field.type if field else 'char'})
        rows = []
        for data in rows_data:
            cells = []
            for header in headers:
                value = data.get(header['name'])
                field = Model._fields.get(header['name'])
                if field and field.type == 'many2one':
                    value = value[1] if value else ''
                elif field and field.type in ('one2many', 'many2many'):
                    value = len(value or [])
                elif field and field.type == 'selection':
                    value = dict(field._description_selection(self.env)).get(value, value or '')
                elif field and field.type in DATE_TYPES:
                    if isinstance(value, datetime):
                        # In the company time zone (the engine's context), like every other date here.
                        value = fields.Datetime.to_string(fields.Datetime.context_timestamp(self, value))
                    else:
                        value = fields.Date.to_string(value) if value else ''
                elif value is False and (not field or field.type not in ('boolean', 'integer', 'float', 'monetary')):
                    value = ''
                cells.append(value)
            rows.append({'id': data['id'], 'cells': cells})
        return {'mode': 'flat', 'headers': headers, 'rows': rows,
                'total': Model.search_count(domain) if len(rows) >= limit else len(rows)}
