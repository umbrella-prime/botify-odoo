"""Existing method rows keep meaning what they meant: none of them is raise-only (#606)."""


def migrate(cr, version):
    cr.execute("ALTER TABLE botify_agent_method ADD COLUMN IF NOT EXISTS raise_only boolean")
    cr.execute("UPDATE botify_agent_method SET raise_only = false WHERE raise_only IS NULL")
