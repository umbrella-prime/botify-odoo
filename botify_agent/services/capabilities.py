"""A compact planning index built from this employee's Odoo permissions."""

import copy
import hashlib
import json
import re
from functools import cache

from lxml import etree

from odoo.exceptions import AccessError, MissingError, UserError
from odoo.fields import Domain
from odoo.modules.module import get_manifest

from . import classify, config, find, privacy, profile
from .errors import OperationError

PROTOCOL = 3
MANIFEST_BYTES = 6 * 1024
# A search or an app answers with more room than the planning index the prompt carries.
DETAIL_BYTES = 16 * 1024
DETAIL_MODELS = 5
MATCHES = 20
STATUS_VALUES = 10
KEY_FIELDS = (
    "name", "state", "stage_id", "date", "date_order", "date_deadline", "request_date_from",
    "request_date_to", "check_in", "check_out", "start", "stop", "user_id", "user_ids",
    "employee_id", "partner_id", "company_id", "amount_total", "total_amount", "unit_amount",
    "amount_residual", "wage",
)
PERSONAL = (
    "hr.employee.public", "hr.employee", "hr.version", "hr.leave", "hr.leave.allocation",
    "hr.attendance", "hr.expense", "account.analytic.line", "project.task", "mail.activity", "calendar.event",
)
BUTTON_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
DETAIL_FIELDS = 40


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


@cache
def _addon_version():
    return str(get_manifest("botify_agent")["version"])


def manifest_hash(env):
    """Identity and policy inputs shared by the identity route and capabilities.

    Active companies are a separate dimension of the caller's cache key. The
    initial identity request has no browser company selection in its context.
    """
    privacy, managers = config.get_privacy_settings(env)
    denied_models, denied_fields = config.get_read_denials(env)
    return hashlib.sha256(_json({
        "protocol": PROTOCOL,
        "addonVersion": _addon_version(),
        "uid": env.uid,
        "groups": sorted(env.user._get_group_ids()),
        "companies": sorted(env.user.company_ids.ids),
        "lang": env.user.lang,
        "tz": env.user.tz,
        "modules": sorted(env.registry._init_modules),
        "registry": env.registry.registry_sequence,
        "privacy": privacy,
        "managers": managers,
        "denied_models": sorted(denied_models),
        "denied_fields": sorted(denied_fields),
        "write_denied": sorted(config.get_refused_write_models(env)),
        "methods": _method_fingerprint(env),
        "buttonMode": config.button_mode(env),
    })).hexdigest()


def _method_fingerprint(env):
    """Business-action registry rows: a row added, changed or archived changes the hash."""
    methods = env["botify.agent.method"].with_context(active_test=False)
    if not methods.has_access("read"):
        return None
    return [[active, count, str(changed or "")] for active, count, changed in
            methods._read_group([], ["active"], ["__count", "write_date:max"])]


def cached(env, part, *args, shared=False):
    """A memoised manifest part, rebuilt when Odoo clears its caches (access
    rights, rules, menus, groups) or anything in ``manifest_hash`` changes.
    ``shared``: the cached value itself, for a caller that only reads it."""
    key = (manifest_hash(env), env.su, tuple(env.companies.ids), env.lang or "", part, *args)
    value = env["botify.agent.operation"]._botify_capability_part(key)
    return value if shared else copy.deepcopy(value)


def build_part(env, policy, part, *args):
    if part == "menus":
        return _menu_catalog(env, policy)
    if part == "words":
        return _words(env, policy)
    return _model_index(env[args[0]], policy)


def _short(value, maximum=80):
    return " ".join(str(value or "").split())[:maximum]


def _readable(env, policy, name):
    model = env.get(name)
    return bool(
        model is not None and not model._abstract and not model._transient
        and not policy.model_hidden(name) and model.has_access("read")
    )


