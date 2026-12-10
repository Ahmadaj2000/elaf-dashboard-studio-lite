{
    'name': 'Dashboard Studio Lite',
    'version': '14.0.1.0.0',
    'category': 'Productivity',
    'summary': 'Build a live dashboard from any Odoo model: KPI cards, bar, line, pie and list items '
               'computed with each user\'s own access rights. Lite: 1 dashboard, 6 items, one company.',
    'description': """
Dashboard Studio Lite
=====================
Build a live dashboard from your own Odoo data, without code.

* KPI cards with the change against the previous period and a target bar.
* Bar (vertical or horizontal), line (or area), pie (or doughnut) and list items
  (grouped or flat, top N).
* Any model you are allowed to read: pick a measure (count, sum, average, minimum,
  maximum), a grouping (with day, week, month, quarter or year buckets for dates) and
  a filter (an Odoo domain with the tokens %UID, %MYCOMPANY, %TODAY, %PERIOD_START and
  %PERIOD_END).
* Every number is computed with the viewer's own access rights and record rules.
  Domains are parsed as literals only, every field is checked, and technical models
  are refused.
* Date filters: today, this week, this month, this quarter, this year, custom range.
  Dates are bucketed in the company time zone.
* "Open records" on every item shows the exact records behind the number, with the
  filter explained in plain words.
* Drag and resize items on a 12-column grid. Charts are right-to-left in Arabic.
* English and Arabic.

Lite edition limits (fully disclosed)
-------------------------------------
* 1 dashboard in the database.
* Up to 6 items in total.
* Item types: KPI, bar, line, pie and list.
* One company.
* No sharing (the dashboard is visible to its owner and to dashboard managers).
* No AI, alerts, scheduled e-mails, exports, templates (except one Starter board),
  drill-down by a second field or TV mode.
* When a limit is reached, existing items keep working and can always be edited or
  removed.

A Pro edition is available.

Charts are drawn with Apache ECharts 5.5.1 (Apache License 2.0), shipped with the
module; no file is loaded from the internet.
""",
    'author': 'Elaf Development',
    'website': 'https://www.elaf-development.com/',
    'support': 'info@elaf-development.com',
    'license': 'LGPL-3',
    'depends': ['base', 'web', 'mail'],
    'data': [
        'security/dash_security.xml',
        'security/ir.model.access.csv',
        'views/assets.xml',
        'data/dash_data.xml',
        'views/dash_board_views.xml',
        'views/dash_client_actions.xml',
        'views/res_config_settings_views.xml',
        'views/dash_menus.xml',
    ],
    # Odoo 14: no 'assets' key. JS and SCSS are added to web.assets_backend by views/assets.xml;
    # OWL templates are listed here (paths relative to the module).
    'qweb': [
        'static/src/board/dash_board.xml',
        'static/src/board/dash_chart.xml',
        'static/src/board/dash_compat.xml',
        'static/src/editor/dash_editor.xml',
        'static/src/comparison/dash_comparison.xml',
    ],
    'images': ['static/description/banner.png', 'static/description/main_screenshot.png'],
    'uninstall_hook': 'uninstall_hook',
    'application': True,
    'installable': True,
}
