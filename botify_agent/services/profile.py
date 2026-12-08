"""What a model's own form and fields say about it, read from this database.

- The status field: a statusbar on the form, else a ``state`` selection, else a
  many2one to a sequenced ``*.stage`` model.
- Money fields: monetary, with a currency field, price/discount/account digits,
  a link to ``account.*``, and the field name as a last resort.
- The form's object buttons with their label, groups, conditions and confirm text.

Nothing here grants anything: classify.py and executor.py decide with it.
"""

import ast
import re

from odoo import models
from odoo.exceptions import AccessError, MissingError, UserError
from odoo.tools.safe_eval import datetime, dateutil, safe_eval, time

# Names a button can never reach through the agent: the ORM itself.
ORM_METHODS = frozenset(name for name in dir(models.BaseModel) if not name.startswith("__"))
MONEY_DIGITS = frozenset({"Product Price", "Discount", "Account"})
MONEY_NAME_TOKENS = frozenset({
    "amount", "balance", "budget", "cost", "discount", "fee", "margin", "price", "salary", "subtotal", "tax", "wage",
})
NUMERIC = ("float", "integer", "monetary")
TOKEN = re.compile(r"[a-z]+")
# A server action bound to a model's Action menu, called as a method under this reserved name.
SERVER_ACTION = re.compile(r"^server_action__(\d+)$")


def tokens(*texts):
    return {token for text in texts if text for token in TOKEN.findall(text.lower())}


def _form_arch(model):
    """The combined form arch, groups and conditions kept (``get_view`` strips what the user lacks).
    Read untranslated, so a button's class never depends on the employee's language."""
    try:
        arch, _view = model.with_context(lang=None)._get_view(view_type="form")
    except (AccessError, MissingError, UserError, ValueError):
        return None
    return arch


def form_buttons(model):
    """Object buttons of the model's default form (not those of embedded x2many lists)."""
    arch = _form_arch(model)
    if arch is None:
        return []
    found = []
    for node in arch.iter("button"):
        name = node.get("name") or ""
        if node.get("type") != "object" or not name or any(parent.tag == "field" for parent in node.iterancestors()):
            continue
        chain = (node, *node.iterancestors())
        found.append({
            "name": name,
            "label": node.get("string") or "",
            "groups": [element.get("groups") for element in chain if element.get("groups")],
            "invisible": [element.get("invisible") for element in chain if element.get("invisible") not in (None, "", "0", "False")],
            "confirm": node.get("confirm") or "",
            "context": node.get("context") or "",
        })
    return found


def status_field(model):
    """(name, clickable, statusbar) of the field that is this model's workflow status, or
    (None, False, False); ``statusbar``: the form shows it as one."""
    arch = _form_arch(model)
    if arch is not None:
        for node in arch.iter("field"):
            name = node.get("name")
            if node.get("widget") == "statusbar" and name in model._fields and not any(
                parent.tag == "field" for parent in node.iterancestors()
            ):
                return name, _clickable(node.get("options")), True
    state = model._fields.get("state")
    if state is not None and state.type == "selection":
        return "state", False, False
    for name, field in model._fields.items():
        if field.type == "many2one" and field.comodel_name.endswith(".stage") and "sequence" in model.env[field.comodel_name]._fields:
            return name, False, False
    return None, False, False


def _clickable(options):
    """The statusbar's ``clickable`` option; anything unreadable counts as not clickable (governed)."""
    try:
        value = ast.literal_eval((options or "{}").strip()).get("clickable")
    except (ValueError, SyntaxError, AttributeError):
        return False
    return value not in (None, False, 0, "", "0", "false", "False")


def money_field(name, field):
    """True when the field holds money, by what the database says about it, then by its name."""
    if field.type == "monetary" or (field.type in NUMERIC and getattr(field, "currency_field", None)):
        return True
    if field.type == "float" and isinstance(getattr(field, "_digits", None), str) and field._digits in MONEY_DIGITS:
        return True
    if field.type in ("many2one", "many2many") and (field.comodel_name or "").startswith("account."):
        return True
    return field.type in NUMERIC and bool(tokens(name.replace("_", " ")) & MONEY_NAME_TOKENS)


