"""Adopt a hand-added mrp.workorder action_mark_as_done row before the data file ships it.

Without this the new data record hits unique(model, method) and the upgrade fails.
A row still at the one-record default may now take up to 50 work orders in one approval.
"""

import logging

_logger = logging.getLogger(__name__)

XMLID = "method_mrp_workorder_action_mark_as_done"


def migrate(cr, version):
    cr.execute("SELECT 1 FROM ir_model_data WHERE module = 'botify_agent' AND name = %s", (XMLID,))
    if cr.fetchone():
        return
    cr.execute(
        "SELECT id FROM botify_agent_method WHERE model = 'mrp.workorder' AND method = 'action_mark_as_done'"
    )
    row = cr.fetchone()
    if not row:
        return
    cr.execute(
        """INSERT INTO ir_model_data (module, name, model, res_id, noupdate)
           VALUES ('botify_agent', %s, 'botify.agent.method', %s, true)""",
        (XMLID, row[0]),
    )
    cr.execute(
        """UPDATE botify_agent_method SET record_arity = 'many', max_records = 50
           WHERE id = %s AND record_arity = 'one' AND max_records = 1""",
        (row[0],),
    )
    _logger.info("Botify 3.3.1: adopted the existing mrp.workorder action_mark_as_done row")
