from odoo import SUPERUSER_ID, api

from . import models


def uninstall_hook(cr, registry):
    """Remove the system parameters the module wrote outside its data files (settings, UI flags)."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['ir.config_parameter'].sudo().search([('key', '=like', 'elaf_dashboard_studio_lite.%')]).unlink()
