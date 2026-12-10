"""Odoo 14/15/16 compatibility: the Odoo 17 ``_read_group`` contract (and Odoo 16's ``weeknumber``).

Odoo 14 also lacks the many2many group of Odoo 15's ``_inherits_join_calc`` (rebuilt in
:func:`_process_groupby` with the same LEFT JOIN and comodel record rules), ``Field.groupable``
(:func:`_groupable`) and ``Monetary.get_currency_field`` (:func:`currency_field_name`).

Odoo 17 offers ``Model._read_group(domain, groupby, aggregates, limit=, order=)`` returning
plain tuples (records for many2one/many2many groups, dates for date granularities, the
aggregate values in the order requested). Odoo 16 only has the dictionary-based
``read_group``, whose ``orderby`` refuses ``nulls last`` and which reads the display name
of every many2one group (extra queries). :func:`read_group_rows` builds the same single
query as Odoo 17 from the Odoo 16 building blocks: access rights, record rules
(``_apply_ir_rules``, also on the comodel of a many2many group), ``_inherits`` joins,
time zone and ``date_trunc`` of date groups are all Odoo's own. Only field names checked
against ``_fields`` and aliases generated here reach the SQL text.
"""
import datetime

from dateutil.relativedelta import relativedelta, MO, TU, WE, TH, FR, SA, SU

from odoo.exceptions import UserError
from odoo.models import VALID_AGGREGATE_FUNCTIONS
from odoo.osv.query import Query

DIRECTIONS = ('asc', 'desc')


def _aggregate_alias(index):
    return '_elaf_agg_%d' % index


def _groupable(field):
    """Odoo 15's ``Field.groupable``: a stored column, or a stored many2many."""
    field = field.base_field
    return bool(field.store and (field.type == 'many2many' or field.column_type))


def currency_field_name(model, field):
    """Odoo 15's ``Monetary.get_currency_field`` (Odoo 14 sets ``currency_field`` at setup)."""
    return field.currency_field or (
        'currency_id' if 'currency_id' in model._fields else
        'x_currency_id' if 'x_currency_id' in model._fields else
        None
    )


def _process_groupby(model, spec, query):
    """``_read_group_process_groupby``, with Odoo 15's many2many group: a LEFT JOIN on the
    relation table restricted by the record rules of the comodel (Odoo 14's
    ``_inherits_join_calc`` only knows columns)."""
    fname = spec.split(':')[0]
    field = model._fields.get(fname)
    if field is None or field.type != 'many2many':
        return model._read_group_process_groupby(spec, query)
    if field.inherited:
        raise UserError("Field %s is not a stored field and cannot be grouped." % field)
    comodel = model.env[field.comodel_name]
    subquery = Query(model.env.cr, comodel._table)
    comodel._apply_ir_rules(subquery)
    extra, extra_params = None, ()
    if subquery.where_clause:
        subquery_str, extra_params = subquery.select()
        extra = '"{rhs}"."%s" IN (%s)' % (field.column2, subquery_str)
    rel_alias = query.left_join(model._table, 'id', field.relation, field.column1, field.name,
                                extra=extra, extra_params=extra_params)
    return {
        'field': fname,
        'groupby': spec,
        'type': 'many2many',
        'display_format': None,
        'interval': None,
        'tz_convert': False,
        'qualified_field': '"%s"."%s"' % (rel_alias, field.column2),
    }


