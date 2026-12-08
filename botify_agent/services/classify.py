"""The platform risk class of one operation, computed again in Odoo.

Same rules and same baseline (``data/risk_baseline.json``) as Botify's
classifier (packages/connectors/odoo/src/classify.ts), plus this database's
own field rules and write restrictions. A grant whose class is weaker than
this one is refused: classification only ever tightens.
"""

import json
import os

from . import config, errors, params, profile

RISK_CLASSES = ["read", "low_write", "high_write", "financial", "destructive", "external_communication"]
RANK = {
    "read": 0,
    "low_write": 1,
    "high_write": 2,
    "financial": 3,
    "destructive": 3,
    "external_communication": 3,
}
BATCH_OPS = ("create_batch", "write_batch")
CALL_OPS = ("call", "call_wizard")
READ_OPS = {
    "context", "capabilities", "find", "list_models", "describe_model", "search", "read",
    "count", "aggregate", "name_search", "name_search_batch", "open_record",
}

with open(os.path.join(os.path.dirname(__file__), "..", "data", "risk_baseline.json"), encoding="utf-8") as handle:
    BASELINE = json.load(handle)

SKIPPED_MODEL_PREFIXES = tuple(BASELINE["refusedWriteModelPrefixes"])


class Refused(Exception):
    """The operation is not allowed at all (``code``: the module error code)."""

    def __init__(self, code, message, gap=None):
        super().__init__(message)
        self.code = code
        self.gap = gap


def problem_gap(model, problem):
    """The capability gap behind a ``writable_problem`` text (``<reason>:<field>…``).
    The target is kept only when it is a real field: an invented name may be customer text."""
    reason, _, rest = problem.partition(":")
    field = rest.split(":", 1)[0]
    if reason == "field_not_writable" and "business action" in rest:
        reason = "status_governed"
    target = field if field in model._fields else None
    return errors.gap(model._name, target, reason if reason in errors.GAP_REASONS else "field_not_writable")


def stricter(a, b):
    return b if RANK[b] > RANK[a] else a


# Two different top-rank classes in one operation (a price change that also
# archives) would need both enabled and confirmed as both: refused, to be split.
MIXED = "mixed_high_risk"


def tighten(a, b):
    if MIXED in (a, b) or (a != b and RANK[a] == RANK[b] == 3):
        return MIXED
    return stricter(a, b)


def _financial_field(name):
    return name in BASELINE["financialFields"] or any(
        name.startswith(prefix) for prefix in BASELINE["financialFieldPrefixes"]
    )


def _financial_model(model):
    return model in BASELINE["financialModels"] or any(
        model.startswith(prefix) for prefix in BASELINE["financialModelPrefixes"]
    )


def write_refused(env, model):
    return (
        model in BASELINE["refusedWriteModels"]
        or model.startswith(SKIPPED_MODEL_PREFIXES)
        or model in config.get_refused_write_models(env)
    )


def _require_writable_model(env, model):
    if write_refused(env, model):
        raise Refused("OPERATION_REFUSED", "model_not_writable:%s" % model, errors.gap(model, None, "model_not_writable"))


def business_actions(model):
    """Names of the actions the agent may run on this model: the listed rows and, unless the
    installation keeps to the list, the form buttons the employee's groups allow."""
    env = model.env
    rows = env["botify.agent.method"].with_context(active_test=False).search([("model", "=", model._name)])
    names = rows.filtered(lambda row: row.active and not row.raise_only).mapped("method")
    if config.button_mode(env) == "confirm":
        denied = set(rows.filtered(lambda row: not row.active).mapped("method"))
        names += [name for name in profile.usable_buttons(model) if name not in denied and name not in names]
        names += [
            name for name, found in profile.server_actions(model).items()
            if name not in denied and name not in names and server_action_class(env, model._name, name, found)
        ]
    return names


def _governed(model, name, field):
    """A status moves through the model's own business logic, never a plain write. A form
    statusbar the employee cannot click is refused even with no business action to offer."""
    actions = None
    if field.type == "selection" and name.startswith(tuple(BASELINE["stateLikeFieldPrefixes"])):
        actions = business_actions(model)
    if not actions and field.type in ("selection", "many2one") and config.button_mode(model.env) == "confirm":
        status, clickable, statusbar = profile.status_field(model)
        if status == name and not clickable:
            actions = business_actions(model)
            if not actions and statusbar:
                return "field_not_writable:%s: the status changes only through a business action, " \
                    "and this form offers none" % name
    if actions:
        return "field_not_writable:%s: the status changes only through a business action; use " \
            "odoo.run_business_action with %s" % (name, ", ".join(actions[:12]))
    return None


