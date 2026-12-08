"""Standard Odoo dialogs answered in one operation (#606 phase 2).

Odoo 17+ has no stock.immediate.transfer: validating a picking with nothing done sets the
quantities itself, so the backorder question is the one inventory dialog left.
"""

from odoo import Command
from odoo.tests import TransactionCase, new_test_user, tagged

from ..services import classify, executor, profile


@tagged("post_install", "-at_install")
class TestBotifyWizards(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        groups = ["base.group_user", "botify_agent.group_botify_user"]
        for group in ("stock.group_stock_user", "account.group_account_invoice", "sales_team.group_sale_salesman"):
            if cls.env.ref(group, raise_if_not_found=False):
                groups.append(group)
        cls.employee = new_test_user(
            cls.env, login="botify_wizard_employee", groups=",".join(groups),
            context={"tracking_disable": True}, company_id=cls.env.company.id,
        )
        cls.partner = cls.env["res.partner"].create({"name": "Dialog Buyer", "email": "buyer@example.com"})

    def run_as_employee(self, model, method, records, *wizards):
        env = self.env(user=self.employee.id, su=False)
        operation = {"op": "call", "model": model, "method": method, "ids": records.ids}
        if wizards:
            operation.update(op="call_wizard", wizards=list(wizards))
        operation = executor.check_operation(env, operation)
        return classify.classify(env, operation), executor.run(env, operation)[0]

    def test_a_partial_receipt_asks_for_a_backorder_and_creates_it(self):
        if "stock.picking" not in self.env:
            self.skipTest("stock is not installed")
        product = self.env["product.product"].create({"name": "Bolt", "type": "consu"})
        receipt_type = self.env["stock.picking.type"].search(
            [("code", "=", "incoming"), ("company_id", "=", self.env.company.id)], limit=1
        )
        picking = self.env["stock.picking"].create({
            "picking_type_id": receipt_type.id, "partner_id": self.partner.id,
            "location_id": self.env.ref("stock.stock_location_suppliers").id,
            "location_dest_id": receipt_type.default_location_dest_id.id,
            "move_ids": [Command.create({
                "product_id": product.id, "product_uom_qty": 2,
                "location_id": self.env.ref("stock.stock_location_suppliers").id,
                "location_dest_id": receipt_type.default_location_dest_id.id,
                **({"name": product.name} if "name" in self.env["stock.move"]._fields else {}),
            })],
        })
        picking.action_confirm()
        picking.move_ids.write({"quantity": 1, "picked": True})
        _risk, answer = self.run_as_employee("stock.picking", "button_validate", picking)
        self.assertIs(answer["completed"], False, answer)
        self.assertEqual(answer["wizard"]["model"], "stock.backorder.confirmation", answer)
        buttons = {button["name"]: button["riskClass"] for button in answer["wizard"]["buttons"]}
        self.assertEqual(buttons["process"], "high_write")
        self.assertEqual(buttons["process_cancel_backorder"], "destructive")
        self.assertNotEqual(picking.state, "done")
        risk, done = self.run_as_employee(
            "stock.picking", "button_validate", picking, {"model": "stock.backorder.confirmation", "button": "process"},
        )
        self.assertEqual(risk, "high_write")
        self.assertTrue(done["completed"], done)
        self.assertEqual(picking.state, "done")
        self.assertEqual(picking.backorder_ids.move_ids.product_uom_qty, 1)

    def test_registering_a_payment_is_financial_and_pays_the_invoice(self):
        if "account.payment.register" not in self.env or not self.env["account.journal"].search(
            [("type", "=", "bank"), ("company_id", "=", self.env.company.id)], limit=1
        ):
            self.skipTest("accounting has no bank journal here")
        invoice = self.env["account.move"].create({
            "move_type": "out_invoice", "partner_id": self.partner.id,
            "invoice_line_ids": [Command.create({"name": "Service", "quantity": 1, "price_unit": 100})],
        })
        invoice.action_post()
        risk, answer = self.run_as_employee("account.move", "action_register_payment", invoice)
        self.assertEqual(risk, "financial")
        self.assertIn("wizard", answer, answer)
        self.assertEqual(answer["wizard"]["model"], "account.payment.register", answer)
        self.assertIn(
            {"action_create_payments": "financial"},
            [{button["name"]: button["riskClass"]} for button in answer["wizard"]["buttons"]],
        )
        risk, done = self.run_as_employee(
            "account.move", "action_register_payment", invoice,
            {"model": "account.payment.register", "button": "action_create_payments"},
        )
        self.assertEqual(risk, "financial")
        self.assertTrue(done["completed"], done)
        self.assertIn(invoice.payment_state, ("paid", "in_payment"))

    def test_the_mail_composer_is_external_communication(self):
        if "sale.order" not in self.env:
            self.skipTest("sale is not installed")
        product = self.env["product.product"].create({"name": "Consulting", "type": "service"})
        order = self.env["sale.order"].create({
            "partner_id": self.partner.id, "user_id": self.employee.id,
            "order_line": [Command.create({"product_id": product.id, "product_uom_qty": 1})],
        })
        risk, answer = self.run_as_employee("sale.order", "action_quotation_send", order)
        self.assertEqual(risk, "external_communication")
        self.assertEqual(answer["wizard"]["model"], "mail.compose.message", answer)
        buttons = {button["name"]: button["riskClass"] for button in answer["wizard"]["buttons"]}
        self.assertEqual(buttons["action_send_mail"], "external_communication")
        risk, _done = self.run_as_employee(
            "sale.order", "action_quotation_send", order,
            {"model": "mail.compose.message", "button": "action_send_mail"},
        )
        self.assertEqual(risk, "external_communication")



    def test_button_contexts_may_use_the_web_clients_date_helpers(self):
        partner = self.env["res.partner"].create({"name": "Dates"})
        evaluated = profile.evaluate(partner, "{'day': context_today().strftime('%Y-%m-%d'), 'next': (datetime.date.today() + relativedelta(days=1)).isoformat(), 'now': current_date}")
        self.assertEqual(evaluated["day"], evaluated["now"])
        self.assertGreater(evaluated["next"], evaluated["day"])
