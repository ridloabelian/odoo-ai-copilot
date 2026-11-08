# -*- coding: utf-8 -*-
from odoo import http
from odoo.http import request


class AiCopilotController(http.Controller):

    @http.route("/odoo_ai_copilot/ask", type="jsonrpc", auth="user", methods=["POST"])
    def ask_copilot(self, prompt, session_id=None, page_context=None):
        return request.env["ai.copilot.engine"].ask_copilot(
            prompt=prompt,
            session_id=session_id,
            page_context=page_context,
        )

    @http.route("/odoo_ai_copilot/session", type="jsonrpc", auth="user", methods=["POST"])
    def get_session(self, session_id=None):
        return request.env["ai.copilot.engine"].get_or_create_session(session_id=session_id)
