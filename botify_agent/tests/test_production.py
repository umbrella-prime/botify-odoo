"""Reads a manufacturing customer needed (Dukkan Media, 2026-12-06), under the default strict privacy."""

from unittest.mock import patch

from odoo import Command
from odoo.tests import TransactionCase, new_test_user, tagged

from ..services import classify, config, executor
from ..services.errors import OperationError


@tagged("post_install", "-at_install")
class TestBotifyProductionReads(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        groups = ["base.group_user", "botify_agent.group_botify_user"]
        if "mrp.workcenter" in cls.env:
            groups.append("mrp.group_mrp_user")
        cls.worker = new_test_user(
            cls.env, login="botify_production_worker", groups=",".join(groups),
            context={"tracking_disable": True}, company_id=cls.env.company.id,
        )
        cls.partner = cls.env["res.partner"].create({"name": "Steel Buyer"})

    def _execute(self, user, model, op, **arguments):
        env = self.env(user=user.id, su=False)
        operation = executor.check_operation(env, {"op": op, "model": model, **arguments})
        return executor.run(env, operation)[0]

    def _manufacturing(self):
        if "mrp.workorder" not in self.env:
            self.skipTest("mrp is not installed")
        center = self.env["mrp.workcenter"].create({"name": "Rolling Mill"})
        product = self.env["product.product"].create({"name": "Steel Coil", "type": "consu"})
        production = self.env["mrp.production"].create({"product_id": product.id, "product_qty": 2})
        values = {"name": "Roll", "workcenter_id": center.id, "production_id": production.id}
        if "product_uom_id" in self.env["mrp.workorder"]._fields:  # Odoo 19
            values["product_uom_id"] = product.uom_id.id
        order = self.env["mrp.workorder"].create(values)
        return center, order

    def test_workcenters_and_workorders_are_readable(self):
        center, order = self._manufacturing()
        for user in (self.worker, self.env.ref("base.user_admin")):
            with self.subTest(user=user.login):
                centers = self._execute(user, "mrp.workcenter", "search", domain=[["id", "=", center.id]],
                                        fields=["name", "display_name"])
                self.assertEqual(centers["records"][0]["name"], "Rolling Mill")
                orders = self._execute(user, "mrp.workorder", "search", domain=[["id", "=", order.id]],
                                       fields=["name", "workcenter_id", "state"])
                self.assertEqual(list(orders["records"][0]["workcenter_id"]), [center.id, "Rolling Mill"])
                grouped = self._execute(user, "mrp.workorder", "aggregate", domain=[["id", "=", order.id]],
                                        groupby=["workcenter_id"], aggregates=["__count"])
                self.assertEqual(list(grouped["groups"][0]["workcenter_id"]), [center.id, "Rolling Mill"])

    def test_a_workcenter_never_opens_people_resources(self):
        if "hr.employee" not in self.env or "mrp.workcenter" not in self.env:
            self.skipTest("hr and mrp are not both installed")
        peer = new_test_user(self.env, login="botify_production_peer", groups="base.group_user")
        employee = self.env["hr.employee"].create({"name": "Private Peer", "user_id": peer.id})
        center, _ = self._manufacturing()
        people = self._execute(self.worker, "resource.resource", "search",
                               domain=[["id", "in", [employee.resource_id.id, center.resource_id.id]]], fields=["name"])
        self.assertEqual([row["name"] for row in people["records"]], ["Rolling Mill"])

    def test_activities_are_readable_with_their_document_model_as_text(self):
        activity = self.env["mail.activity"].create({
            "res_model_id": self.env["ir.model"]._get_id("res.partner"),
            "res_id": self.partner.id,
            "activity_type_id": self.env.ref("mail.mail_activity_data_todo").id,
            "summary": "Call about the coil order",
            "user_id": self.worker.id,
        })
        found = self._execute(
            self.worker, "mail.activity", "search", domain=[["id", "=", activity.id]],
            fields=["summary", "res_model", "res_id", "res_name", "date_deadline", "user_id", "activity_type_id"],
        )
        row = found["records"][0]
        self.assertEqual(row["res_model"], "res.partner")
        self.assertEqual(row["summary"], "Call about the coil order")
        self.assertEqual(
            self._execute(self.worker, "mail.activity", "count", domain=[["res_model", "=", "res.partner"]])["count"],
            1,
        )
        described = self._execute(self.worker, "mail.activity", "describe_model")["fields"]
        self.assertIn("res_model", described)
        self.assertNotIn("res_model_id", described)

    def test_denials_name_the_requested_field_and_a_reason(self):
        with self.assertRaises(OperationError) as refusal:
            self._execute(self.worker, "res.users", "search", fields=["name", "password"])
        message = str(refusal.exception)
        self.assertIn("res.users.password", message)
        self.assertIn("hidden by this installation", message)
        self.assertEqual(refusal.exception.reason, "FIELD_HIDDEN")

    def test_describe_says_which_fields_are_stored_summable_filterable_and_sortable(self):
        fields = self._execute(self.worker, "res.partner", "describe_model")["fields"]
        self.assertEqual(
            {key: fields["name"][key] for key in ("stored", "aggregatable", "filterable", "sortable")},
            {"stored": True, "aggregatable": False, "filterable": True, "sortable": True},
        )
        self.assertEqual(fields["color"]["aggregatable"], True)
        self.assertEqual(fields["display_name"]["stored"], False)
        self.assertEqual(fields["display_name"]["sortable"], False)
        self.assertEqual(fields["display_name"]["filterable"], True)
        self.assertEqual(fields["country_id"]["sortable"], False)
        for meta in fields.values():
            self.assertTrue(all(isinstance(meta[key], bool) for key in ("stored", "aggregatable", "filterable", "sortable")))

    def test_unknown_fields_suggest_fields_sharing_a_word(self):
        fields = {"weight_t": "Weight (t)", "est_weight": "Estimated", "width": "Width", "name": "Name", "w_ready": "Ready"}
        self.assertEqual(sorted(executor._suggest("weight", fields)[:2]), ["est_weight", "weight_t"])
        self.assertEqual(executor._suggest("nmae", fields)[0], "name")
        for arguments in (
            {"domain": [["country_id.nmae", "=", "x"]]},
            {"order": "nmae desc"},
        ):
            with self.subTest(arguments=arguments), self.assertRaises(OperationError) as refusal:
                self._execute(self.worker, "res.partner", "search", **arguments)
            self.assertIn("Did you mean: name", str(refusal.exception))
        with self.assertRaises(OperationError) as refusal:
            self._execute(self.worker, "res.partner", "aggregate", groupby=["contry_id"], aggregates=["__count"])
        self.assertIn("country_id", str(refusal.exception))

    def test_sorting_by_a_computed_field_says_why(self):
        with self.assertRaises(OperationError) as refusal:
            self._execute(self.worker, "res.partner", "search", order="display_name")
        self.assertEqual(refusal.exception.reason, "NOT_SORTABLE")
        self.assertIn("res.partner.display_name", str(refusal.exception))

    def test_describe_says_where_relations_lead_and_which_cannot_be_followed(self):
        fields = self._execute(self.worker, "res.partner", "describe_model")["fields"]
        self.assertEqual(fields["child_ids"]["inverse"], "parent_id")
        self.assertNotIn("relationReadable", fields["country_id"])
        Country = type(self.env["res.country"])
        has_access = Country.has_access
        with patch.object(Country, "has_access", lambda records, operation: operation != "read" and has_access(records, operation)):
            fields = self._execute(self.worker, "res.partner", "describe_model")["fields"]
        self.assertIs(fields["country_id"]["relationReadable"], False)

    def test_search_totals_cover_every_matched_row(self):
        partners = self.env["res.partner"].create([
            {"name": "Totals %d" % index, "partner_latitude": value} for index, value in enumerate((1.5, 2.25, 3))
        ])
        found = self._execute(self.worker, "res.partner", "search", domain=[["id", "in", partners.ids]],
                              fields=["name", "partner_latitude", "color"], limit=2)
        self.assertEqual(len(found["records"]), 2)
        self.assertTrue(found["truncated"])
        self.assertEqual(found["totals"], {"partner_latitude": 6.75})
        single = self._execute(self.worker, "res.partner", "search", domain=[["id", "=", partners[0].id]],
                               fields=["partner_latitude"])
        self.assertNotIn("totals", single)

    def test_computed_totals_need_every_row(self):
        if "qty_available" not in self.env["product.product"]._fields:
            self.skipTest("stock is not installed")
        products = self.env["product.product"].create([{"name": "Coil %d" % i, "is_storable": True} for i in range(3)])
        domain = [["id", "in", products.ids]]
        complete = self._execute(self.worker, "product.product", "search", domain=domain, fields=["qty_available"])
        self.assertEqual(complete["totals"], {"qty_available": 0})
        page = self._execute(self.worker, "product.product", "search", domain=domain, fields=["qty_available"], limit=2)
        self.assertEqual(page["totalsSkipped"], {"qty_available": "partial"})
        self.assertNotIn("totals", page)

    # -- writes from a handwritten daily report (Dukkan Media, 2026-12-07) -----

    def _confirmed_production(self, quantity=1):
        if "mrp.workorder" not in self.env:
            self.skipTest("mrp is not installed")
        center = self.env["mrp.workcenter"].create({"name": "Cutting Line"})
        product = self.env["product.product"].create({"name": "Steel Sheet", "type": "consu"})
        bom = self.env["mrp.bom"].create({
            "product_tmpl_id": product.product_tmpl_id.id, "product_qty": 1,
            "operation_ids": [Command.create({"name": "Cut", "workcenter_id": center.id})],
        })
        production = self.env["mrp.production"].create({"product_id": product.id, "bom_id": bom.id, "product_qty": quantity})
        production.action_confirm()
        self.assertEqual(len(production.workorder_ids), 1)
        return production

    def _call(self, model, method, ids):
        env = self.env(user=self.worker.id, su=False)
        operation = executor.check_operation(env, {"op": "call", "model": model, "method": method, "ids": ids})
        self.assertEqual(classify.classify(env, operation), "high_write")
        return executor.run(env, operation)[0]

    def test_workorders_start_and_finish_and_the_order_is_produced(self):
        production = self._confirmed_production()
        order = production.workorder_ids
        started = self._call("mrp.workorder", "button_start", order.ids)
        self.assertTrue(started["completed"], started)
        self.assertEqual(order.state, "progress")
        finished = self._call("mrp.workorder", "button_finish", order.ids)
        self.assertTrue(finished["completed"], finished)
        self.assertEqual(order.state, "done")
        done = self._call("mrp.production", "button_mark_done", production.ids)
        self.assertTrue(done["completed"], done)
        self.assertEqual(production.state, "done")

    def test_several_workorders_are_marked_done_in_one_call(self):
        orders = self._confirmed_production().workorder_ids | self._confirmed_production().workorder_ids
        done = self._call("mrp.workorder", "action_mark_as_done", orders.ids)
        self.assertTrue(done["completed"], done)
        self.assertEqual(set(orders.mapped("state")), {"done"})
        described = self._execute(self.worker, "mrp.workorder", "describe_model")
        limits = {method["name"]: method["maxRecords"] for method in described["methods"]}
        self.assertEqual((limits["action_mark_as_done"], limits["button_start"]), (50, 1))

    def test_a_backorder_question_is_reported_and_changes_nothing(self):
        production = self._confirmed_production(quantity=2)
        production.qty_producing = 1
        production.flush_recordset()
        state = production.state
        answer = self._call("mrp.production", "button_mark_done", production.ids)
        self.assertIs(answer["completed"], False, answer)
        self.assertEqual(answer["wizard"]["model"], "mrp.production.backorder")
        self.assertIn("action_backorder", [button["name"] for button in answer["wizard"]["buttons"]])
        self.assertIn("nothing was changed", answer["message"])
        self.assertEqual(answer["ids"], production.ids)
        production.invalidate_recordset()
        self.assertEqual((production.state, production.qty_producing), (state, 1))

    def _call_wizard(self, model, method, ids, *wizards):
        env = self.env(user=self.worker.id, su=False)
        operation = executor.check_operation(
            env, {"op": "call_wizard", "model": model, "method": method, "ids": ids, "wizards": list(wizards)},
        )
        self.assertEqual(classify.classify(env, operation), "high_write")
        return executor.run(env, operation)[0]

    def test_the_backorder_question_is_answered_in_one_operation(self):
        production = self._confirmed_production(quantity=2)
        production.qty_producing = 1
        production.flush_recordset()
        done = self._call_wizard(
            "mrp.production", "button_mark_done", production.ids,
            {"model": "mrp.production.backorder", "button": "action_backorder"},
        )
        self.assertTrue(done["completed"], done)
        self.assertEqual(production.state, "done")
        backorder = self.env["mrp.production"].search([("product_id", "=", production.product_id.id), ("id", "!=", production.id)])
        self.assertEqual(backorder.product_qty, 1)

    def test_a_consumption_warning_is_answered_in_one_operation(self):
        if "consumption" not in self.env["mrp.bom"]._fields:
            self.skipTest("this Odoo has no consumption warning on bills of materials")
        production = self._confirmed_production()
        component = self.env["product.product"].create({"name": "Steel Plate", "type": "consu"})
        production.bom_id.write({
            "consumption": "warning", "bom_line_ids": [Command.create({"product_id": component.id, "product_qty": 1})],
        })
        production.action_cancel()
        production = self.env["mrp.production"].create({
            "product_id": production.product_id.id, "bom_id": production.bom_id.id, "product_qty": 1,
        })
        production.action_confirm()
        production.qty_producing = 1
        production.move_raw_ids.write({"quantity": 3, "picked": True})
        production.flush_recordset()
        answer = self._call("mrp.production", "button_mark_done", production.ids)
        self.assertEqual(answer.get("wizard", {}).get("model"), "mrp.consumption.warning", answer)
        done = self._call_wizard(
            "mrp.production", "button_mark_done", production.ids,
            {"model": "mrp.consumption.warning", "button": "action_confirm"},
        )
        self.assertTrue(done["completed"], done)
        self.assertEqual(production.state, "done")

    def test_a_status_write_names_the_business_actions_instead(self):
        production = self._confirmed_production()
        env = self.env(user=self.worker.id, su=False)
        operation = executor.check_operation(
            env, {"op": "write", "model": "mrp.production", "ids": production.ids, "values": {"state": "done"}},
        )
        with self.assertRaises(classify.Refused) as refusal:
            classify.classify(env, operation)
        self.assertIn("odoo.run_business_action with button_mark_done", str(refusal.exception))
        with self.assertRaises(OperationError) as refusal:
            executor.run(env, operation)
        self.assertEqual(refusal.exception.code, "OPERATION_REFUSED")
        self.assertIn("button_mark_done", str(refusal.exception))
        described = self._execute(self.worker, "mrp.production", "describe_model")
        self.assertTrue(described["fields"]["state"]["readonly"])
        self.assertIn("button_mark_done", [method["name"] for method in described["methods"]])
        # Without registered actions (and keeping to the list) the plain refusal stays.
        self.env.ref("botify_agent.method_mrp_production_button_mark_done").active = False
        config.write_parameter(self.env, "botify_agent.button_mode", "listed_only")
        self.assertEqual(classify.writable_problem(env["mrp.production"], "state"), "field_not_writable:state")

    def test_settings_warn_when_plain_edits_stay_blocked(self):
        settings = self.env["res.config.settings"].new({"botify_allow_high_write": True, "botify_allow_low_write": False})
        warning = settings._onchange_botify_plain_edits()["warning"]
        self.assertIn("plain field edits", warning["message"])
        settings.botify_allow_low_write = True
        self.assertIsNone(settings._onchange_botify_plain_edits())
        # Classes never imply each other.
        self.assertFalse(settings.botify_allow_financial)