def _menu_catalog(env, policy):
    """Use Odoo's same menu access check and window-action projection as the web client."""
    menus = env["ir.ui.menu"]
    admitted = menus._visible_menu_ids(debug=False)
    menus = menus.search([("id", "in", sorted(admitted))], order="sequence, id")
    roots = menus.filtered(lambda menu: not menu.parent_id)
    root_ids = set(roots.ids)
    ids = set(menus.ids)
    xmlids = roots._get_menuitems_xmlids()
    app_for_root = {
        root.id: xmlids.get(root.id, "").split(".")[0] or f"menu_{root.id}"
        for root in roots
    }
    apps = {}
    by_app = {}
    forms = {}
    labels = {}
    groups = set(env.user._get_group_ids())
    action_data = {}

    # Walk each app's menu tree in the order the web client shows it, so an app's first model
    # is its main one, not a Configuration model whose sequence happens to be low.
    children = {}
    for menu in menus:
        children.setdefault(menu.parent_id.id, []).append(menu)
    ordered = []
    pending = list(reversed(roots))
    while pending:
        menu = pending.pop()
        ordered.append(menu)
        pending.extend(reversed(children.get(menu.id, [])))

    for menu in ordered:
        root = menu
        while root.parent_id and root.parent_id.id in ids:
            root = root.parent_id
        if root.id not in root_ids:
            continue
        action = menu.action
        if not action:
            continue
        app = app_for_root[root.id]
        if action._name != "ir.actions.act_window":
            # Discuss and other installed client apps also have native visible menus.
            apps.setdefault(app, _short(root.name))
            continue
        if action.id not in action_data:
            try:
                window = action._get_action_dict()
            except (AccessError, MissingError):
                continue
            action_data[action.id] = window
        window = action_data[action.id]
        if window.get("group_ids") and not groups.intersection(window["group_ids"]):
            continue
        name = window.get("res_model")
        if not _readable(env, policy, name):
            continue
        apps.setdefault(app, _short(root.name))
        # In menu order: an app's first model is its main one.
        by_app.setdefault(app, {})[name] = None
        labels.setdefault(name, {})[_short(menu.name)] = None
        for view_id, kind in window.get("views", ()):
            if kind == "form":
                forms.setdefault((app, name), view_id)
                forms.setdefault(name, view_id)
                break
    return apps, {app: list(names) for app, names in by_app.items()}, forms, {
        name: list(found) for name, found in labels.items()
    }


def _rights(model):
    rights = "r"
    if not classify.write_refused(model.env, model._name):
        rights += "".join(
            letter for letter, operation in (("c", "create"), ("w", "write"), ("u", "unlink"))
            if model.has_access(operation)
        )
    return rights.upper()


def _key_fields(model, policy):
    preferred = ()
    if model._name in find.TIME_OFF_MODELS:
        dates = ("request_date_from", "request_date_to") if model._name == "hr.leave" else ("date_from", "date_to")
        preferred = (find.time_off_type_field(model), *dates, "number_of_days", "state", "employee_id")
    elif model._name == "hr.employee.public":
        preferred = privacy.DIRECTORY_FIELDS
    return [
        name for name in dict.fromkeys((model._rec_name, *preferred, *KEY_FIELDS))
        if name in model._fields and policy.visible(model, name)
    ][:8]


def _model_index(model, policy):
    index = {
        "model": model._name,
        "name": _short(model._description or model._name, 60),
        "rights": _rights(model),
        "fields": _key_fields(model, policy),
    }
    if status := _status(model, policy):
        index["status"] = status
    return index


def _status(model, policy):
    """The workflow status and its values in order: selection codes (what a filter uses), or stage names."""
    name, _clickable, _statusbar = profile.status_field(model)
    if not name or not policy.visible(model, name):
        return None
    field = model._fields[name]
    if field.type == "selection":
        values = [_short(value, 40) for value, _label in field._description_selection(model.env) if isinstance(value, str)]
    elif field.type == "many2one":
        stages = model.env[field.comodel_name]
        if policy.model_hidden(stages._name) or not stages.has_access("read"):
            return None
        values = [_short(stage.display_name, 40) for stage in stages.search([], limit=STATUS_VALUES)]
    else:
        return None
    return {"field": name, "values": values[:STATUS_VALUES]} if values else None


