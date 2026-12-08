from odoo import api, fields, models
from odoo.exceptions import UserError

from ..services import classify, config, profile
from ..services.executor import METHOD
from .botify_method import RISK_SELECTION

# shortcut: the screen reads at most this many models' forms, enough for one installation's apps; page it if an install has more.
MAX_MODELS = 300
MAX_GAPS = 200


class BotifyCoverageLine(models.TransientModel):
    """One line of Settings -> Botify coverage: what this installation offers the agent,
    rebuilt each time the screen opens, as the administrator sees it."""

    _name = "botify.coverage.line"
    _description = "Botify coverage line"
    _order = "kind, model, name"

    kind = fields.Selection([
        ("app", "Installed app"),
        ("custom_model", "Custom model"),
        ("button", "Button"),
        ("gap", "Capability gap"),
    ], required=True, readonly=True)
    model = fields.Char(readonly=True)
    name = fields.Char(readonly=True, help="The app, model, button or the button, method or field the agent could not use.")
    label = fields.Char(readonly=True)
    state = fields.Selection([
        ("usable", "Usable"),
        ("listed", "Listed"),
        ("denied", "Denied"),
        ("off", "Off (listed actions only)"),
    ], readonly=True)
    risk_class = fields.Selection(RISK_SELECTION, readonly=True)
    raise_to = fields.Selection(RISK_SELECTION, "Raise to")
    reason = fields.Char(readonly=True)
    count = fields.Integer(readonly=True)
    last_seen = fields.Datetime(readonly=True)

    @api.model
    def action_open(self):
        self._check_admin()
        self.search([("create_uid", "=", self.env.uid)]).unlink()
        self.create(self._apps() + self._custom_models() + self._buttons() + self._gaps())
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Botify coverage"),
            "res_model": self._name,
            "view_mode": "list",
            "domain": [("create_uid", "=", self.env.uid)],
            "context": {"group_by": "kind"},
        }

    def _check_admin(self):
        if not self.env.user.has_group("base.group_system"):
            raise UserError(self.env._("Only an administrator can change what the agent may do."))

    def _apps(self):
        apps = self.env["ir.module.module"].search([("state", "=", "installed"), ("application", "=", True)], order="shortdesc")
        return [{"kind": "app", "name": app.name, "label": app.shortdesc} for app in apps]

    def _custom_models(self):
        return [{"kind": "custom_model", "model": name, "name": name, "label": label} for name, label in self._custom_found().items()]

    def _custom_found(self):
        """Models made in Studio or by a module Odoo S.A. did not write."""
        modules = self.env["ir.module.module"].search([("state", "=", "installed")])
        odoo = set(modules.filtered(lambda module: "Odoo S.A." in (module.author or "")).mapped("name")) | {"botify_agent"}
        found = {}
        for model in self.env["ir.model"].search([("transient", "=", False)], order="model"):
            own = set((model.modules or "").replace(" ", "").split(",")) - {""}
            if model.model in self.env and not self.env[model.model]._abstract and (model.state == "manual" or not own <= odoo):
                found[model.model] = model.name
        return found

    def _models(self):
        """The models the administrator reaches from a menu, plus the custom ones."""
        menus = self.env["ir.ui.menu"].browse(sorted(self.env["ir.ui.menu"]._visible_menu_ids(debug=False)))
        names = {menu.action.res_model for menu in menus if menu.action and menu.action._name == "ir.actions.act_window"}
        custom = sorted(self._custom_found())
        # Custom models first, so a cut never drops them.
        ordered = custom + sorted(names - set(custom))
        return [
            name for name in ordered
            if name in self.env and not self.env[name]._abstract and not self.env[name]._transient
        ][:MAX_MODELS]

    def _buttons(self):
        env = self.env
        mode = config.button_mode(env)
        rows = env["botify.agent.method"].with_context(active_test=False).search([])
        by_key = {(row.model, row.method): row for row in rows}
        lines = {}
        for name in self._models():
            model = env[name]
            offered = {method: button["label"] for method, button in profile.usable_buttons(model).items()}
            offered.update({method: found["label"] for method, found in profile.server_actions(model).items()})
            for method, label in offered.items():
                if METHOD.fullmatch(method):
                    lines[(name, method)] = self._button_line(name, method, label, by_key.get((name, method)), mode)
        for (name, method), row in by_key.items():
            if (name, method) not in lines and name in env:
                lines[(name, method)] = self._button_line(name, method, row.description or "", row, mode)
        return list(lines.values())

    def _button_line(self, model_name, method, label, row, mode):
        line = {"kind": "button", "model": model_name, "name": method, "label": label}
        if row and not row.active:
            return dict(line, state="denied", risk_class=row.risk_class)
        try:
            contract = classify.method_contract(self.env, model_name, method)
        except (classify.Refused, ValueError, KeyError):
            contract = None
        if contract:
            listed = row and not row.raise_only
            return dict(line, state="listed" if listed else "usable", risk_class=contract[0] if contract[0] in classify.RANK else False)
        return dict(line, state="off" if mode != "confirm" else "denied", risk_class=False)

    def _gaps(self):
        groups = self.env["botify.agent.operation"]._read_group(
            [("gap_reason", "!=", False)], ["gap_model", "gap_target", "gap_reason"], ["__count", "create_date:max"],
            order="__count desc", limit=MAX_GAPS,
        )
        return [
            {"kind": "gap", "model": model, "name": target, "reason": reason, "count": count, "last_seen": seen}
            for model, target, reason, count, seen in groups
        ]

    def action_deny(self):
        """Archive the button's row (or add an archived one): the agent may never press it."""
        self._check_admin()
        for line in self:
            line._ensure_button()
            row = line._row()
            if row:
                row.active = False
            else:
                self.env["botify.agent.method"].create({
                    "model": line.model, "method": line.name, "active": False,
                    "risk_class": line.risk_class or "high_write",
                    "description": line.label or line.name,
                })
            line.write({"state": "denied", "raise_to": False})

    def action_raise_risk(self):
        """Class the button at least ``raise_to``. Never lowers it and never lists a button the
        installation does not already offer: a new row is raise-only."""
        self._check_admin()
        for line in self:
            line._ensure_button()
            current = line.risk_class or "high_write"
            if line.state not in ("usable", "listed") or not line.raise_to:
                raise UserError(self.env._("Pick a stricter risk for a button the agent can use."))
            if classify.RANK[line.raise_to] <= classify.RANK[current]:
                raise UserError(self.env._("%(risk)s is not stricter than the button's risk now.", risk=line.raise_to))
            row = line._row()
            if row:
                row.risk_class = line.raise_to
            else:
                self.env["botify.agent.method"].create({
                    "model": line.model, "method": line.name, "raise_only": True,
                    "risk_class": line.raise_to, "description": line.label or line.name,
                })
            line.write({"risk_class": line.raise_to, "raise_to": False})

    def _ensure_button(self):
        if self.kind != "button" or not METHOD.fullmatch(self.name or ""):
            raise UserError(self.env._("Only a button can be denied or given a stricter risk here."))

    def _row(self):
        return self.env["botify.agent.method"].with_context(active_test=False).search(
            [("model", "=", self.model), ("method", "=", self.name)], limit=1
        )
