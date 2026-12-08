"""An upgraded installation keeps to its listed business actions.

Form buttons with confirmation are the default for new installs only (#606); an
administrator opts an existing one in under Settings -> "Agent can use Odoo buttons".
"""


def migrate(cr, version):
    cr.execute(
        """INSERT INTO ir_config_parameter (key, value)
           VALUES ('botify_agent.button_mode', 'listed_only')
           ON CONFLICT (key) DO NOTHING"""
    )
