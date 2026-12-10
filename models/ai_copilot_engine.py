# -*- coding: utf-8 -*-
import datetime
import json
import logging
import os
import re
import time
from urllib.parse import urlparse

import requests

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError

_logger = logging.getLogger(__name__)

SKIP_FIELD_TYPES = {"binary"}
SKIP_FIELD_NAMES = {
    "__last_update",
    "write_uid",
    "create_uid",
    "message_follower_ids",
    "message_partner_ids",
    "message_ids",
    "website_message_ids",
    "activity_ids",
}

BLOCKED_MODELS = frozenset({
    "ir.config_parameter",
    "res.users.apikeys",
    "res.users.apikeys.description",
    "auth_totp.device",
    "ir.mail_server",
    "fetchmail.server",
    "ir.sessions",
    "payment.provider",
    "payment.token",
    "ai.copilot.session",
    "ai.copilot.message",
    "ir.logging",
    "ir.cron",
})

SENSITIVE_FIELD_PATTERNS = (
    "password",
    "secret",
    "token",
    "api_key",
    "apikey",
    "private_key",
    "credential",
    "oauth_",
    "totp_",
    "salt",
    "hash",
    "pin",
    "access_key",
    "client_secret",
    "webhook_key",
)

ALLOWED_DOMAIN_OPERATORS = frozenset({
    "=",
    "!=",
    ">",
    ">=",
    "<",
    "<=",
    "like",
    "ilike",
    "not like",
    "not ilike",
    "=like",
    "=ilike",
    "in",
    "not in",
    "child_of",
    "parent_of",
    "any",
    "not any",
})

ALLOWED_DATE_GRANULARITIES = frozenset({"year", "quarter", "month", "week", "day"})
ALLOWED_LANGUAGES = frozenset({"auto", "id", "en"})
ORDER_CLAUSE_RE = re.compile(
    r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)(?:\s+(asc|desc))?(?:\s+nulls\s+(first|last))?\s*$",
    re.IGNORECASE,
)