def status_floor(model, name, field):
    """A clickable status (the employee moves it on the statusbar) is still at least high_write."""
    return (
        field.type in ("selection", "many2one")
        and config.button_mode(model.env) == "confirm"
        and profile.status_field(model)[0] == name
    )


def writable_problem(model, name):
    """Why ``name`` can never be written through the agent, or None."""
    field = model._fields.get(name)
    if field is not None and (problem := _governed(model, name, field)):
        return problem
    if name in BASELINE["refusedFields"]:
        return "field_not_writable:%s" % name
    if field is None:
        return "unknown_field:%s" % name
    # A stored compute with readonly=False (crm.lead.stage_id) keeps what is written;
    # a non-stored one without inverse silently drops it.
    if field.readonly or (field.compute and not field.inverse and not field.store):
        return "field_not_writable:%s" % name
    if not model._has_field_access(field, "write"):
        return "unknown_field:%s" % name
    return None


def _field_class(env, mode, model, name, value, rules):
    problem = writable_problem(model, name)
    if problem:
        raise Refused("OPERATION_REFUSED", problem, problem_gap(model, problem))
    field = model._fields[name]
    risk = "high_write" if status_floor(model, name, field) else "low_write"
    listed = BASELINE["fields"].get(model._name, {}).get(name)
    if listed:
        risk = tighten(risk, listed)
    ruled = rules.get((model._name, name))
    if ruled:
        risk = tighten(risk, ruled)
    forecast = field.type == "monetary" and name in BASELINE["forecastAmountFields"].get(model._name, ())
    money = field.type == "monetary" or (config.button_mode(env) == "confirm" and profile.money_field(name, field))
    financial = _financial_field(name) or (money and not forecast)
    if financial:
        risk = tighten(risk, "financial")
    if field.type in ("one2many", "many2many"):
        return tighten(risk, _commands_class(env, mode, field.comodel_name, name, value, rules))
    if financial or forecast:
        return risk
    if field.type == "many2one":
        return tighten(risk, "high_write") if mode == "write" else risk
    if field.type == "selection" and any(name.startswith(p) for p in BASELINE["stateLikeFieldPrefixes"]):
        return tighten(risk, "high_write")
    if field.type in BASELINE["lowRiskFieldTypes"]:
        return risk
    return tighten(risk, "high_write")


def form_value_ok(env, mode, model, name, value, rules):
    """A value the Odoo form filled in (onchange) is applied only when it is a plain low_write field:
    it never raises the operation's class or reaches a field the agent could not write."""
    field = model._fields[name]
    # Money by any reading (not only in confirm mode): the form never sets an amount for the agent.
    if name == "active" or field.type in ("one2many", "many2many") or profile.money_field(name, field):
        return False
    try:
        return _field_class(env, mode, model, name, value, rules) == "low_write"
    except Refused:
        return False


def _commands_class(env, mode, relation, name, value, rules):
    if not isinstance(value, list):
        raise Refused("OPERATION_REFUSED", "invalid_x2many_value:%s" % name)
    risk = "high_write" if mode == "write" else "low_write"
    for command in value:
        if not isinstance(command, list) or not command or command[0] not in (0, 1, 2, 3, 4, 5, 6):
            raise Refused("OPERATION_REFUSED", "invalid_x2many_value:%s" % name)
        kind = command[0]
        if kind in (0, 1, 2):
            _require_writable_model(env, relation)
        if kind in (2, 3, 5):
            risk = tighten(risk, "destructive")
        elif kind in (4, 6):
            risk = tighten(risk, "high_write")
        else:
            if len(command) != 3 or not isinstance(command[2], dict):
                raise Refused("OPERATION_REFUSED", "invalid_x2many_value:%s" % name)
            child_mode = "create" if kind == 0 else "write"
            risk = tighten(risk, _values_class(env, child_mode, env[relation], command[2], rules))
    return risk


def _values_class(env, mode, model, values, rules):
    risk = "financial" if _financial_model(model._name) else "low_write"
    if model._name in BASELINE["externalCommunicationModels"]:
        risk = tighten(risk, "external_communication")
    for name, value in values.items():
        # Odoo stores bool(value): 0, None and "" archive as surely as False.
        if name == "active" and not value:
            risk = tighten(risk, "destructive")
            continue
        risk = tighten(risk, _field_class(env, mode, model, name, value, rules))
    return risk


EMPTY_SCHEMA = {"type": "object", "properties": {}, "additionalProperties": False}


