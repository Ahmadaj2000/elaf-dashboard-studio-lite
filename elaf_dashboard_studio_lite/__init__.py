from . import models


def uninstall_hook(env):
    """Remove the system parameters the module wrote outside its data files (settings, UI flags)."""
    env['ir.config_parameter'].sudo().search([('key', '=like', 'elaf_dashboard_studio_lite.%')]).unlink()