class AiCopilotEngine(models.AbstractModel):
    _name = "ai.copilot.engine"
    _description = "Odoo AI Page Copilot Engine (Context-Aware ORM Tool Agent)"

    # -------------------------------------------------------------------------
    # Security & Configuration Helpers
    # -------------------------------------------------------------------------
    def _get_icp_str(self, ICP, key, default=""):
        getter = getattr(ICP, "get_str", None) or getattr(ICP, "get_param", None)
        if not getter:
            return default
        val = getter(key)
        return val if val not in (None, False, "") else default

    def _set_icp_str(self, ICP, key, value):
        setter = getattr(ICP, "set_str", None) or getattr(ICP, "set_param", None)
        if setter:
            setter(key, value)

    def _is_model_blocked(self, model_name):
        return not model_name or model_name in BLOCKED_MODELS

    def _is_sensitive_field(self, field_name):
        if not field_name or field_name.startswith("_") or field_name in SKIP_FIELD_NAMES:
            return True
        lower_name = field_name.lower()
        return any(pat in lower_name for pat in SENSITIVE_FIELD_PATTERNS)

    def _is_field_accessible(self, fobj):
        if hasattr(fobj, "is_accessible"):
            try:
                return bool(fobj.is_accessible(self.env))
            except Exception:
                return False
        groups = getattr(fobj, "groups", None)
        if not groups:
            return True
        user = self.env.user
        if hasattr(user, "has_groups"):
            try:
                return bool(user.has_groups(groups))
            except Exception:
                return False
        if hasattr(user, "has_group") and isinstance(groups, str):
            raw_groups = [g.strip() for g in groups.split(",") if g.strip()]
            neg_groups = [g[1:].strip() for g in raw_groups if g.startswith("!")]
            pos_groups = [g for g in raw_groups if not g.startswith("!")]
            try:
                if any(user.has_group(g) for g in neg_groups):
                    return False
                if pos_groups:
                    return any(user.has_group(g) for g in pos_groups)
                return True
            except Exception:
                return False
        return True

    def _has_model_read_access(self, Model):
        if hasattr(Model, "has_access"):
            try:
                return bool(Model.has_access("read"))
            except Exception:
                return False
        if hasattr(Model, "check_access_rights"):
            try:
                return bool(Model.check_access_rights("read", raise_exception=False))
            except Exception:
                return False
        return True

    def _validate_endpoint_url(self, endpoint):
        cleaned = (endpoint or "").strip()
        parsed = urlparse(cleaned)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise UserError(
                _("URL endpoint LLM harus menggunakan skema http:// atau https:// dan memiliki host yang valid.")
            )
        return cleaned

    def _validate_order(self, Model, order):
        if not order or not isinstance(order, str):
            return ""
        parts = [p.strip() for p in order.split(",") if p.strip()]
        if not parts:
            return ""
        sanitized = []
        for part in parts:
            match = ORDER_CLAUSE_RE.match(part)
            if not match:
                return ""
            fname, direction, nulls_pos = match.groups()
            if fname not in Model._fields:
                return ""
            fobj = Model._fields[fname]
            if (
                not getattr(fobj, "store", False)
                or self._is_sensitive_field(fname)
                or not self._is_field_accessible(fobj)
            ):
                return ""
            clause = fname
            if direction:
                clause += f" {direction.lower()}"
            if nulls_pos:
                clause += f" nulls {nulls_pos.lower()}"
            sanitized.append(clause)
        return ", ".join(sanitized)

    @api.model
    def _get_llm_settings(self):
        ICP = self.env["ir.config_parameter"].sudo()
        endpoint = (
            self._get_icp_str(ICP, "odoo_ai_copilot.api_endpoint")
            or os.environ.get("ODOO_AI_COPILOT_ENDPOINT")
            or "https://api.openai.com/v1/chat/completions"
        )
        model_name = (
            self._get_icp_str(ICP, "odoo_ai_copilot.model_name")
            or os.environ.get("ODOO_AI_COPILOT_MODEL")
            or "gpt-4o-mini"
        )
        api_key = (
            self._get_icp_str(ICP, "odoo_ai_copilot.api_key")
            or os.environ.get("ODOO_AI_COPILOT_API_KEY")
            or ""
        )
        try:
            max_loops = int(self._get_icp_str(ICP, "odoo_ai_copilot.max_tool_loops", "4") or 4)
        except (ValueError, TypeError):
            max_loops = 4
        try:
            timeout = int(
                self._get_icp_str(ICP, "odoo_ai_copilot.timeout")
                or os.environ.get("ODOO_AI_COPILOT_TIMEOUT")
                or 45
            )
        except (ValueError, TypeError):
            timeout = 45
        lang = (self._get_icp_str(ICP, "odoo_ai_copilot.response_language", "id") or "id").strip().lower()
        if lang not in ALLOWED_LANGUAGES:
            lang = "id"
        custom_instructions = (self._get_icp_str(ICP, "odoo_ai_copilot.custom_instructions", "") or "").strip()[:2000]
        return {
            "endpoint": endpoint.strip(),
            "model": model_name.strip(),
            "api_key": api_key.strip(),
            "max_loops": max(1, min(max_loops, 8)),
            "timeout": max(10, min(timeout, 120)),
            "response_language": lang,
            "custom_instructions": custom_instructions,
        }

    @api.model
    def get_copilot_config(self):
        settings = self._get_llm_settings()
        is_admin = self.env.user.has_group("base.group_system")
        masked_key = ""
        if settings["api_key"]:
            key = settings["api_key"]
            masked_key = f"{key[:6]}...{key[-4:]}" if len(key) > 12 else "********"
        return {
            "endpoint": settings["endpoint"],
            "model": settings["model"],
            "has_api_key": bool(settings["api_key"]),
            "masked_api_key": masked_key,
            "is_admin": is_admin,
            "max_tool_loops": settings["max_loops"],
            "timeout": settings["timeout"],
            "response_language": settings["response_language"],
            "custom_instructions": settings["custom_instructions"],
        }

    @api.model
    def save_copilot_config(
        self,
        endpoint,
        model_name,
        api_key=None,
        max_tool_loops=None,
        timeout=None,
        response_language=None,
        custom_instructions=None,
    ):
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(_("Hanya Administrator yang dapat mengubah konfigurasi AI Copilot."))
        ICP = self.env["ir.config_parameter"].sudo()
        if endpoint:
            cleaned_endpoint = self._validate_endpoint_url(endpoint)
            self._set_icp_str(ICP, "odoo_ai_copilot.api_endpoint", cleaned_endpoint)
        if model_name:
            self._set_icp_str(ICP, "odoo_ai_copilot.model_name", model_name.strip())
        if api_key is not None and api_key.strip() != "":
            self._set_icp_str(ICP, "odoo_ai_copilot.api_key", api_key.strip())
        if max_tool_loops is not None:
            try:
                loops = max(1, min(int(max_tool_loops), 8))
                self._set_icp_str(ICP, "odoo_ai_copilot.max_tool_loops", str(loops))
            except (ValueError, TypeError):
                pass
        if timeout is not None:
            try:
                t_val = max(10, min(int(timeout), 120))
                self._set_icp_str(ICP, "odoo_ai_copilot.timeout", str(t_val))
            except (ValueError, TypeError):
                pass
        if response_language is not None:
            lang = str(response_language).strip().lower()
            if lang in ALLOWED_LANGUAGES:
                self._set_icp_str(ICP, "odoo_ai_copilot.response_language", lang)
        if custom_instructions is not None:
            self._set_icp_str(
                ICP,
                "odoo_ai_copilot.custom_instructions",
                str(custom_instructions).strip()[:2000],
            )
        return self.get_copilot_config()

    @api.model
    def test_copilot_connection(self):
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(_("Hanya Administrator yang dapat menguji koneksi AI Copilot."))
        settings = self._get_llm_settings()
        if not settings["api_key"]:
            return {
                "ok": False,
                "status_code": 0,
                "latency_ms": 0,
                "model": settings["model"],
                "message": _("API Key belum dikonfigurasi."),
            }
        try:
            endpoint = self._validate_endpoint_url(settings["endpoint"])
        except UserError as exc:
            return {
                "ok": False,
                "status_code": 0,
                "latency_ms": 0,
                "model": settings["model"],
                "message": str(exc),
            }

        started_at = time.monotonic()
        try:
            resp = requests.post(
                endpoint,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {settings['api_key']}",
                },
                json={
                    "model": settings["model"],
                    "stream": False,
                    "max_tokens": 16,
                    "messages": [{"role": "user", "content": "Reply with OK."}],
                },
                timeout=min(settings["timeout"], 15),
            )
            latency_ms = int((time.monotonic() - started_at) * 1000)
            if resp.status_code != 200:
                return {
                    "ok": False,
                    "status_code": resp.status_code,
                    "latency_ms": latency_ms,
                    "model": settings["model"],
                    "message": f"HTTP {resp.status_code}: {resp.text[:160]}",
                }
            parsed = self._parse_llm_response(resp)
            if not parsed or not (parsed.get("choices") or []):
                return {
                    "ok": False,
                    "status_code": resp.status_code,
                    "latency_ms": latency_ms,
                    "model": settings["model"],
                    "message": _("Respons endpoint tidak sesuai format OpenAI chat completions."),
                }
            return {
                "ok": True,
                "status_code": resp.status_code,
                "latency_ms": latency_ms,
                "model": settings["model"],
                "message": _("Koneksi berhasil (%s ms).") % latency_ms,
            }
        except requests.exceptions.Timeout:
            return {
                "ok": False,
                "status_code": 0,
                "latency_ms": int((time.monotonic() - started_at) * 1000),
                "model": settings["model"],
                "message": _("Timeout saat menghubungi endpoint LLM."),
            }
        except Exception as exc:
            return {
                "ok": False,
                "status_code": 0,
                "latency_ms": int((time.monotonic() - started_at) * 1000),
                "model": settings["model"],
                "message": str(exc)[:200],
            }

    @api.model
    def get_installed_capabilities(self):
        return {
            "has_zakat_waqf": "zakat.donation" in self.env or "waqf.pledge" in self.env,
            "has_second_brain": "second.brain.document" in self.env,
            "has_knowledge": "knowledge.article" in self.env,
            "has_sale": "sale.order" in self.env,
            "has_purchase": "purchase.order" in self.env,
            "has_crm": "crm.lead" in self.env,
            "has_stock": "stock.picking" in self.env,
            "has_account": "account.move" in self.env,
            "has_project": "project.task" in self.env,
            "has_hr": "hr.employee" in self.env,
        }

    # -------------------------------------------------------------------------
    # Session & History Management
    # -------------------------------------------------------------------------
    def _serialize_recent_sessions(self, Session):
        rows = Session.search_read(
            [("user_id", "=", self.env.user.id)],
            ["id", "name", "context_page_title", "write_date", "message_count"],
            limit=15,
        )
        for row in rows:
            wd = row.get("write_date")
            if isinstance(wd, (datetime.date, datetime.datetime)):
                row["write_date"] = fields.Datetime.to_string(wd)
            elif not wd:
                row["write_date"] = ""
        return rows

    @api.model
    def get_or_create_session(self, session_id=None):
        Session = self.env["ai.copilot.session"]
        session = False
        if session_id:
            session = Session.search(
                [("id", "=", int(session_id)), ("user_id", "=", self.env.user.id)],
                limit=1,
            )
        if not session:
            session = Session.search([("user_id", "=", self.env.user.id)], limit=1)
        if not session:
            session = Session.create({
                "name": "Sesi AI Copilot",
                "user_id": self.env.user.id,
            })

        messages = []
        for msg in session.message_ids[-30:]:
            messages.append({
                "id": msg.id,
                "role": msg.role,
                "content": msg.content,
                "context_model": msg.context_model or "",
                "context_res_id": msg.context_res_id or False,
                "context_page_title": msg.context_page_title or "",
                "tools_used": json.loads(msg.tools_used_json or "[]"),
                "records": json.loads(msg.records_json or "[]"),
                "response_mode": getattr(msg, "response_mode", False) or "llm",
                "latency_ms": getattr(msg, "latency_ms", 0) or 0,
                "create_date": fields.Datetime.to_string(msg.create_date) if msg.create_date else "",
            })

        return {
            "session_id": session.id,
            "session_name": session.name,
            "messages": messages,
            "recent_sessions": self._serialize_recent_sessions(Session),
            "config": self.get_copilot_config(),
            "capabilities": self.get_installed_capabilities(),
        }

    @api.model
    def create_new_session(self, page_context=None):
        page_context = page_context or {}
        title = page_context.get("page_title") or "Percakapan Baru"
        session = self.env["ai.copilot.session"].create({
            "name": f"Chat: {title[:40]}",
            "user_id": self.env.user.id,
            "context_model": page_context.get("model") or False,
            "context_res_id": page_context.get("res_id") or False,
            "context_page_title": title,
        })
        return self.get_or_create_session(session.id)

    @api.model
    def clear_session_messages(self, session_id):
        session = self.env["ai.copilot.session"].search(
            [("id", "=", int(session_id)), ("user_id", "=", self.env.user.id)],
            limit=1,
        )
        if session:
            session.message_ids.unlink()
        return self.get_or_create_session(session.id if session else None)

    @api.model
    def delete_session(self, session_id):
        if session_id:
            session = self.env["ai.copilot.session"].search(
                [("id", "=", int(session_id)), ("user_id", "=", self.env.user.id)],
                limit=1,
            )
            if session:
                session.unlink()
        return self.get_or_create_session(None)

    @api.model
    def rename_session(self, session_id, new_name):
        cleaned = (new_name or "").strip()[:80]
        session = False
        if session_id:
            session = self.env["ai.copilot.session"].search(
                [("id", "=", int(session_id)), ("user_id", "=", self.env.user.id)],
                limit=1,
            )
            if session and cleaned:
                session.name = cleaned
        return self.get_or_create_session(session.id if session else None)

    # -------------------------------------------------------------------------
    # Safe Serialization & ORM Helpers
    # -------------------------------------------------------------------------
    def _serialize_value(self, val):
        if val is None or val is False:
            return None
        if isinstance(val, (datetime.date, datetime.datetime)):
            return val.isoformat()
        if hasattr(val, "id") and hasattr(val, "display_name") and not isinstance(val, (dict, list, tuple)):
            return {"id": val.id, "name": val.display_name}
        if isinstance(val, (tuple, list)):
            if len(val) == 2 and isinstance(val[0], int) and isinstance(val[1], str):
                return {"id": val[0], "name": val[1]}
            return [self._serialize_value(v) for v in val[:20]]
        if isinstance(val, bytes):
            return "<binary>"
        return val

    def _clean_html(self, raw_html):
        if not raw_html or not isinstance(raw_html, str):
            return ""
        text = re.sub(r"<[^>]+>", " ", raw_html)
        return re.sub(r"\s+", " ", text).strip()

    # -------------------------------------------------------------------------
    # Automatic Page Context Snapshot
    # -------------------------------------------------------------------------
    def _build_page_context_snapshot(self, page_context):
        if not page_context or not isinstance(page_context, dict):
            return {"status": "no_page_context"}

        model_name = page_context.get("model")
        res_id = page_context.get("res_id")
        view_type = page_context.get("view_type") or "unknown"
        page_title = page_context.get("page_title") or ""
        domain = page_context.get("domain") or []

        snapshot = {
            "page_title": page_title,
            "view_type": view_type,
            "url_path": page_context.get("url_path") or "",
            "active_model": model_name or None,
            "active_res_id": res_id or None,
        }

        if not model_name or model_name not in self.env:
            return snapshot

        if self._is_model_blocked(model_name):
            snapshot["snapshot_note"] = "Model dibatasi demi keamanan."
            return snapshot

        Model = self.env[model_name]
        snapshot["model_description"] = Model._description

        if not self._has_model_read_access(Model):
            snapshot["snapshot_note"] = "Akses baca ke model tidak tersedia untuk pengguna saat ini."
            return snapshot

        try:
            # Case 1: User is looking at a specific record (Form View)
            if res_id and isinstance(res_id, int) and res_id > 0:
                detail = self._tool_get_record_detail(model_name, res_id)
                snapshot["active_record_data"] = detail
            else:
                # Case 2: User is on a List / Kanban / Pivot / Dashboard view of a model
                safe_domain = self._normalize_domain(domain, Model=Model)
                try:
                    total_count = Model.search_count(safe_domain)
                except Exception:
                    safe_domain = []
                    total_count = Model.search_count([])

                snapshot["total_records_in_view"] = total_count
                # Fast SQL aggregation on primary numeric field if present
                for cand in (
                    "amount",
                    "amount_total",
                    "amount_untaxed",
                    "expected_revenue",
                    "pledged_amount",
                    "acquisition_value",
                    "current_value",
                ):
                    fobj = Model._fields.get(cand)
                    if (
                        fobj is not None
                        and fobj.type in ("monetary", "float", "integer")
                        and getattr(fobj, "store", False)
                        and not self._is_sensitive_field(cand)
                        and self._is_field_accessible(fobj)
                    ):
                        try:
                            agg_rows = Model._read_group(safe_domain, [], [f"{cand}:sum"])
                            if agg_rows:
                                snapshot["primary_measure"] = {
                                    "field": cand,
                                    "total_sum": float(agg_rows[0][0] or 0.0),
                                }
                        except Exception:
                            pass
                        break
                readable_fields = self._get_important_fields(Model, max_fields=8)
                sample_records = Model.search_read(safe_domain, readable_fields, limit=5)
                snapshot["sample_records_on_page"] = [
                    {k: self._serialize_value(v) for k, v in rec.items()}
                    for rec in sample_records
                ]
        except Exception as exc:
            _logger.debug("Gagal mengambil snapshot halaman %s: %s", model_name, exc)
            snapshot["snapshot_note"] = str(exc)

        return snapshot

    def _get_important_fields(self, Model, max_fields=10):
        priority_names = [
            "name", "display_name", "ref", "code", "date", "order_date", "date_order",
            "donation_date", "pledge_date", "invoice_date", "partner_id", "muzakki_id",
            "wakif_id", "mustahik_id", "beneficiary_id", "program_id", "user_id",
            "team_id", "product_id", "currency_id", "amount", "amount_total",
            "amount_untaxed", "expected_revenue", "pledged_amount", "acquisition_value",
            "current_value", "state", "status", "stage_id", "fund_type",
            "waqf_type", "doc_type", "folder", "company_id",
        ]
        available = []
        for fname in priority_names:
            if fname in Model._fields:
                fobj = Model._fields[fname]
                if (
                    fobj.type not in SKIP_FIELD_TYPES
                    and not self._is_sensitive_field(fname)
                    and self._is_field_accessible(fobj)
                ):
                    available.append(fname)
            if len(available) >= max_fields:
                break

        if len(available) < max_fields:
            for fname, fobj in Model._fields.items():
                if (
                    fname not in available
                    and not self._is_sensitive_field(fname)
                    and self._is_field_accessible(fobj)
                    and fobj.type in ("char", "selection", "many2one", "monetary", "float", "integer", "date")
                    and getattr(fobj, "store", False)
                ):
                    available.append(fname)
                    if len(available) >= max_fields:
                        break
        return available or ["display_name"]

    # -------------------------------------------------------------------------
    # ORM Tool Implementations (Called by the AI Agent)
    # -------------------------------------------------------------------------
    def _get_openai_tools_schema(self):
        return [
            {
                "type": "function",
                "function": {
                    "name": "list_installed_models",
                    "description": (
                        "Cari daftar model/tabel database Odoo yang terinstal berdasarkan kata kunci "
                        "(contoh: 'sale', 'purchase', 'crm', 'account', 'stock', 'project', 'hr', "
                        "'partner', 'zakat', 'waqf', 'lks', 'gper', 'knowledge', 'second.brain')."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "search_keyword": {
                                "type": "string",
                                "description": "Kata kunci nama model atau deskripsi (kosongkan untuk melihat model populer).",
                            }
                        },
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_model_schema",
                    "description": (
                        "Lihat daftar field/kolom beserta tipe datanya pada suatu model Odoo sebelum melakukan query/agregasi."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "model_name": {
                                "type": "string",
                                "description": "Nama teknis model Odoo, misal 'sale.order', 'account.move', 'res.partner', 'zakat.donation', 'waqf.asset'.",
                            }
                        },
                        "required": ["model_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "query_records",
                    "description": (
                        "Cari dan baca data record dari model Odoo mana pun menggunakan filter domain Odoo."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "model_name": {
                                "type": "string",
                                "description": "Nama teknis model Odoo (contoh: 'sale.order', 'account.move', 'res.partner', 'zakat.donation', 'waqf.asset').",
                            },
                            "domain": {
                                "type": "array",
                                "description": "Filter domain Odoo berupa array kondisi, contoh: [[\"state\", \"=\", \"posted\"]]. Kosongkan [] jika ingin semua data.",
                                "items": {},
                            },
                            "fields": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "Daftar nama field yang ingin diambil. Jika kosong, field penting dipilih otomatis.",
                            },
                            "order": {
                                "type": "string",
                                "description": "Urutan pengurutan data, contoh: 'id desc' atau 'amount_total desc'.",
                            },
                            "limit": {
                                "type": "integer",
                                "description": "Jumlah maksimum baris (default 10, maksimal 25).",
                            },
                        },
                        "required": ["model_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "aggregate_records",
                    "description": (
                        "Hitung statistik agregasi (total/SUM, rata-rata/AVG, min, max, jumlah baris/COUNT) "
                        "dari suatu model Odoo, opsional dikelompokkan (group by) berdasarkan field atau granularitas tanggal (misal 'date:month')."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "model_name": {
                                "type": "string",
                                "description": "Nama teknis model Odoo.",
                            },
                            "domain": {
                                "type": "array",
                                "description": "Filter domain Odoo, contoh: [[\"state\", \"=\", \"posted\"]].",
                                "items": {},
                            },
                            "measure_field": {
                                "type": "string",
                                "description": "Nama field angka/nominal yang ingin dijumlahkan (contoh: 'amount_total', 'amount', 'expected_revenue', 'acquisition_value').",
                            },
                            "groupby_field": {
                                "type": "string",
                                "description": "Opsional: nama field pengelompokan (contoh: 'state', 'partner_id', 'company_id', atau 'date:month', 'create_date:year').",
                            },
                        },
                        "required": ["model_name"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_record_detail",
                    "description": "Baca seluruh detail field penting (termasuk ringkasan relasi one2many/many2many) dari satu record spesifik.",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "model_name": {
                                "type": "string",
                                "description": "Nama teknis model Odoo.",
                            },
                            "res_id": {
                                "type": "integer",
                                "description": "ID record yang ingin dibaca.",
                            },
                        },
                        "required": ["model_name", "res_id"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "search_knowledge_base",
                    "description": (
                        "Cari dokumen SOP, artikel knowledge, pedoman, Fikih, Legalitas, atau catatan di Knowledge Base "
                        "(Odoo Knowledge `knowledge.article` maupun Second Brain `second.brain.document`) berdasarkan kata kunci."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Kata kunci pencarian dokumen/SOP/artikel.",
                            },
                            "limit": {
                                "type": "integer",
                                "description": "Jumlah dokumen maksimum yang dikembalikan (default 5).",
                            },
                        },
                        "required": ["query"],
                    },
                },
            },
            {
                "type": "function",
                "function": {
                    "name": "get_erp_quick_summary",
                    "description": (
                        "Ambil ringkasan eksekutif cepat seluruh modul utama yang terinstal di database Odoo saat ini "
                        "(Sales, Purchase, CRM, Akuntansi, Inventory, Project, HR, serta Zakat/Wakaf/LKS/GPER/Knowledge jika terinstal)."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {},
                    },
                },
            },
        ]

    def _execute_tool(self, tool_name, args, referenced_records):
        try:
            if tool_name == "list_installed_models":
                return self._tool_list_installed_models(args.get("search_keyword", ""))
            elif tool_name == "get_model_schema":
                return self._tool_get_model_schema(args.get("model_name", ""))
            elif tool_name == "query_records":
                return self._tool_query_records(
                    model_name=args.get("model_name", ""),
                    domain=args.get("domain") or [],
                    fields_list=args.get("fields") or [],
                    order=args.get("order") or "",
                    limit=args.get("limit") or 10,
                    referenced_records=referenced_records,
                )
            elif tool_name == "aggregate_records":
                return self._tool_aggregate_records(
                    model_name=args.get("model_name", ""),
                    domain=args.get("domain") or [],
                    measure_field=args.get("measure_field") or "",
                    groupby_field=args.get("groupby_field") or "",
                )
            elif tool_name == "get_record_detail":
                return self._tool_get_record_detail(
                    model_name=args.get("model_name", ""),
                    res_id=args.get("res_id"),
                    referenced_records=referenced_records,
                )
            elif tool_name == "search_knowledge_base":
                return self._tool_search_knowledge_base(
                    query=args.get("query", ""),
                    limit=args.get("limit") or 5,
                    referenced_records=referenced_records,
                )
            elif tool_name == "get_erp_quick_summary":
                return self._tool_get_erp_quick_summary()
            else:
                return {"error": f"Tool '{tool_name}' tidak dikenali."}
        except Exception as exc:
            _logger.warning("Eksekusi tool %s gagal: %s", tool_name, exc)
            return {"error": str(exc)}

    def _tool_list_installed_models(self, search_keyword=""):
        IrModel = self.env["ir.model"].sudo()
        domain = [("transient", "=", False)]
        if search_keyword:
            kw = search_keyword.strip()
            domain.append("|")
            domain.append(("model", "ilike", kw))
            domain.append(("name", "ilike", kw))
        models_data = IrModel.search_read(domain, ["model", "name"], limit=60, order="model asc")
        result = []
        for m in models_data:
            mname = m["model"]
            if self._is_model_blocked(mname):
                continue
            if mname in self.env:
                Model = self.env[mname]
                if not self._has_model_read_access(Model):
                    continue
                try:
                    cnt = Model.search_count([])
                    result.append({
                        "model": mname,
                        "name": m["name"],
                        "record_count": cnt,
                    })
                except Exception:
                    continue
        return {"models": result[:25]}

    def _tool_get_model_schema(self, model_name):
        if not model_name:
            return {"error": "Parameter model_name wajib diisi."}
        if self._is_model_blocked(model_name):
            return {"error": f"Akses ke model '{model_name}' dibatasi demi keamanan."}
        if model_name not in self.env:
            return {"error": f"Model '{model_name}' tidak ditemukan di environment Odoo."}
        Model = self.env[model_name]
        if not self._has_model_read_access(Model):
            return {"error": f"Anda tidak memiliki izin baca pada model '{model_name}'."}
        fields_info = []
        for fname, fobj in Model._fields.items():
            if (
                self._is_sensitive_field(fname)
                or fobj.type in SKIP_FIELD_TYPES
                or not self._is_field_accessible(fobj)
            ):
                continue
            info = {
                "name": fname,
                "label": fobj.string,
                "type": fobj.type,
                "stored": bool(getattr(fobj, "store", False)),
            }
            if fobj.type in ("many2one", "one2many", "many2many"):
                info["relation"] = fobj.comodel_name
            elif fobj.type == "selection":
                try:
                    sel = fobj._description_selection(self.env)
                    info["selection"] = sel[:15]
                except Exception:
                    pass
            fields_info.append(info)
        return {
            "model": model_name,
            "description": Model._description,
            "total_records": Model.search_count([]),
            "fields": fields_info[:60],
        }

    def _normalize_domain(self, raw_domain, Model=None):
        if not raw_domain:
            return []
        if isinstance(raw_domain, str):
            try:
                raw_domain = json.loads(raw_domain)
            except Exception:
                return []
        if not isinstance(raw_domain, list):
            return []

        tokens = []
        for item in raw_domain:
            if isinstance(item, str) and item in ("&", "|", "!"):
                tokens.append(item)
            elif isinstance(item, (list, tuple)) and len(item) == 3:
                field_path, operator, value = item
                if not isinstance(field_path, str) or not field_path.strip():
                    continue
                cleaned_path = field_path.strip()
                segments = [seg.strip() for seg in cleaned_path.split(".")]
                if any(not seg or self._is_sensitive_field(seg) for seg in segments):
                    continue
                if Model is not None:
                    root_field = segments[0]
                    if root_field not in Model._fields:
                        continue
                    if not self._is_field_accessible(Model._fields[root_field]):
                        continue
                if not isinstance(operator, str):
                    continue
                op_lower = operator.strip().lower()
                if op_lower not in ALLOWED_DOMAIN_OPERATORS:
                    continue
                tokens.append((cleaned_path, op_lower, value))

        # Validate Polish-notation prefix arity so dropped/malformed tokens never crash Odoo ORM
        def _consume(idx):
            if idx >= len(tokens):
                return None, idx
            tok = tokens[idx]
            if tok == "!":
                sub, next_idx = _consume(idx + 1)
                if sub is None:
                    return None, next_idx
                return ["!"] + sub, next_idx
            if tok in ("&", "|"):
                left, next_idx = _consume(idx + 1)
                if left is None:
                    return None, next_idx
                right, end_idx = _consume(next_idx)
                if right is None:
                    return left, end_idx
                return [tok] + left + right, end_idx
            return [tok], idx + 1

        normalized = []
        cursor = 0
        while cursor < len(tokens):
            expr, cursor = _consume(cursor)
            if expr:
                normalized.extend(expr)
        return normalized

    def _tool_query_records(self, model_name, domain=None, fields_list=None, order="", limit=10, referenced_records=None):
        if not model_name:
            return {"error": "Parameter model_name wajib diisi."}
        if self._is_model_blocked(model_name):
            return {"error": f"Akses ke model '{model_name}' dibatasi demi keamanan."}
        if model_name not in self.env:
            return {"error": f"Model '{model_name}' tidak ditemukan."}
        Model = self.env[model_name]
        if not self._has_model_read_access(Model):
            return {"error": f"Anda tidak memiliki izin baca pada model '{model_name}'."}

        safe_domain = self._normalize_domain(domain, Model=Model)
        try:
            limit = max(1, min(int(limit or 10), 25))
        except (ValueError, TypeError):
            limit = 10

        valid_fields = []
        for f in (fields_list or []):
            if (
                isinstance(f, str)
                and f in Model._fields
                and Model._fields[f].type not in SKIP_FIELD_TYPES
                and not self._is_sensitive_field(f)
                and self._is_field_accessible(Model._fields[f])
            ):
                valid_fields.append(f)
        if not valid_fields:
            valid_fields = self._get_important_fields(Model, max_fields=10)
        if "display_name" in Model._fields and "display_name" not in valid_fields:
            valid_fields.insert(0, "display_name")

        safe_order = self._validate_order(Model, order)

        total_matching = Model.search_count(safe_domain)
        records = Model.search_read(safe_domain, valid_fields, limit=limit, order=safe_order or False)

        serialized_records = []
        for rec in records:
            clean_rec = {}
            for k, v in rec.items():
                if isinstance(v, str) and "<" in v and ">" in v:
                    clean_rec[k] = self._clean_html(v)[:400]
                else:
                    clean_rec[k] = self._serialize_value(v)
            serialized_records.append(clean_rec)

            if referenced_records is not None and len(referenced_records) < 8 and rec.get("id"):
                ref_key = f"{model_name}:{rec['id']}"
                if not any(r.get("key") == ref_key for r in referenced_records):
                    referenced_records.append({
                        "key": ref_key,
                        "model": model_name,
                        "model_label": Model._description,
                        "res_id": rec["id"],
                        "name": rec.get("display_name") or rec.get("name") or f"#{rec['id']}",
                    })

        return {
            "model": model_name,
            "model_description": Model._description,
            "total_matching_count": total_matching,
            "returned_count": len(serialized_records),
            "records": serialized_records,
        }

    def _tool_aggregate_records(self, model_name, domain=None, measure_field="", groupby_field=""):
        if not model_name:
            return {"error": "Parameter model_name wajib diisi."}
        if self._is_model_blocked(model_name):
            return {"error": f"Akses ke model '{model_name}' dibatasi demi keamanan."}
        if model_name not in self.env:
            return {"error": f"Model '{model_name}' tidak ditemukan."}
        Model = self.env[model_name]
        if not self._has_model_read_access(Model):
            return {"error": f"Anda tidak memiliki izin baca pada model '{model_name}'."}

        safe_domain = self._normalize_domain(domain, Model=Model)

        # Validate explicit measure_field or pick stored accessible numeric field automatically
        mf_obj = Model._fields.get(measure_field) if measure_field else None
        if (
            mf_obj is None
            or not getattr(mf_obj, "store", False)
            or mf_obj.type not in ("monetary", "float", "integer")
            or self._is_sensitive_field(measure_field)
            or not self._is_field_accessible(mf_obj)
        ):
            measure_field = ""
            for candidate in (
                "amount",
                "amount_total",
                "amount_untaxed",
                "expected_revenue",
                "price_subtotal",
                "pledged_amount",
                "acquisition_value",
                "current_value",
                "debit",
                "credit",
                "balance",
            ):
                cand_obj = Model._fields.get(candidate)
                if (
                    cand_obj is not None
                    and cand_obj.type in ("monetary", "float", "integer")
                    and getattr(cand_obj, "store", False)
                    and not self._is_sensitive_field(candidate)
                    and self._is_field_accessible(cand_obj)
                ):
                    measure_field = candidate
                    break

        total_count = Model.search_count(safe_domain)
        result = {
            "model": model_name,
            "model_description": Model._description,
            "total_count": total_count,
        }

        if measure_field:
            try:
                agg_specs = [
                    f"{measure_field}:sum",
                    f"{measure_field}:avg",
                    f"{measure_field}:min",
                    f"{measure_field}:max",
                ]
                rows = Model._read_group(safe_domain, [], agg_specs)
                if rows:
                    row = rows[0]
                    result["measure_field"] = measure_field
                    result["sum"] = float(row[0] or 0.0)
                    result["avg"] = float(row[1] or 0.0)
                    result["min"] = float(row[2] or 0.0)
                    result["max"] = float(row[3] or 0.0)
            except Exception as exc:
                _logger.debug("Aggregate fallback for %s.%s: %s", model_name, measure_field, exc)

        if groupby_field and isinstance(groupby_field, str):
            gb_parts = groupby_field.strip().split(":", 1)
            gb_field = gb_parts[0].strip()
            gb_granularity = gb_parts[1].strip().lower() if len(gb_parts) > 1 else ""
            gb_obj = Model._fields.get(gb_field)
            valid_gb = (
                gb_obj is not None
                and getattr(gb_obj, "store", False)
                and not self._is_sensitive_field(gb_field)
                and self._is_field_accessible(gb_obj)
            )
            if valid_gb and gb_granularity:
                valid_gb = (
                    gb_obj.type in ("date", "datetime")
                    and gb_granularity in ALLOWED_DATE_GRANULARITIES
                )
            if valid_gb:
                gb_spec = f"{gb_field}:{gb_granularity}" if gb_granularity else gb_field
                try:
                    g_specs = ["__count"]
                    if measure_field:
                        g_specs.append(f"{measure_field}:sum")
                    rows = Model._read_group(safe_domain, [gb_spec], g_specs, limit=30)
                    groups = []
                    for r in rows:
                        g_val = r[0]
                        if hasattr(g_val, "display_name"):
                            g_label = g_val.display_name or "Lainnya"
                        elif isinstance(g_val, (datetime.date, datetime.datetime)):
                            g_label = g_val.isoformat()
                        elif g_val is False or g_val is None:
                            g_label = "Tidak Diisi"
                        else:
                            g_label = str(g_val)
                        item = {"group": g_label, "count": int(r[1] or 0)}
                        if measure_field and len(r) > 2:
                            item["sum"] = float(r[2] or 0.0)
                        groups.append(item)
                    groups.sort(key=lambda x: x.get("sum", x["count"]), reverse=True)
                    result["grouped_by"] = gb_spec
                    result["groups"] = groups[:20]
                except Exception as exc:
                    _logger.debug("Groupby fallback for %s.%s: %s", model_name, gb_spec, exc)

        return result

    def _tool_get_record_detail(self, model_name, res_id, referenced_records=None):
        if not model_name or not res_id:
            return {"error": "Parameter model_name dan res_id wajib diisi."}
        if self._is_model_blocked(model_name):
            return {"error": f"Akses ke model '{model_name}' dibatasi demi keamanan."}
        if model_name not in self.env:
            return {"error": f"Model '{model_name}' tidak ditemukan."}
        Model = self.env[model_name]
        if not self._has_model_read_access(Model):
            return {"error": f"Anda tidak memiliki izin baca pada model '{model_name}'."}
        try:
            rec_id_int = int(res_id)
        except (ValueError, TypeError):
            return {"error": "Parameter res_id harus berupa bilangan bulat."}
        rec = Model.browse(rec_id_int).exists()
        if not rec:
            return {"error": f"Record {model_name} #{res_id} tidak ditemukan."}

        readable = []
        for fname, fobj in Model._fields.items():
            if (
                self._is_sensitive_field(fname)
                or fobj.type in SKIP_FIELD_TYPES
                or not self._is_field_accessible(fobj)
            ):
                continue
            if fobj.type in ("one2many", "many2many"):
                continue
            readable.append(fname)

        target_fields = readable[:45]
        try:
            data = rec.read(target_fields)[0]
        except Exception:
            data = {}
            for fname in target_fields:
                try:
                    data[fname] = rec[fname]
                except Exception:
                    continue

        clean_data = {}
        for k, v in data.items():
            if v is False or v is None or v == "":
                continue
            if isinstance(v, str) and "<" in v and ">" in v:
                clean_data[k] = self._clean_html(v)[:800]
            else:
                clean_data[k] = self._serialize_value(v)

        related_lines = {}
        rel_candidates = [
            f for f in ("invoice_line_ids", "order_line", "line_ids", "move_ids", "tag_ids", "category_id")
            if f in Model._fields
        ]
        for fname, fobj in Model._fields.items():
            if fname not in rel_candidates and fobj.type in ("one2many", "many2many"):
                rel_candidates.append(fname)

        for fname in rel_candidates:
            if len(related_lines) >= 5:
                break
            fobj = Model._fields[fname]
            if fobj.type not in ("one2many", "many2many"):
                continue
            if self._is_sensitive_field(fname) or not self._is_field_accessible(fobj):
                continue
            comodel = getattr(fobj, "comodel_name", None)
            if comodel and (
                self._is_model_blocked(comodel)
                or (comodel in self.env and not self._has_model_read_access(self.env[comodel]))
            ):
                continue
            try:
                rel_recs = rec[fname]
                if rel_recs:
                    related_lines[fname] = {
                        "count": len(rel_recs),
                        "items": [
                            (getattr(r, "display_name", None) or getattr(r, "name", None) or f"#{r.id}")
                            for r in rel_recs[:5]
                        ],
                    }
            except Exception:
                continue

        if referenced_records is not None and len(referenced_records) < 8:
            ref_key = f"{model_name}:{rec.id}"
            if not any(r.get("key") == ref_key for r in referenced_records):
                referenced_records.append({
                    "key": ref_key,
                    "model": model_name,
                    "model_label": Model._description,
                    "res_id": rec.id,
                    "name": rec.display_name or f"#{rec.id}",
                })

        detail_result = {
            "model": model_name,
            "model_description": Model._description,
            "res_id": rec.id,
            "display_name": rec.display_name,
            "fields": clean_data,
        }
        if related_lines:
            detail_result["related_lines"] = related_lines
        return detail_result

    def _tool_search_knowledge_base(self, query, limit=5, referenced_records=None):
        has_second_brain = "second.brain.document" in self.env
        has_knowledge = "knowledge.article" in self.env
        if not has_second_brain and not has_knowledge:
            return {
                "error": "Modul Knowledge Base (second.brain.document maupun knowledge.article) tidak terinstal."
            }

        kw = (query or "").strip()
        try:
            limit = max(1, min(int(limit or 5), 10))
        except (ValueError, TypeError):
            limit = 5
        results = []

        if has_second_brain:
            Doc = self.env["second.brain.document"]
            if self._has_model_read_access(Doc):
                if kw:
                    domain = [
                        "|", "|", "|",
                        ("name", "ilike", kw),
                        ("tags", "ilike", kw),
                        ("program_code", "ilike", kw),
                        ("content_raw", "ilike", kw),
                    ]
                else:
                    domain = []
                docs = Doc.search(domain, limit=limit)
                for d in docs:
                    snippet = (getattr(d, "content_raw", "") or "")[:600]
                    results.append({
                        "id": d.id,
                        "model": "second.brain.document",
                        "name": d.name,
                        "folder": getattr(d, "folder", "") or "",
                        "doc_type": getattr(d, "doc_type", "") or "",
                        "program_code": getattr(d, "program_code", "") or "",
                        "tags": getattr(d, "tags", "") or "",
                        "excerpt": snippet,
                    })
                    if referenced_records is not None and len(referenced_records) < 8:
                        ref_key = f"second.brain.document:{d.id}"
                        if not any(r.get("key") == ref_key for r in referenced_records):
                            referenced_records.append({
                                "key": ref_key,
                                "model": "second.brain.document",
                                "model_label": "Second Brain",
                                "res_id": d.id,
                                "name": d.name,
                            })

        if has_knowledge and len(results) < limit:
            Article = self.env["knowledge.article"]
            if self._has_model_read_access(Article):
                remaining = limit - len(results)
                if kw:
                    if "body" in Article._fields:
                        k_domain = ["|", ("name", "ilike", kw), ("body", "ilike", kw)]
                    else:
                        k_domain = [("name", "ilike", kw)]
                else:
                    k_domain = []
                articles = Article.search(k_domain, limit=remaining)
                for art in articles:
                    raw_body = getattr(art, "body", "") or ""
                    excerpt = self._clean_html(raw_body)[:600] if isinstance(raw_body, str) else ""
                    category = getattr(art, "category", "") or "knowledge"
                    results.append({
                        "id": art.id,
                        "model": "knowledge.article",
                        "name": getattr(art, "name", None) or getattr(art, "display_name", f"#{art.id}"),
                        "folder": str(category),
                        "doc_type": "knowledge.article",
                        "excerpt": excerpt,
                    })
                    if referenced_records is not None and len(referenced_records) < 8:
                        ref_key = f"knowledge.article:{art.id}"
                        if not any(r.get("key") == ref_key for r in referenced_records):
                            referenced_records.append({
                                "key": ref_key,
                                "model": "knowledge.article",
                                "model_label": "Knowledge",
                                "res_id": art.id,
                                "name": getattr(art, "name", None) or getattr(art, "display_name", f"#{art.id}"),
                            })

        return {
            "query": kw,
            "count": len(results),
            "documents": results[:limit],
        }

    def _tool_get_erp_quick_summary(self):
        summary = {}
        probe_models = [
            # Standard Odoo ERP modules
            ("res.company", "Entitas / Perusahaan", None),
            ("res.partner", "Partner / Kontak / Pelanggan / Vendor", None),
            ("sale.order", "Pesanan Penjualan (Sales Order)", "amount_total"),
            ("purchase.order", "Pesanan Pembelian (Purchase Order)", "amount_total"),
            ("crm.lead", "Pipeline CRM & Peluang", "expected_revenue"),
            ("account.move", "Jurnal & Transaksi Akuntansi", "amount_total"),
            ("account.payment", "Pembayaran & Penerimaan Kas", "amount"),
            ("stock.picking", "Transfer & Pengiriman Gudang", None),
            ("project.project", "Proyek Aktif", None),
            ("project.task", "Tugas Proyek", None),
            ("hr.employee", "Karyawan (HR)", None),
            ("product.template", "Katalog Produk", None),
            ("knowledge.article", "Artikel Knowledge Base", None),
            # Zakat, Wakaf, Penyaluran, LKS, GPER & Second Brain modules
            ("zakat.donation", "Penerimaan Donasi Zakat/Infak", "amount"),
            ("zakat.distribution", "Penyaluran Zakat/Infak", "amount"),
            ("waqf.pledge", "Ikrar & Penerimaan Wakaf", "pledged_amount"),
            ("waqf.asset", "Aset Wakaf Produktif & Sosial", "current_value"),
            ("waqf.distribution", "Distribusi Surplus Wakaf", "amount"),
            ("npo.disbursement.program", "Master Program Penyaluran", None),
            ("npo.disbursement.request", "Pengajuan Pencairan Program", "amount_requested"),
            ("lks.buku.induk", "Buku Induk Pemerlu Pelayanan Kesejahteraan Sosial (LKS)", None),
            ("gper.goal", "Sasaran Strategis GPER", None),
            ("second.brain.document", "Dokumen SOP & Pengetahuan Second Brain", None),
        ]
        for mname, label, amount_field in probe_models:
            if mname in self.env and not self._is_model_blocked(mname):
                Model = self.env[mname]
                if not self._has_model_read_access(Model):
                    continue
                try:
                    cnt = Model.search_count([])
                    item = {
                        "label": label,
                        "count": cnt,
                    }
                    fobj = Model._fields.get(amount_field) if amount_field else None
                    if (
                        fobj is not None
                        and getattr(fobj, "store", False)
                        and fobj.type in ("monetary", "float", "integer")
                        and self._is_field_accessible(fobj)
                    ):
                        rows = Model._read_group([], [], [f"{amount_field}:sum"])
                        if rows:
                            item["total_amount"] = float(rows[0][0] or 0.0)
                            item["amount_field"] = amount_field
                    summary[mname] = item
                except Exception:
                    continue
        return {"erp_summary": summary}

    # -------------------------------------------------------------------------
    # Main Chat Entrypoint (Called from OWL Component)
    # -------------------------------------------------------------------------
    @api.model
    def ask_copilot(self, prompt, session_id=None, page_context=None):
        prompt = (prompt or "").strip()
        if not prompt:
            raise UserError(_("Pertanyaan tidak boleh kosong."))

        started_at = time.monotonic()
        page_context = page_context or {}
        Session = self.env["ai.copilot.session"]
        session_info = self.get_or_create_session(session_id)
        session = Session.browse(session_info["session_id"])

        # Update session metadata with current page context
        session.write({
            "context_model": page_context.get("model") or session.context_model,
            "context_res_id": page_context.get("res_id") or session.context_res_id,
            "context_page_title": page_context.get("page_title") or session.context_page_title,
        })
        if session.message_count == 0 and prompt:
            session.name = prompt[:48]

        # Save user message
        Message = self.env["ai.copilot.message"]
        user_msg = Message.create({
            "session_id": session.id,
            "role": "user",
            "content": prompt,
            "context_model": page_context.get("model") or False,
            "context_res_id": page_context.get("res_id") or False,
            "context_page_title": page_context.get("page_title") or False,
        })

        # Build live snapshot of current page
        page_snapshot = self._build_page_context_snapshot(page_context)
        tools_used = []
        referenced_records = []

        # Add current page record to referenced_records if on form view
        if page_snapshot.get("active_record_data") and page_snapshot["active_record_data"].get("res_id"):
            ard = page_snapshot["active_record_data"]
            referenced_records.append({
                "key": f"{ard['model']}:{ard['res_id']}",
                "model": ard["model"],
                "model_label": ard.get("model_description", ard["model"]),
                "res_id": ard["res_id"],
                "name": ard.get("display_name") or f"#{ard['res_id']}",
            })

        # Execute LLM + Tool Calling Loop (with automatic local fallback)
        reply_text, response_mode, fallback_reason = self._run_agent_loop(
            prompt=prompt,
            session=session,
            user_msg=user_msg,
            page_snapshot=page_snapshot,
            tools_used=tools_used,
            referenced_records=referenced_records,
        )
        latency_ms = int((time.monotonic() - started_at) * 1000)

        # Save assistant message
        assistant_msg = Message.create({
            "session_id": session.id,
            "role": "assistant",
            "content": reply_text,
            "context_model": page_context.get("model") or False,
            "context_res_id": page_context.get("res_id") or False,
            "context_page_title": page_context.get("page_title") or False,
            "tools_used_json": json.dumps(tools_used),
            "records_json": json.dumps(referenced_records[:8]),
            "response_mode": response_mode,
            "latency_ms": latency_ms,
        })

        return {
            "session_id": session.id,
            "session_name": session.name,
            "recent_sessions": self._serialize_recent_sessions(Session),
            "message": {
                "id": assistant_msg.id,
                "role": "assistant",
                "content": reply_text,
                "context_model": assistant_msg.context_model or "",
                "context_res_id": assistant_msg.context_res_id or False,
                "context_page_title": assistant_msg.context_page_title or "",
                "tools_used": tools_used,
                "records": referenced_records[:8],
                "response_mode": response_mode,
                "latency_ms": latency_ms,
                "fallback_reason": fallback_reason,
                "create_date": fields.Datetime.to_string(assistant_msg.create_date),
            },
        }

    def _run_agent_loop(self, prompt, session, user_msg, page_snapshot, tools_used, referenced_records):
        settings = self._get_llm_settings()
        if not settings["api_key"]:
            reason = "API Key belum dikonfigurasi."
            return (
                self._fallback_local_agent(
                    prompt, page_snapshot, tools_used, referenced_records, fallback_reason=reason
                ),
                "fallback",
                reason,
            )

        lang = settings.get("response_language", "id")
        if lang == "en":
            lang_instruction = (
                "3. Respond in clear, professional, structured English "
                "(use bullet points or Markdown tables for lists and numbers)."
            )
        elif lang == "auto":
            lang_instruction = (
                "3. Respond in the same language as the user's question (Indonesian or English), "
                "clearly and concisely using bullet points or Markdown tables."
            )
        else:
            lang_instruction = (
                "3. Gunakan Bahasa Indonesia yang profesional, ringkas, dan terstruktur "
                "(gunakan bullet points atau tabel Markdown jika menampilkan daftar/angka)."
            )

        system_prompt = (
            "Anda adalah **Odoo AI Copilot**, asisten AI cerdas yang tertanam di setiap halaman ERP Odoo 20.\n"
            f"Pengguna saat ini: {self.env.user.name} (Perusahaan aktif: {self.env.company.name}).\n"
            f"Waktu server saat ini: {fields.Datetime.now().strftime('%Y-%m-%d %H:%M:%S')}.\n\n"
            "### KONTEKS HALAMAN AKTIF YANG SEDANG DIBUKA USER:\n"
            f"```json\n{json.dumps(page_snapshot, ensure_ascii=False, indent=2)}\n```\n\n"
            "### INSTRUKSI UTAMA:\n"
            "1. Anda memiliki akses langsung ke database Odoo melalui *function tools* (`query_records`, `aggregate_records`, "
            "`get_record_detail`, `get_model_schema`, `list_installed_models`, `search_knowledge_base`, `get_erp_quick_summary`).\n"
            "2. Jika user bertanya tentang data di halaman ini dan datanya sudah cukup di KONTEKS HALAMAN AKTIF, jawab langsung dengan jelas. "
            "Jika butuh data lebih lengkap, filter tertentu, total/statistik, atau data dari modul lain, **WAJIB panggil tool yang sesuai** (jangan pernah mengarang angka!).\n"
            f"{lang_instruction}\n"
            "4. Format nominal sesuai mata uang record (misal Rupiah `Rp 125.000.000` atau mata uang lain jika berbeda)."
        )
        if settings.get("custom_instructions"):
            system_prompt += f"\n\n### INSTRUKSI TAMBAHAN ORGANISASI:\n{settings['custom_instructions']}"

        messages = [{"role": "system", "content": system_prompt}]

        # Include recent conversation history (last 8 messages excluding current user message)
        if hasattr(session.message_ids, "filtered"):
            prior_msgs = session.message_ids.filtered(lambda m: m.id != user_msg.id)[-8:]
        else:
            prior_msgs = [m for m in session.message_ids if m.id != user_msg.id][-8:]
        for m in prior_msgs:
            if m.role in ("user", "assistant") and m.content:
                messages.append({"role": m.role, "content": m.content})

        messages.append({"role": "user", "content": prompt})
        tools_schema = self._get_openai_tools_schema()

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings['api_key']}",
        }

        fallback_reason = "Respons LLM tidak tersedia."
        try:
            for _step in range(settings["max_loops"]):
                payload = {
                    "model": settings["model"],
                    "stream": False,
                    "messages": messages,
                    "tools": tools_schema,
                    "tool_choice": "auto",
                }
                resp = requests.post(
                    settings["endpoint"],
                    headers=headers,
                    json=payload,
                    timeout=settings["timeout"],
                )
                if resp.status_code != 200:
                    fallback_reason = f"HTTP {resp.status_code}"
                    _logger.warning("LLM API status %s: %s", resp.status_code, resp.text[:300])
                    break

                resp_data = self._parse_llm_response(resp)
                if not resp_data:
                    fallback_reason = "Respons LLM kosong atau tidak valid."
                    break

                choice = (resp_data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                tool_calls = msg.get("tool_calls") or []

                if not tool_calls:
                    content = self._extract_message_text(msg.get("content"))
                    if content:
                        return content, "llm", ""
                    fallback_reason = "LLM tidak menghasilkan konten teks."
                    break

                # Append assistant message with tool_calls
                messages.append({
                    "role": "assistant",
                    "content": self._extract_message_text(msg.get("content")),
                    "tool_calls": tool_calls,
                })

                # Execute each requested tool call
                for tc in tool_calls:
                    fn = tc.get("function") or {}
                    t_name = fn.get("name") or ""
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
                    except Exception:
                        parsed_args = {}

                    label = t_name
                    if parsed_args.get("model_name"):
                        label = f"{t_name}({parsed_args['model_name']})"
                    elif parsed_args.get("query"):
                        label = f"{t_name}('{parsed_args['query']}')"
                    tools_used.append(label)

                    tool_output = self._execute_tool(t_name, parsed_args, referenced_records)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc.get("id") or "call_0",
                        "name": t_name,
                        "content": json.dumps(tool_output, ensure_ascii=False),
                    })

            # Final synthesis call if all tool loops were used for tool calls
            if messages and messages[-1].get("role") == "tool":
                synthesis_prompt = (
                    "Based on all the tool outputs above, write a complete, clear, well-structured final response in English."
                    if lang == "en"
                    else "Berdasarkan seluruh hasil tool di atas, tuliskan jawaban akhir yang lengkap, rapi, dan terstruktur."
                )
                messages.append({
                    "role": "user",
                    "content": synthesis_prompt,
                })
                final_resp = requests.post(
                    settings["endpoint"],
                    headers=headers,
                    json={
                        "model": settings["model"],
                        "stream": False,
                        "messages": messages,
                    },
                    timeout=settings["timeout"],
                )
                if final_resp.status_code == 200:
                    final_data = self._parse_llm_response(final_resp)
                    if final_data:
                        raw_final = (((final_data.get("choices") or [{}])[0]).get("message") or {}).get("content")
                        final_text = self._extract_message_text(raw_final)
                        if final_text:
                            return final_text, "llm", ""
                else:
                    fallback_reason = f"HTTP {final_resp.status_code}"
        except requests.exceptions.Timeout:
            fallback_reason = "Timeout koneksi ke endpoint LLM"
            _logger.warning("Timeout koneksi ke LLM, beralih ke local ORM agent.")
        except Exception as exc:
            fallback_reason = f"Koneksi LLM gagal: {str(exc)[:100]}"
            _logger.warning("Koneksi ke LLM gagal, beralih ke local ORM agent: %s", exc)

        return (
            self._fallback_local_agent(
                prompt,
                page_snapshot,
                tools_used,
                referenced_records,
                fallback_reason=fallback_reason,
            ),
            "fallback",
            fallback_reason,
        )

    def _extract_message_text(self, raw_content):
        if not raw_content:
            return ""
        if isinstance(raw_content, list):
            parts = []
            for block in raw_content:
                if isinstance(block, str):
                    parts.append(block)
                elif isinstance(block, dict):
                    if block.get("type") in (None, "text", "output_text") and block.get("text"):
                        parts.append(str(block["text"]))
            text = "\n".join(parts)
        else:
            text = str(raw_content)
        text = text.strip()
        stripped = re.sub(r"<think>[\s\S]*?</think>", "", text, flags=re.IGNORECASE).strip()
        return stripped or text

    def _parse_llm_response(self, resp):
        try:
            return resp.json()
        except Exception:
            text = (resp.text or "").strip()
            full_content = []
            tool_calls_by_idx = {}
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("data:") and line != "data: [DONE]":
                    try:
                        chunk = json.loads(line[5:].strip())
                        delta = ((chunk.get("choices") or [{}])[0]).get("delta") or {}
                        if delta.get("content"):
                            full_content.append(delta["content"])
                        for tc in (delta.get("tool_calls") or []):
                            idx = tc.get("index", 0)
                            entry = tool_calls_by_idx.setdefault(
                                idx,
                                {
                                    "id": "",
                                    "type": "function",
                                    "function": {"name": "", "arguments": ""},
                                },
                            )
                            if tc.get("id"):
                                entry["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                entry["function"]["name"] += fn["name"]
                            if fn.get("arguments"):
                                entry["function"]["arguments"] += fn["arguments"]
                    except Exception:
                        continue
            if full_content or tool_calls_by_idx:
                msg = {
                    "role": "assistant",
                    "content": "".join(full_content),
                }
                if tool_calls_by_idx:
                    msg["tool_calls"] = [tool_calls_by_idx[i] for i in sorted(tool_calls_by_idx)]
                return {"choices": [{"message": msg}]}
            return None

    def _fallback_local_agent(
        self, prompt, page_snapshot, tools_used, referenced_records, fallback_reason=""
    ):
        """Smart local ORM responder when external LLM is offline or unconfigured."""
        q = prompt.lower()
        lines = []
        footer = f"\n\n---\n_Mode Local Fallback aktif ({fallback_reason})_" if fallback_reason else ""

        # 1. If asking about Knowledge Base / Second Brain / SOP / Fikih / Program
        if any(w in q for w in ("sop", "second brain", "knowledge", "artikel", "dokumen", "fikih", "regulasi", "legalitas")):
            tools_used.append("search_knowledge_base")
            kb = self._tool_search_knowledge_base(prompt, limit=5, referenced_records=referenced_records)
            docs = kb.get("documents") or []
            if docs:
                lines.append(f"### 📚 Hasil Pencarian Knowledge Base ({len(docs)} ditemukan)\n")
                for d in docs:
                    folder = d.get("folder") or d.get("model") or "knowledge"
                    dtype = d.get("doc_type") or "dokumen"
                    lines.append(f"- **{d['name']}** (`{folder}` • `{dtype}`)")
                return "\n".join(lines) + footer

        # 2. If user is on an active model page, query & aggregate that model
        active_model = page_snapshot.get("active_model")
        if active_model and active_model in self.env and not self._is_model_blocked(active_model):
            tools_used.append(f"aggregate_records({active_model})")
            agg = self._tool_aggregate_records(active_model)
            q_res = self._tool_query_records(active_model, limit=5, referenced_records=referenced_records)
            if "error" not in agg:
                lines.append(
                    f"### 📍 Ringkasan Data Halaman Aktif: **{agg.get('model_description')}** (`{active_model}`)\n"
                    f"- **Total Record**: **{agg.get('total_count', 0)}** data"
                )
                if "sum" in agg:
                    lines.append(f"- **Total Nilai (`{agg['measure_field']}`)**: **Rp {agg['sum']:,.0f}**")
                recs = q_res.get("records") or []
                if recs:
                    lines.append("\n**5 Data Teratas di Halaman Ini:**")
                    for r in recs:
                        lines.append(f"- **{r.get('display_name') or r.get('name')}** (ID: `{r.get('id')}`)")
                return "\n".join(lines) + footer

        # 3. Default: Global ERP Summary
        tools_used.append("get_erp_quick_summary")
        summary = self._tool_get_erp_quick_summary().get("erp_summary") or {}
        lines.append("### 📊 Ringkasan Data Real-Time ERP\n")
        for mname, info in summary.items():
            amt_str = f" — Total: **Rp {info['total_amount']:,.0f}**" if "total_amount" in info else ""
            lines.append(f"- **{info['label']}** (`{mname}`): **{info['count']}** record{amt_str}")
        return "\n".join(lines) + footer