def button_class(model_name, method, label=""):
    """The class of pressing a form button: at least high_write; its words (method name and
    untranslated label) raise it. A financial model or the method's baseline is a floor that
    also wins a top-rank tie: cancelling an invoice stays financial. Mirrored in classify.ts."""
    words = profile.tokens(method.replace("_", " "), label)
    verb = next(
        (risk for risk in ("destructive", "external_communication", "financial")
         if words & set(BASELINE["buttonVerbs"][risk])),
        "high_write",
    )
    floor = BASELINE["methods"].get(model_name, {}).get(method) or (
        "financial" if _financial_model(model_name) else "high_write"
    )
    return stricter(floor, verb)


def method_contract(env, model_name, method):
    """(risk class, params schema, row or None) of a method the agent may call, or None.
    A listed, active row wins; an archived row denies; otherwise (unless the installation
    keeps to the list) a form button, checked per record by ``button_refusal``."""
    row = env["botify.agent.method"].with_context(active_test=False).search(
        [("model", "=", model_name), ("method", "=", method)], limit=1
    )
    if row and row.active and not row.raise_only:
        baseline = BASELINE["methods"].get(model_name, {}).get(method)
        risk = stricter(row.risk_class, baseline) if baseline else row.risk_class
        if profile.SERVER_ACTION.match(method):
            # A row never reaches an action outside this model's Action menu, nor lowers its floor.
            action_risk = server_action_class(env, model_name, method)
            if action_risk is None:
                return None
            risk = stricter(risk, action_risk)
        return risk, row.schema(), row
    # An archived row denies; a raise-only row lists nothing, it only tightens a button offered anyway.
    if (row and not (row.active and row.raise_only)) or config.button_mode(env) != "confirm" or method in profile.ORM_METHODS:
        return None
    if profile.SERVER_ACTION.match(method):
        risk = server_action_class(env, model_name, method)
        return (raised(env, model_name, method, risk), EMPTY_SCHEMA, None) if risk else None
    button = profile.usable_buttons(env[model_name]).get(method)
    label = button["label"] if button else ""
    return raised(env, model_name, method, button_class(model_name, method, label)), EMPTY_SCHEMA, None


def raised(env, model_name, method, risk):
    """``risk`` tightened by an active raise-only row (Settings -> Botify coverage), never lowered."""
    row = env["botify.agent.method"].search(
        [("model", "=", model_name), ("method", "=", method), ("raise_only", "=", True)], limit=1
    )
    return stricter(risk, row.risk_class) if row else risk


SENDING_STATES = frozenset({"mail_post", "followers", "remove_followers", "sms", "whatsapp", "webhook"})
ACTION_DEPTH = 3


def server_action_class(env, model_name, method, found=None):
    """The class of a server action in this model's Action menu the employee's groups allow,
    or None (not there, or it writes a model the agent may not change)."""
    found = found or profile.server_actions(env[model_name]).get(method)
    floor = found and server_action_floor(env, found["action"])
    if not floor:
        return None
    # What the action does wins a top-rank tie over its words.
    return stricter(floor, button_class(model_name, method, found["label"]))


def server_action_floor(env, action, depth=0):
    """What a server action does, as a floor: sending is external_communication, archiving is
    destructive, writing money is financial, anything else (Python code included) high_write.
    None when it creates or writes on a model the agent may not change."""
    if action.state in SENDING_STATES or depth >= ACTION_DEPTH:
        return "external_communication"  # too deep to read: assume the worst that is not money
    risk = "high_write"
    for child in action.child_ids if action.state == "multi" else ():
        child_risk = server_action_floor(env, child, depth + 1)
        if child_risk is None:
            return None
        risk = stricter(risk, child_risk)
    if action.state == "object_create":
        target = action.crud_model_id.model or ""
        if write_refused(env, target):
            return None
        if _financial_model(target):
            risk = "financial"
    field = action.update_field_id
    if action.state == "object_write" and field:
        if write_refused(env, field.model):
            return None
        if field.name == "active":
            risk = stricter(risk, "destructive")
        elif field.model in env and field.name in env[field.model]._fields and profile.money_field(
            field.name, env[field.model]._fields[field.name]
        ):
            risk = stricter(risk, "financial")
    return risk


def dialog_button_class(env, model_name, method, label=""):
    """A dialog button's class with its model's floor (a mail composer sends, a payment
    register is financial), as ``call_wizard`` classifies it with no values."""
    return stricter(button_class(model_name, method, label), _values_class(env, "create", env[model_name], {}, {}))