def _required(model, policy):
    """Fields a new record needs that Odoo will not fill in itself."""
    names = [
        name for name, field in model._fields.items()
        if field.required and not field.compute and not field.related and policy.visible(model, name)
    ]
    try:
        with model.env.cr.savepoint():
            defaults = model.default_get(names) if names else {}
    except Exception:  # noqa: BLE001 - default_get runs the model's own code; a failure only drops this hint
        defaults = {}
    return [name for name in names if name not in defaults][:10]


def _playbook(model, policy, buttons, status):
    """How this model works, from its own form and fields: statuses, runnable actions, what a create needs."""
    parts = []
    if status:
        parts.append("Status %s: %s" % (status["field"], " -> ".join(str(value) for value in status["values"])))
    runnable = ["%s (%s, %s)" % (b["label"], b["name"], b["riskClass"]) for b in buttons if b["callable"]]
    if runnable:
        parts.append("Actions: " + ", ".join(runnable[:12]))
    if "C" in _rights(model) and (required := _required(model, policy)):
        parts.append("Required to create: " + ", ".join(required))
    return ". ".join(parts)


def _label(model, record_id, policy):
    if not record_id or not _readable(model.env, policy, model._name) or not policy.visible(model, "name"):
        return None
    record = model.search(policy.scoped(model, Domain("id", "=", record_id), ["name"]), limit=1, order="id")
    if record:
        return {"id": record.id, "name": _short(record.name)}
    return None


def _employee(env, policy):
    public = "hr.employee.public"
    if not _readable(env, policy, public):
        return {"name": _short(env.user.name)}
    model = env[public]
    fields = [name for name in ("name", "parent_id", "department_id") if policy.visible(model, name)]
    if not all(policy.visible(model, name) for name in ("user_id", "company_id", "id")):
        return {"name": _short(env.user.name)}
    domain = Domain("user_id", "=", env.uid) & Domain("company_id", "=", env.company.id)
    row = model.search_read(policy.scoped(model, domain, fields), fields or ["id"], limit=1, order="id", load=None)
    if not row:
        return {"name": _short(env.user.name)}
    row = row[0]
    employee = {"id": row["id"], "name": _short(row.get("name") or env.user.name)}
    for field, key in (("parent_id", "manager"), ("department_id", "department")):
        if record_id := row.get(field):
            if info := _label(env[model._fields[field].comodel_name], record_id, policy):
                employee[key] = info
    return employee


def _operators(model, field, policy):
    if not field._description_searchable or field.name == "display_name":
        return []
    try:
        policy.require_fields(model, [field.name], use="filter")
    except OperationError:
        return []
    if field.type == "boolean":
        return ["=", "!="]
    operators = ["=", "!=", "in", "not in"]
    if field.type in ("char", "text"):
        operators += ["ilike", "=ilike"]
    if field.type in ("integer", "float", "monetary", "date", "datetime"):
        operators += [">", ">=", "<", "<="]
    return operators


def _buttons(model, view_id):
    try:
        view = model.get_view(view_id=view_id, view_type="form")
        arch = etree.fromstring(view["arch"].encode(), parser=etree.XMLParser(no_network=True, resolve_entities=False))
    except (AccessError, MissingError, UserError, etree.XMLSyntaxError):
        return []
    # What the agent may run: a listed action, or (unless the installation keeps to the list)
    # a button the employee could press; each is checked again per record when it runs.
    env = model.env
    callable_names = set(classify.business_actions(model)) if not classify.write_refused(env, model._name) else set()
    buttons = {}
    for button in arch.xpath(".//button[@type='object'][not(ancestor::field)]"):
        name = button.get("name", "")
        invisible = button.get("invisible")
        if BUTTON_NAME.fullmatch(name) and invisible not in ("1", "True"):
            entry = {"name": name, "label": _short(button.get("string") or name), "callable": name in callable_names}
            if entry["callable"] and (contract := classify.method_contract(env, model._name, name)):
                entry["riskClass"] = contract[0]
            else:
                entry["callable"] = False
            buttons.setdefault(name, entry)
    shown = [buttons[name] for name in sorted(buttons)[:24]]
    # Server actions in the model's Action menu that the agent may run.
    found = profile.server_actions(model) if callable_names else {}
    for name in sorted(callable_names & found.keys()):
        if contract := classify.method_contract(env, model._name, name):
            shown.append({"name": name, "label": _short(found[name]["label"] or name), "callable": True, "riskClass": contract[0]})
    return shown[:32]