def read_group_rows(model, domain, groupby=(), aggregates=(), limit=None, order=None):
    """Odoo 17 style ``_read_group`` for Odoo 16.

    :param model: recordset (its user, ``sudo`` and context are honoured).
    :param groupby: list of ``field`` or ``field:granularity`` specs.
    :param aggregates: list of ``__count`` or ``field:func`` specs.
    :param order: comma-separated ``<groupby or aggregate spec> [asc|desc] [nulls first|last]``.
    :return: list of tuples ``(*groupby values, *aggregate values)``.
    """
    model.check_access_rights('read')
    groupby = list(groupby)
    aggregates = list(aggregates)
    query = model._where_calc(domain)
    model._apply_ir_rules(query, 'read')
    annotated = [_process_groupby(model, spec, query) for spec in groupby]
    for gb in annotated:
        field = model._fields[gb['field']]
        if not _groupable(field):
            raise UserError("Field %s is not a stored field and cannot be grouped." % field)

    select_terms = []
    flush_fnames = [gb['field'] for gb in annotated]
    aliases = {}
    for index, spec in enumerate(aggregates):
        alias = _aggregate_alias(index)
        aliases[spec] = alias
        if spec == '__count':
            select_terms.append('COUNT(*) AS "%s"' % alias)
            continue
        fname, func = spec.split(':')
        field = model._fields.get(fname)
        if field is None:
            raise ValueError("Invalid field %r on model %r" % (fname, model._name))
        if not (field.base_field.store and field.base_field.column_type):
            raise ValueError("Cannot aggregate field %r." % fname)
        if func not in VALID_AGGREGATE_FUNCTIONS:
            raise ValueError("Invalid aggregation function %r." % func)
        flush_fnames.append(fname)
        expr = model._inherits_join_calc(model._table, fname, query)
        if func == 'count_distinct':
            select_terms.append('COUNT(DISTINCT %s) AS "%s"' % (expr, alias))
        else:
            select_terms.append('%s(%s) AS "%s"' % (func.upper(), expr, alias))
    for gb in annotated:
        # Same alias as Odoo 16's read_group: _read_group_prepare orders on it.
        select_terms.append('%s AS "%s"' % (gb['qualified_field'], gb['groupby']))

    model._flush_search(domain, fields=flush_fnames)

    groupby_terms = [gb['qualified_field'] for gb in annotated]
    orderby_terms = []
    for part in (order or '').split(','):
        words = part.split()
        if not words:
            continue
        nulls = ''
        if len(words) >= 3 and words[-2].lower() == 'nulls' and words[-1].lower() in ('first', 'last'):
            nulls = ' NULLS %s' % words[-1].upper()
            words = words[:-2]
        if len(words) > 2 or (len(words) == 2 and words[1].lower() not in DIRECTIONS):
            raise ValueError("Invalid order %r" % part)
        direction = words[1].upper() if len(words) == 2 else 'ASC'
        if words[0] in aliases:
            orderby_terms.append('"%s" %s%s' % (aliases[words[0]], direction, nulls))
            continue
        # A group: Odoo 16 orders it (many2one on the comodel's order, with its join).
        gb_terms, ob_terms = model._read_group_prepare(' '.join(words), [], annotated, query)
        groupby_terms += [term for term in gb_terms if term not in groupby_terms]
        orderby_terms += [term + nulls for term in ob_terms]

    from_clause, where_clause, params = query.get_sql()
    sql = 'SELECT %s FROM %s' % (', '.join(select_terms) or '1', from_clause)
    if where_clause:
        sql += ' WHERE %s' % where_clause
    if groupby_terms:
        sql += ' GROUP BY %s' % ', '.join(groupby_terms)
    if orderby_terms:
        sql += ' ORDER BY %s' % ', '.join(orderby_terms)
    if limit:
        sql += ' LIMIT %d' % int(limit)
    model.env.cr.execute(sql, params)
    fetched = model.env.cr.fetchall()

    n_agg = len(aggregates)
    result = []
    for row in fetched:
        values = []
        for index, gb in enumerate(annotated):
            value = row[n_agg + index]
            field = model._fields[gb['field']]
            if field.type in ('many2one', 'many2many'):
                value = model.env[field.comodel_name].browse(value or ())
            elif field.type == 'date' and isinstance(value, datetime.datetime):
                value = value.date()
            elif value is None:
                value = False
            values.append(value)
        values.extend(row[:n_agg])
        result.append(tuple(values))
    return result


def search_nulls_last(model, domain, fname, descending, limit):
    """``search`` ordered on a stored column with records without a value last in both
    directions (Odoo 16's ``order`` refuses ``nulls last``), then ``id desc``."""
    direction = 'DESC' if descending else 'ASC'
    query = model._search(domain, limit=limit, order='%s %s, id desc' % (fname, direction.lower()))
    if isinstance(query, list):
        return model.browse()   # the domain is always false (Odoo 16 returns [])
    field = model._fields[fname]
    if not (field.store and field.column_type):
        raise ValueError("Cannot order on field %r." % fname)
    query.order = '"%s"."%s" %s NULLS LAST, "%s"."id" DESC' % (model._table, fname, direction, model._table)
    return model.browse(list(query))


_WEEKDAYS = (MO, TU, WE, TH, FR, SA, SU)


def weeknumber(locale, day):
    """(year, week number) of ``day`` for ``locale``: Odoo 16's ``date_utils.weeknumber``, which
    Odoo 15 does not have. ISO locales use the ISO calendar; for the others the first week of a
    year is the one containing 1 January (from the locale's first day of the week), so
    28 December 2026 is in week 1 of 2027 in en_US. (Odoo 15's own group label, babel
    ``'W'w YYYY``, names that week "W53 2026".)"""
    if locale.first_week_day == 0 and locale.min_week_days == 4:
        return day.isocalendar()[:2]
    first_next = day.replace(year=day.year + 1, month=1, day=1)         - relativedelta(weekday=_WEEKDAYS[locale.first_week_day](-1))
    if day >= first_next:
        return day.year + 1, 1
    first = day.replace(month=1, day=1) - relativedelta(weekday=_WEEKDAYS[locale.first_week_day](-1))
    return day.year, (day - first).days // 7 + 1
