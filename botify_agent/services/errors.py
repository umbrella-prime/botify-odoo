"""Odoo exceptions → the normalized errors Botify understands
(packages/connectors/odoo/src/client.ts ERROR_MAP)."""

import logging
import re
import uuid

from psycopg2 import errors as pg_errors

from odoo.exceptions import AccessError, MissingError, UserError, ValidationError

_logger = logging.getLogger(__name__)
MAX_MESSAGE = 500


IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*(\.[a-z0-9_]+)*$")
GAP_REASONS = frozenset({
    "method_not_listed", "method_denied", "orm_method", "private_method", "not_a_button", "button_groups",
    "button_hidden", "button_condition", "field_not_writable", "status_governed", "unknown_field",
    "model_not_writable", "wizard", "button_context",
})


def gap(model, target, reason):
    """A capability gap: what the agent could not do, as identifiers only (never values or text)."""
    assert reason in GAP_REASONS, reason
    result = {"reason": reason}
    for key, value in (("model", model), ("target", target)):
        if isinstance(value, str) and len(value) <= 128 and IDENTIFIER.fullmatch(value):
            result[key] = value
    return result


class OperationError(Exception):
    """A refusal decided by the module itself (never an Odoo traceback)."""

    def __init__(self, code, message, gap=None):
        super().__init__(message)
        self.code = code
        self.gap = gap


def _required_field(env, exception):
    """The field behind a NOT NULL violation, as ``(name, label)``, or None."""
    diag = getattr(exception, "diag", None)
    table, column = getattr(diag, "table_name", None), getattr(diag, "column_name", None)
    if not (table and column and IDENTIFIER.fullmatch(column)):
        return None
    model = next((m for m in env.registry.values() if getattr(m, "_table", None) == table and not m._abstract), None)
    field = model and model._fields.get(column)
    if not field or not env[model._name]._has_field_access(field, "read"):
        return None
    return column, field._description_string(env)


def error(code, message):
    return {"code": code, "message": str(message)[:MAX_MESSAGE]}


def normalize(env, exception):
    """Return a bounded user-facing message without access details or tracebacks."""
    if isinstance(exception, OperationError):
        result = error(exception.code, exception)
        if reason := getattr(exception, "reason", None):
            result["reason"] = reason
        if exception.gap:
            result["gap"] = exception.gap
        return result
    if isinstance(exception, (AccessError, MissingError)):
        return error("ACCESS_DENIED", env._("the requested records are unavailable"))
    if isinstance(exception, (ValidationError, UserError)):
        return error("VALIDATION_FAILED", exception.args[0] if exception.args else env._("invalid"))
    if isinstance(exception, pg_errors.NotNullViolation) and (required := _required_field(env, exception)):
        # Odoo's create/write left a required field empty: name it, as the form does.
        result = error("VALIDATION_FAILED", env._("a required field is missing: %(label)s (%(field)s)", label=required[1], field=required[0]))
        result["fields"] = [required[0]]
        return result
    if isinstance(exception, (pg_errors.SerializationFailure, pg_errors.LockNotAvailable)):
        return error("CONFLICT", env._("the records are being changed by someone else; try again"))
    reference = uuid.uuid4().hex[:12]
    _logger.exception("botify_agent: operation failed (ref %s)", reference)
    return error("INTERNAL", env._("Odoo could not complete the operation (ref %s)", reference))
