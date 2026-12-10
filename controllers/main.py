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

    @http.route("/odoo_ai_copilot/session/new", type="jsonrpc", auth="user", methods=["POST"])
    def new_session(self, page_context=None):
        return request.env["ai.copilot.engine"].create_new_session(page_context=page_context)

    @http.route("/odoo_ai_copilot/session/clear", type="jsonrpc", auth="user", methods=["POST"])
    def clear_session(self, session_id):
        return request.env["ai.copilot.engine"].clear_session_messages(session_id=session_id)

    @http.route("/odoo_ai_copilot/session/delete", type="jsonrpc", auth="user", methods=["POST"])
    def delete_session(self, session_id):
        return request.env["ai.copilot.engine"].delete_session(session_id=session_id)

    @http.route("/odoo_ai_copilot/session/rename", type="jsonrpc", auth="user", methods=["POST"])
    def rename_session(self, session_id, new_name):
        return request.env["ai.copilot.engine"].rename_session(
            session_id=session_id,
            new_name=new_name,
        )

    @http.route("/odoo_ai_copilot/config/get", type="jsonrpc", auth="user", methods=["POST"])
    def get_config(self):
        return request.env["ai.copilot.engine"].get_copilot_config()

    @http.route("/odoo_ai_copilot/config/save", type="jsonrpc", auth="user", methods=["POST"])
    def save_config(
        self,
        endpoint=None,
        model_name=None,
        api_key=None,
        max_tool_loops=None,
        timeout=None,
        response_language=None,
        custom_instructions=None,
    ):
        return request.env["ai.copilot.engine"].save_copilot_config(
            endpoint=endpoint,
            model_name=model_name,
            api_key=api_key,
            max_tool_loops=max_tool_loops,
            timeout=timeout,
            response_language=response_language,
            custom_instructions=custom_instructions,
        )

    @http.route("/odoo_ai_copilot/test_connection", type="jsonrpc", auth="user", methods=["POST"])
    def test_connection(self):
        return request.env["ai.copilot.engine"].test_copilot_connection()