def _button_labels(model, view_id):
    """(name, label) of the form's object buttons, in the env's language."""
    try:
        view = model.get_view(view_id=view_id, view_type="form")
        arch = etree.fromstring(view["arch"].encode(), parser=etree.XMLParser(no_network=True, resolve_entities=False))
    except (AccessError, MissingError, UserError, etree.XMLSyntaxError):
        return []
    return [
        (button.get("name", ""), _short(button.get("string")))
        for button in arch.xpath(".//button[@type='object'][not(ancestor::field)]")
        if BUTTON_NAME.fullmatch(button.get("name", "")) and button.get("string")
    ]


def _details(model, policy, view_id, query):
    fields = {}
    names = list(dict.fromkeys((*_key_fields(model, policy), "id", *sorted(model._fields))))
    if query:
        words = _norm(query).split()
        names.sort(key=lambda name: not all(
            word in _norm(f"{name} {model._fields[name]._description_string(model.env)}") for word in words
        ))
    for name in names:
        if len(fields) == DETAIL_FIELDS:
            break
        if name.startswith("_") or not policy.visible(model, name):
            continue
        field = model._fields[name]
        meta = {
            "type": field.type,
            "label": _short(field._description_string(model.env) or name),
            "operators": _operators(model, field, policy),
        }
        if field.relational:
            meta["relation"] = field.comodel_name
        if field.type == "selection":
            meta["choices"] = [[value, _short(label, 45)] for value, label in field._description_selection(model.env)][:16]
        fields[name] = meta
    index = _model_index(model, policy)
    buttons = _buttons(model, view_id)
    return {
        **index, "fields": fields, "buttons": buttons,
        "playbook": _playbook(model, policy, buttons, index.get("status")),
    }


ARABIC_MARKS = re.compile("[\u064b-\u0652\u0640]")
ARABIC_LETTERS = str.maketrans("أإآةى", "اااهي")


def _norm(text):
    """Case and Arabic spelling variants (hamza forms, taa marbuta, alif maqsura, diacritics) ignored."""
    return ARABIC_MARKS.sub("", str(text or "")).translate(ARABIC_LETTERS).casefold()


WORD_WEIGHT = {"model": 4, "menu": 3, "button": 2, "field": 1}


def _words(env, policy):
    """What an employee may call each model they can open, in this env's language:
    its label, its menus, its form buttons and its fields."""
    _apps, by_app, forms, labels = cached(env, "menus", shared=True)
    names = sorted(set().union(*by_app.values(), PERSONAL))
    words = {}
    for name in names:
        if not _readable(env, policy, name):
            continue
        model = env[name]
        entries = [["model", name, _short(env["ir.model"].sudo()._get(name).name or model._description or name)]]
        entries += [["menu", "", label] for label in labels.get(name, ())]
        entries += [["button", button, label] for button, label in _button_labels(model, forms.get(name))]
        entries += [
            ["field", field, _short(model._fields[field]._description_string(env))]
            for field in sorted(model._fields)
            if not field.startswith("_") and policy.visible(model, field)
        ]
        # shortcut: every visible label of every menu model is kept per user and language;
        # build it per matched model if large databases make the first search slow.
        words[name] = [[*entry, _norm(f"{entry[1]} {entry[2]}")] for entry in entries]
    return words


def _languages(env):
    """The employee's language, English and an installed Arabic: labels match in any of them."""
    installed = [code for code, _name in env["res.lang"].get_installed()]
    arabic = next((code for code in installed if code.startswith("ar")), None)
    return [code for code in dict.fromkeys((env.lang or "en_US", "en_US", arabic)) if code in installed]


