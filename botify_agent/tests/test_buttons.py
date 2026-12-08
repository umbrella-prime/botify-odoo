"""Button classes agree with packages/connectors/odoo/src/classify.ts (button_vectors.json)."""

import json

from odoo.tests import TransactionCase, tagged
from odoo.tools.misc import file_open

from ..services import classify, profile


@tagged("post_install", "-at_install")
class TestBotifyButtonVectors(TransactionCase):
    def test_python_and_typescript_classify_buttons_alike(self):
        with file_open("botify_agent/tests/button_vectors.json") as vectors:
            cases = json.load(vectors)["cases"]
        self.assertTrue(cases)
        for case in cases:
            with self.subTest(method=case["method"], model=case["model"]):
                self.assertEqual(classify.button_class(case["model"], case["method"], case["label"]), case["riskClass"])

    def test_statusbar_clickable_option_is_parsed_not_searched(self):
        for options, clickable in (
            ("{'clickable': '1'}", True), ("{'clickable': True}", True), ("{'clickable': '0'}", False),
            ("{'clickable': False}", False), ("{}", False), (None, False), ("{broken", False),
        ):
            with self.subTest(options=options):
                self.assertIs(profile._clickable(options), clickable)
