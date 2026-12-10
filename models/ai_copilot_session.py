# -*- coding: utf-8 -*-
from odoo import api, fields, models


class AiCopilotSession(models.Model):
    _name = "ai.copilot.session"
    _description = "AI Copilot Conversation Session"
    _order = "write_date desc, id desc"

    name = fields.Char(string="Judul Percakapan", required=True, default="Percakapan Baru")
    user_id = fields.Many2one(
        "res.users",
        string="Pengguna",
        required=True,
        default=lambda self: self.env.user,
        index=True,
        ondelete="cascade",
    )
    context_model = fields.Char(string="Model Terakhir", index=True)
    context_res_id = fields.Integer(string="Record ID Terakhir")
    context_page_title = fields.Char(string="Halaman Terakhir")
    active = fields.Boolean(default=True)
    message_ids = fields.One2many(
        "ai.copilot.message",
        "session_id",
        string="Riwayat Pesan",
    )
    message_count = fields.Integer(
        string="Jumlah Pesan",
        compute="_compute_message_count",
    )

    @api.depends("message_ids")
    def _compute_message_count(self):
        for rec in self:
            rec.message_count = len(rec.message_ids)


class AiCopilotMessage(models.Model):
    _name = "ai.copilot.message"
    _description = "AI Copilot Message"
    _order = "id asc"

    session_id = fields.Many2one(
        "ai.copilot.session",
        string="Sesi",
        required=True,
        index=True,
        ondelete="cascade",
    )
    role = fields.Selection(
        selection=[
            ("user", "User"),
            ("assistant", "AI Copilot"),
            ("system", "System"),
        ],
        string="Peran",
        required=True,
        default="user",
    )
    content = fields.Text(string="Isi Pesan", required=True)
    context_model = fields.Char(string="Konteks Model")
    context_res_id = fields.Integer(string="Konteks Record ID")
    context_page_title = fields.Char(string="Judul Halaman")
    tools_used_json = fields.Text(string="Tools yang Dipanggil (JSON)")
    records_json = fields.Text(string="Referensi Record (JSON)")
    response_mode = fields.Selection(
        selection=[
            ("llm", "LLM"),
            ("fallback", "Local Fallback"),
        ],
        string="Mode Respons",
        default="llm",
    )
    latency_ms = fields.Integer(string="Latensi (ms)", default=0)
    create_date = fields.Datetime(string="Waktu", readonly=True)