def _search(env, query):
    """Models whose label, menus, buttons or fields match every word of the query, best first."""
    terms = _norm(query).split()
    found = {}
    for lang in _languages(env):
        for name, entries in cached(env(context=dict(env.context, lang=lang)), "words", shared=True).items():
            for kind, technical, label, text in entries:
                if all(term in text for term in terms):
                    hit = f"{kind} {technical}: {label}" if technical and kind != "model" else f"{kind}: {label}"
                    hits = found.setdefault(name, {})
                    hits.setdefault(hit, WORD_WEIGHT[kind])
    ranked = sorted(found.items(), key=lambda item: (-max(item[1].values()), -len(item[1]), item[0]))
    return [(name, sorted(hits, key=lambda hit: -hits[hit])[:3]) for name, hits in ranked]


def _fits(result, key, value, limit=MANIFEST_BYTES):
    result[key].append(value)
    if len(_json(result)) <= limit:
        return True
    result[key].pop()
    result["truncated"] = True
    return False


def manifest(env, policy, options):
    apps, by_app, forms, _labels = cached(env, "menus")
    result = {
        "protocol": PROTOCOL,
        "addonVersion": _addon_version(),
        "privacyMode": "strict" if policy.privacy.strict else "follow_odoo",
        "hash": manifest_hash(env),
        "apps": [],
        "models": [],
        "shortcuts": find.available_shortcuts(env, policy),
        "employee": _employee(env, policy),
        "companies": [],
        "lang": env.lang or "",
        "tz": env.user.tz or "",
        "truncated": False,
    }
    if "hr.leave" in env:
        result["timeOffRequestAccess"] = _readable(env, policy, "hr.leave")
    for company in env.companies:
        _fits(result, "companies", {"id": company.id, "name": _short(company.name)})
    app = options.get("app")
    query = _short(options.get("query"), 100)
    if not _norm(query).split():
        query = None  # only marks or tatweel: no search, rather than one that matches everything
    requested = options.get("model")
    # The index leads with each app's main (first menu) model and the personal ones, so a trimmed
    # index keeps them; anything else is found with a search.
    main = {names[0] for names in by_app.values() if names}
    candidates = sorted(
        set().union(*by_app.values(), PERSONAL), key=lambda name: (name not in main and name not in PERSONAL, name),
    )
    if app:
        candidates = list(by_app.get(app, ()))
    if requested:
        if not _readable(env, policy, requested):
            raise OperationError("ACCESS_DENIED", env._("this model is not available to the agent"))
        candidates = [requested] if not app or requested in candidates else []
    hits = None
    if query and not requested:
        hits = {name: found for name, found in _search(env, query) if not app or name in candidates}
        candidates = list(hits)
    terms = _norm(query).split()
    for app_id, name in sorted(apps.items()):
        if (not app or app_id == app) and (requested or all(term in _norm(f"{app_id} {name}") for term in terms)):
            _fits(result, "apps", {"id": app_id, "name": name})
    details = bool(requested or app or query)
    if not details:
        for name in candidates:
            if _readable(env, policy, name) and not _fits(result, "models", cached(env, "model", name)):
                break
        return result
    candidates = [name for name in candidates if _readable(env, policy, name)]
    if hits is not None:
        # Every match by name and why, before any detail takes the room.
        result["matches"] = []
        for name in candidates[:MATCHES]:
            entry = {"model": name, "name": _short(env[name]._description or name, 60), "hits": hits[name]}
            if not _fits(result, "matches", entry, DETAIL_BYTES):
                break
        if len(candidates) > MATCHES:
            result["truncated"] = True
    result["details"] = []
    for name in candidates:
        if len(result["details"]) == DETAIL_MODELS:
            result["truncated"] = True
            break
        view_id = forms.get((app, name)) if app else forms.get(name)
        detail = _details(env[name], policy, view_id, query)
        # A selected model always gets its header and buttons. Trim large
        # field lists before dropping the selected model's entire detail.
        while len(_json({**result, "details": [*result["details"], detail]})) > DETAIL_BYTES and detail["fields"]:
            detail["fields"].popitem()
            result["truncated"] = True
        if not _fits(result, "details", detail, DETAIL_BYTES):
            break
    return result
