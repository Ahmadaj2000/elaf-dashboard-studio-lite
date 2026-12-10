from odoo import fields, models

from .dash_engine import EXTRA_DENY_PARAM


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    elaf_dash_extra_deny = fields.Char(
        string='Models refused by Dashboard Studio',
        config_parameter=EXTRA_DENY_PARAM,
        help="Extra models that dashboards may never use, separated by commas (wildcards allowed, "
             "e.g. hr.payslip*, account.analytic.*). Technical models are always refused.")