def _dialog_class(env, step, rules):
    """One answered dialog: its button's contract and the values written into it."""
    name, button = step["model"], step["button"]
    _require_writable_model(env, name)
    contract = method_contract(env, name, button)
    if not contract:
        raise Refused("METHOD_NOT_ALLOWED", "method_not_allowed:%s.%s" % (name, button), method_gap(env, name, button))
    # The button's visibility is checked on the filled dialog, when it runs.
    return tighten(contract[0], _values_class(env, "create", env[name], step.get("values") or {}, rules))


def method_gap(env, model_name, method):
    """Why ``method_contract`` gave nothing, as a gap."""
    row = env["botify.agent.method"].with_context(active_test=False).search_count(
        [("model", "=", model_name), ("method", "=", method), ("active", "=", False)], limit=1
    )
    if row:
        reason = "method_denied"
    elif method in profile.ORM_METHODS:
        reason = "orm_method"
    else:
        reason = "method_not_listed"
    return errors.gap(model_name, method, reason)


def field_rules(env):
    return {(rule.model, rule.field): rule.risk_class for rule in env["botify.agent.field_rule"].search([])}


def row_class(env, op, model, row, rules):
    """One batch row, classified exactly as its single create or write."""
    _require_writable_model(env, model._name)
    risk = _values_class(env, "create" if op == "create_batch" else "write", model, row["values"], rules)
    if risk == MIXED:
        raise Refused("OPERATION_REFUSED", env._("%s: split it into separate changes", MIXED))
    return risk


def _batch_class(env, operation, model):
    """The strictest kept row; a refused row is left out (it fails alone, at execution).
    Refused only when every row is; an update of more than one record is at least high_write."""
    rules = field_rules(env)
    risk, refused = None, None
    for row in operation["rows"]:
        try:
            risk = tighten(risk or "low_write", row_class(env, operation["op"], model, row, rules))
        except Refused as refusal:
            refused = refused or refusal
    if risk is None:
        raise refused
    if operation["op"] == "write_batch" and len(operation["rows"]) > 1:
        risk = tighten(risk, "high_write")
    if risk == MIXED:
        raise Refused("OPERATION_REFUSED", env._("%s: split it into separate changes", MIXED))
    return risk


def classify(env, operation):
    """The risk class of a (structurally valid) operation for the current user."""
    op = operation["op"]
    if op in READ_OPS:
        return "read"
    _require_writable_model(env, operation["model"])
    model = env[operation["model"]]
    if op in BATCH_OPS:
        return _batch_class(env, operation, model)
    if op == "unlink":
        return "destructive"
    if op in CALL_OPS:
        method = operation["method"]
        contract = method_contract(env, operation["model"], method)
        if not contract:
            raise Refused(
                "METHOD_NOT_ALLOWED", "method_not_allowed:%s.%s" % (operation["model"], method),
                method_gap(env, operation["model"], method),
            )
        risk, schema, row = contract
        problems = params.validate(env, schema, operation.get("kwargs", {}))
        if problems:
            raise Refused("INVALID_ARGUMENTS", "; ".join(problems))
        if (row is None or row.record_arity == "one") and len(operation["ids"]) != 1:
            raise Refused("INVALID_ARGUMENTS", env._("this action takes exactly one record"))
        if row is not None and len(operation["ids"]) > row.max_records:
            raise Refused("INVALID_ARGUMENTS", env._("at most %d records", row.max_records))
        if row is None and not profile.SERVER_ACTION.match(method):
            # Exactly what the employee could press: their groups, on this record, now.
            reason = profile.button_refusal(model, method, model.browse(operation["ids"]))
            if reason:
                raise Refused(
                    "METHOD_NOT_ALLOWED", "method_not_allowed:%s.%s: %s" % (operation["model"], method, reason),
                    errors.gap(operation["model"], method, reason),
                )
        if len(operation["ids"]) > 1:
            risk = stricter(risk, "high_write")
        if op == "call_wizard":
            rules = field_rules(env)
            for step in operation["wizards"]:
                risk = tighten(risk, _dialog_class(env, step, rules))
            if risk == MIXED:
                raise Refused("OPERATION_REFUSED", env._("%s: split it into separate changes", MIXED))
        return risk
    rules = field_rules(env)
    mode = "create" if op == "create" else "write"
    risk = _values_class(env, mode, model, operation["values"], rules)
    if op == "write" and len(operation["ids"]) > 1:
        risk = tighten(risk, "high_write")
    if risk == MIXED:
        raise Refused("OPERATION_REFUSED", env._("%s: split it into separate changes", MIXED))
    return risk
