# -*- coding: utf-8 -*-
import json
from unittest.mock import MagicMock, patch

from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestAiCopilotIntegration(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.user_a = cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Copilot User A",
            "login": "copilot_user_a@example.com",
            "email": "copilot_user_a@example.com",
            "group_ids": [(6, 0, [cls.env.ref("base.group_user").id])],
        })
        cls.user_b = cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Copilot User B",
            "login": "copilot_user_b@example.com",
            "email": "copilot_user_b@example.com",
            "group_ids": [(6, 0, [cls.env.ref("base.group_user").id])],
        })
        cls.admin_user = cls.env.ref("base.user_admin")

    def test_01_session_lifecycle_and_user_isolation(self):
        engine_a = self.env["ai.copilot.engine"].with_user(self.user_a)
        engine_b = self.env["ai.copilot.engine"].with_user(self.user_b)

        sess_a = engine_a.create_new_session({"page_title": "Contacts", "model": "res.partner"})
        sess_a_id = sess_a["session_id"]

        renamed = engine_a.rename_session(sess_a_id, "Analisis Partner")
        self.assertEqual(renamed["session_name"], "Analisis Partner")

        # User B must not see or delete User A's session
        sess_b = engine_b.get_or_create_session(sess_a_id)
        self.assertNotEqual(sess_b["session_id"], sess_a_id)

        engine_b.delete_session(sess_a_id)
        self.assertTrue(
            self.env["ai.copilot.session"].sudo().browse(sess_a_id).exists()
        )

        # Cross-user direct ORM read must be blocked by ir.access.csv domain
        with self.assertRaises(AccessError):
            self.env["ai.copilot.session"].with_user(self.user_b).browse(sess_a_id).read(["name"])

        # User A clears and deletes own session
        engine_a.clear_session_messages(sess_a_id)
        engine_a.delete_session(sess_a_id)
        self.assertFalse(
            self.env["ai.copilot.session"].sudo().browse(sess_a_id).exists()
        )

    def test_02_blocked_models_and_sensitive_fields(self):
        engine = self.env["ai.copilot.engine"].with_user(self.admin_user)
        for blocked in ("ir.config_parameter", "res.users.apikeys", "ai.copilot.session"):
            res_schema = engine._tool_get_model_schema(blocked)
            self.assertIn("error", res_schema)
            res_query = engine._tool_query_records(blocked)
            self.assertIn("error", res_query)

        # res.users schema/query must never expose password/totp/oauth sensitive fields
        schema = engine._tool_get_model_schema("res.users")
        field_names = {f["name"] for f in schema.get("fields", [])}
        self.assertNotIn("password", field_names)
        self.assertNotIn("totp_secret", field_names)

        # Sensitive field in explicit query fields or domain must be stripped
        partner_model = self.env["res.partner"]
        self.assertEqual(
            engine._validate_order(partner_model, "id desc; DROP TABLE res_users"),
            "",
        )
        self.assertEqual(
            engine._validate_order(partner_model, "name asc, id desc"),
            "name asc, id desc",
        )
        norm = engine._normalize_domain(
            [["password", "=", "secret"], ["name", "ilike", "Test"], ["name", "badop", "x"]],
            Model=partner_model,
        )
        self.assertEqual(norm, [("name", "ilike", "Test")])

    def test_03_config_security_and_url_validation(self):
        engine_user = self.env["ai.copilot.engine"].with_user(self.user_a)
        with self.assertRaises(AccessError):
            engine_user.save_copilot_config("https://api.openai.com/v1/chat/completions", "gpt-4o-mini")
        with self.assertRaises(AccessError):
            engine_user.test_copilot_connection()

        engine_admin = self.env["ai.copilot.engine"].with_user(self.admin_user)
        with self.assertRaises(UserError):
            engine_admin.save_copilot_config("ftp://invalid.local/v1", "gpt-4o-mini")
        with self.assertRaises(UserError):
            engine_admin.save_copilot_config("not-a-url", "gpt-4o-mini")

        cfg = engine_admin.save_copilot_config(
            "https://api.openai.com/v1/chat/completions",
            "gpt-4o-mini",
            max_tool_loops=5,
            timeout=60,
            response_language="en",
            custom_instructions="Keep answers concise.",
        )
        self.assertEqual(cfg["max_tool_loops"], 5)
        self.assertEqual(cfg["timeout"], 60)
        self.assertEqual(cfg["response_language"], "en")
        self.assertEqual(cfg["custom_instructions"], "Keep answers concise.")

    def test_04_ask_copilot_llm_tool_loop_and_fallback(self):
        engine_admin = self.env["ai.copilot.engine"].with_user(self.admin_user)
        engine_admin.save_copilot_config(
            "https://api.openai.com/v1/chat/completions",
            "gpt-4o-mini",
            api_key="sk-test-1234567890",
        )

        tool_resp = MagicMock()
        tool_resp.status_code = 200
        tool_resp.json.return_value = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "call_1",
                        "type": "function",
                        "function": {
                            "name": "query_records",
                            "arguments": json.dumps({"model_name": "res.partner", "limit": 2}),
                        },
                    }],
                }
            }]
        }
        final_resp = MagicMock()
        final_resp.status_code = 200
        final_resp.json.return_value = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "Berikut daftar partner aktif.",
                }
            }]
        }

        with patch("odoo.addons.odoo_ai_copilot.models.ai_copilot_engine.requests.post", side_effect=[tool_resp, final_resp]):
            res = engine_admin.ask_copilot(
                "Tampilkan 2 partner",
                page_context={"model": "res.partner", "view_type": "list", "page_title": "Contacts"},
            )
        self.assertEqual(res["message"]["response_mode"], "llm")
        self.assertEqual(res["message"]["content"], "Berikut daftar partner aktif.")
        self.assertIn("query_records(res.partner)", res["message"]["tools_used"])

        # Simulate HTTP 500 fallback
        err_resp = MagicMock()
        err_resp.status_code = 500
        err_resp.text = "Internal Server Error"
        with patch("odoo.addons.odoo_ai_copilot.models.ai_copilot_engine.requests.post", return_value=err_resp):
            fb = engine_admin.ask_copilot(
                "Ringkas halaman ini",
                session_id=res["session_id"],
                page_context={"model": "res.partner", "view_type": "list", "page_title": "Contacts"},
            )
        self.assertEqual(fb["message"]["response_mode"], "fallback")
        self.assertIn("HTTP 500", fb["message"]["fallback_reason"])