def _client_value(record, name):
    value = record[name]
    field = record._fields[name]
    if field.type == "many2one":
        return value.id or False
    if field.type in ("one2many", "many2many"):
        return value.ids
    if field.type in ("char", "text", "html", "selection") and not value:
        return False  # the web client sees an empty text as false, not ""
    return value


def evaluate(record, expression):
    """Evaluate a form expression (``invisible``, a button ``context``) for one record, as the
    web client would. Raises ValueError when it uses something only the browser knows (``parent``, ...)."""
    names = {node.id for node in ast.walk(ast.parse(expression.strip(), mode="eval")) if isinstance(node, ast.Name)}
    env = record.env
    known = {
        "context": lambda: dict(env.context), "uid": lambda: env.uid, "id": lambda: record.id,
        "active_id": lambda: record.id, "active_ids": lambda: record.ids, "active_model": lambda: record._name,
        "allowed_company_ids": lambda: env.companies.ids, "current_company_id": lambda: env.company.id,
        # The web client's own evaluation context for dates.
        "time": lambda: time, "datetime": lambda: datetime, "relativedelta": lambda: dateutil.relativedelta.relativedelta,
        "context_today": lambda: datetime.date.today,
        "current_date": lambda: time.strftime("%Y-%m-%d"),
    }
    values = {}
    for name in names:
        if name in known:
            values[name] = known[name]()
        elif name in record._fields:
            values[name] = _client_value(record, name)
        elif name not in ("True", "False", "None"):
            raise ValueError(name)
    return safe_eval(expression, values)


def hidden(record, expression):
    return bool(evaluate(record, expression))


CONDITION_ERRORS = (ValueError, SyntaxError, NameError, TypeError, KeyError, AttributeError,
                    ZeroDivisionError, AccessError, MissingError, UserError)


def button_context(model, method, record):
    """The ``context`` of the first button named ``method`` this employee sees on ``record``
    (what the web client sends when it is pressed): a dict, {} when there is none or no
    such button shows, or None when it cannot be evaluated here."""
    user = model.env.user
    for button in form_buttons(model):
        if button["name"] != method or not all(user.has_groups(spec) for spec in button["groups"]):
            continue
        try:
            if any(hidden(record, condition) for condition in button["invisible"]):
                continue
            if not button["context"].strip():
                return {}
            value = evaluate(record, button["context"])
        except CONDITION_ERRORS:
            return None
        return dict(value) if isinstance(value, dict) else None
    return {}


def button_refusal(model, method, records):
    """Why this employee could not press ``method`` on each of ``records`` in the form, or None.
    Returns a gap reason: orm_method, not_a_button, button_groups, button_condition or button_hidden."""
    if method in ORM_METHODS:
        return "orm_method"
    buttons = [button for button in form_buttons(model) if button["name"] == method]
    if not buttons or not callable(getattr(type(model), method, None)):
        return "not_a_button"
    user = model.env.user
    usable = [button for button in buttons if all(user.has_groups(spec) for spec in button["groups"])]
    if not usable:
        return "button_groups"
    for record in records:
        try:
            shown = any(not any(hidden(record, condition) for condition in button["invisible"]) for button in usable)
        except CONDITION_ERRORS:
            return "button_condition"  # fail closed: a condition we cannot evaluate hides the button
        if not shown:
            return "button_hidden"
    return None


def usable_buttons(model):
    """Buttons this employee's groups allow, one entry per method, ORM methods left out."""
    user = model.env.user
    found = {}
    for button in form_buttons(model):
        name = button["name"]
        if name.startswith("_") or name in ORM_METHODS or not callable(getattr(type(model), name, None)):
            continue
        if all(user.has_groups(spec) for spec in button["groups"]):
            found.setdefault(name, button)
    return found


def server_actions(model):
    """Server actions in this model's Action menu that this employee's groups allow, by their
    reserved method name: {name: {"label", "action"}}. Read untranslated and as superuser
    (employees cannot read ir.actions.server); ``run()`` checks the groups again."""
    actions = model.env["ir.actions.server"].sudo().with_context(lang=None).search([
        ("binding_model_id.model", "=", model._name), ("binding_type", "=", "action"),
        ("model_id.model", "=", model._name),
    ], order="sequence, id")
    mine = model.env.user.all_group_ids
    found = {}
    for action in actions:
        if not action.group_ids or action.group_ids & mine:
            found["server_action__%d" % action.id] = {"label": action.name or "", "action": action}
    return found
