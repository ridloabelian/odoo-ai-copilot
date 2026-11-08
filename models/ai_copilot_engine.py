# -*- coding: utf-8 -*-
import datetime
import json
import logging
import os
import re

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


class AiCopilotEngine(models.AbstractModel):
    _name = "ai.copilot.engine"
    _description = "Odoo AI Page Copilot Engine (Context-Aware ORM Tool Agent)"

    # -------------------------------------------------------------------------
    # Configuration Helpers
    # -------------------------------------------------------------------------
    @api.model
    def _get_llm_settings(self):
        ICP = self.env["ir.config_parameter"].sudo()
        endpoint = (
            ICP.get_str("odoo_ai_copilot.api_endpoint")
            or os.environ.get("ODOO_AI_COPILOT_ENDPOINT")
            or "https://api.openai.com/v1/chat/completions"
        )
        model_name = (
            ICP.get_str("odoo_ai_copilot.model_name")
            or os.environ.get("ODOO_AI_COPILOT_MODEL")
            or "gpt-4o-mini"
        )
        api_key = (
            ICP.get_str("odoo_ai_copilot.api_key")
            or os.environ.get("ODOO_AI_COPILOT_API_KEY")
            or ""
        )
        try:
            max_loops = int(ICP.get_str("odoo_ai_copilot.max_tool_loops") or 4)
        except (ValueError, TypeError):
            max_loops = 4
        return {
            "endpoint": endpoint.strip(),
            "model": model_name.strip(),
            "api_key": api_key.strip(),
            "max_loops": max(1, min(max_loops, 6)),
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
        }

    @api.model
    def save_copilot_config(self, endpoint, model_name, api_key=None):
        if not self.env.user.has_group("base.group_system"):
            raise AccessError(_("Hanya Administrator yang dapat mengubah konfigurasi AI Copilot."))
        ICP = self.env["ir.config_parameter"].sudo()
        setter = getattr(ICP, "set_str", None) or getattr(ICP, "set_param", None)
        if endpoint:
            setter("odoo_ai_copilot.api_endpoint", endpoint.strip())
        if model_name:
            setter("odoo_ai_copilot.model_name", model_name.strip())
        if api_key is not None and api_key.strip() != "":
            setter("odoo_ai_copilot.api_key", api_key.strip())
        return self.get_copilot_config()

    # -------------------------------------------------------------------------
    # Session & History Management
    # -------------------------------------------------------------------------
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
                "create_date": fields.Datetime.to_string(msg.create_date) if msg.create_date else "",
            })

        recent_sessions = Session.search_read(
            [("user_id", "=", self.env.user.id)],
            ["id", "name", "context_page_title", "write_date", "message_count"],
            limit=10,
        )
        return {
            "session_id": session.id,
            "session_name": session.name,
            "messages": messages,
            "recent_sessions": recent_sessions,
            "config": self.get_copilot_config(),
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

    # -------------------------------------------------------------------------
    # Safe Serialization & ORM Helpers
    # -------------------------------------------------------------------------
    def _serialize_value(self, val):
        if val is None or val is False:
            return None
        if isinstance(val, (datetime.date, datetime.datetime)):
            return val.isoformat()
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

        Model = self.env[model_name]
        snapshot["model_description"] = Model._description

        try:
            # Case 1: User is looking at a specific record (Form View)
            if res_id and isinstance(res_id, int) and res_id > 0:
                detail = self._tool_get_record_detail(model_name, res_id)
                snapshot["active_record_data"] = detail
            else:
                # Case 2: User is on a List / Kanban / Pivot / Dashboard view of a model
                safe_domain = domain if isinstance(domain, list) else []
                try:
                    total_count = Model.search_count(safe_domain)
                except Exception:
                    safe_domain = []
                    total_count = Model.search_count([])

                snapshot["total_records_in_view"] = total_count
                # Fast SQL aggregation on primary numeric field if present
                for cand in ("amount", "amount_total", "pledged_amount", "acquisition_value", "current_value"):
                    if cand in Model._fields and Model._fields[cand].type in ("monetary", "float", "integer") and Model._fields[cand].store:
                        try:
                            agg_row = Model._read_group(safe_domain, [], [f"{cand}:sum"])[0]
                            snapshot["primary_measure"] = {
                                "field": cand,
                                "total_sum": float(agg_row[0] or 0.0),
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
            "name", "display_name", "ref", "code", "date", "donation_date",
            "pledge_date", "invoice_date", "partner_id", "muzakki_id",
            "wakif_id", "mustahik_id", "beneficiary_id", "program_id",
            "amount", "amount_total", "pledged_amount", "acquisition_value",
            "current_value", "state", "status", "stage_id", "fund_type",
            "waqf_type", "doc_type", "folder", "company_id",
        ]
        available = []
        for fname in priority_names:
            if fname in Model._fields:
                fobj = Model._fields[fname]
                if fobj.type not in SKIP_FIELD_TYPES and not fname.startswith("_"):
                    available.append(fname)
            if len(available) >= max_fields:
                break

        if len(available) < max_fields:
            for fname, fobj in Model._fields.items():
                if (
                    fname not in available
                    and fname not in SKIP_FIELD_NAMES
                    and fobj.type in ("char", "selection", "many2one", "monetary", "float", "integer", "date")
                    and fobj.store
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
                        "(contoh: 'zakat', 'waqf', 'account', 'partner', 'lks', 'gper', 'disbursement', 'second.brain')."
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
                                "description": "Nama teknis model Odoo, misal 'zakat.donation', 'waqf.asset', 'account.move', 'res.partner'.",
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
                                "description": "Nama teknis model Odoo (contoh: 'zakat.donation', 'waqf.asset', 'account.move', 'res.partner').",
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
                                "description": "Urutan pengurutan data, contoh: 'id desc' atau 'amount desc'.",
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
                        "dari suatu model Odoo, opsional dikelompokkan (group by) berdasarkan field tertentu."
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
                                "description": "Nama field angka/nominal yang ingin dijumlahkan (contoh: 'amount', 'amount_total', 'acquisition_value').",
                            },
                            "groupby_field": {
                                "type": "string",
                                "description": "Opsional: nama field untuk pengelompokan (contoh: 'state', 'fund_type', 'company_id', 'partner_id').",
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
                    "description": "Baca seluruh detail field penting dari satu record spesifik berdasarkan model_name dan res_id.",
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
                        "Cari dokumen SOP, Fikih, Legalitas, Katalog Program, atau catatan di Pusat Pengetahuan Second Brain "
                        "(second.brain.document) berdasarkan kata kunci."
                    ),
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "query": {
                                "type": "string",
                                "description": "Kata kunci pencarian dokumen/SOP/program.",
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
                        "Ambil ringkasan eksekutif cepat seluruh modul utama di database Odoo saat ini "
                        "(Zakat, Wakaf, Penyaluran, LKS Sosial, Akuntansi, GPER, dan Second Brain)."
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
        models_data = IrModel.search_read(domain, ["model", "name"], limit=40, order="model asc")
        result = []
        for m in models_data:
            mname = m["model"]
            if mname in self.env:
                try:
                    cnt = self.env[mname].search_count([])
                    result.append({
                        "model": mname,
                        "name": m["name"],
                        "record_count": cnt,
                    })
                except Exception:
                    continue
        return {"models": result[:25]}

    def _tool_get_model_schema(self, model_name):
        if not model_name or model_name not in self.env:
            return {"error": f"Model '{model_name}' tidak ditemukan di environment Odoo."}
        Model = self.env[model_name]
        fields_info = []
        for fname, fobj in Model._fields.items():
            if fname in SKIP_FIELD_NAMES or fobj.type in SKIP_FIELD_TYPES or fname.startswith("_"):
                continue
            info = {
                "name": fname,
                "label": fobj.string,
                "type": fobj.type,
                "stored": bool(fobj.store),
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

    def _normalize_domain(self, raw_domain):
        if not raw_domain:
            return []
        if isinstance(raw_domain, str):
            try:
                raw_domain = json.loads(raw_domain)
            except Exception:
                return []
        if not isinstance(raw_domain, list):
            return []
        normalized = []
        for item in raw_domain:
            if isinstance(item, str) and item in ("&", "|", "!"):
                normalized.append(item)
            elif isinstance(item, (list, tuple)) and len(item) == 3:
                normalized.append(tuple(item))
        return normalized

    def _tool_query_records(self, model_name, domain=None, fields_list=None, order="", limit=10, referenced_records=None):
        if not model_name or model_name not in self.env:
            return {"error": f"Model '{model_name}' tidak ditemukan."}
        Model = self.env[model_name]
        safe_domain = self._normalize_domain(domain)
        limit = max(1, min(int(limit or 10), 25))

        valid_fields = []
        for f in (fields_list or []):
            if isinstance(f, str) and f in Model._fields and Model._fields[f].type not in SKIP_FIELD_TYPES:
                valid_fields.append(f)
        if not valid_fields:
            valid_fields = self._get_important_fields(Model, max_fields=10)
        if "display_name" not in valid_fields:
            valid_fields.insert(0, "display_name")

        safe_order = order if (order and isinstance(order, str) and all(
            part.strip().split()[0] in Model._fields for part in order.split(",") if part.strip()
        )) else ""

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
        if not model_name or model_name not in self.env:
            return {"error": f"Model '{model_name}' tidak ditemukan."}
        Model = self.env[model_name]
        safe_domain = self._normalize_domain(domain)

        # Pick stored numeric measure field automatically if omitted or invalid
        if (
            not measure_field
            or measure_field not in Model._fields
            or not Model._fields[measure_field].store
        ):
            measure_field = ""
            for candidate in ("amount", "amount_total", "pledged_amount", "acquisition_value", "current_value", "debit", "credit", "balance"):
                if (
                    candidate in Model._fields
                    and Model._fields[candidate].type in ("monetary", "float", "integer")
                    and Model._fields[candidate].store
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
                row = Model._read_group(safe_domain, [], agg_specs)[0]
                result["measure_field"] = measure_field
                result["sum"] = float(row[0] or 0.0)
                result["avg"] = float(row[1] or 0.0)
                result["min"] = float(row[2] or 0.0)
                result["max"] = float(row[3] or 0.0)
            except Exception as exc:
                _logger.debug("Aggregate fallback for %s.%s: %s", model_name, measure_field, exc)

        if groupby_field and groupby_field in Model._fields and Model._fields[groupby_field].store:
            try:
                g_specs = ["__count"]
                if measure_field:
                    g_specs.append(f"{measure_field}:sum")
                rows = Model._read_group(safe_domain, [groupby_field], g_specs, limit=30)
                groups = []
                for r in rows:
                    g_val = r[0]
                    if hasattr(g_val, "display_name"):
                        g_label = g_val.display_name or "Lainnya"
                    elif g_val is False or g_val is None:
                        g_label = "Tidak Diisi"
                    else:
                        g_label = str(g_val)
                    item = {"group": g_label, "count": int(r[1] or 0)}
                    if measure_field and len(r) > 2:
                        item["sum"] = float(r[2] or 0.0)
                    groups.append(item)
                groups.sort(key=lambda x: x.get("sum", x["count"]), reverse=True)
                result["grouped_by"] = groupby_field
                result["groups"] = groups[:20]
            except Exception as exc:
                _logger.debug("Groupby fallback for %s.%s: %s", model_name, groupby_field, exc)

        return result

    def _tool_get_record_detail(self, model_name, res_id, referenced_records=None):
        if not model_name or model_name not in self.env or not res_id:
            return {"error": "Parameter model_name dan res_id wajib diisi."}
        Model = self.env[model_name]
        rec = Model.browse(int(res_id)).exists()
        if not rec:
            return {"error": f"Record {model_name} #{res_id} tidak ditemukan."}

        readable = []
        for fname, fobj in Model._fields.items():
            if fname in SKIP_FIELD_NAMES or fobj.type in SKIP_FIELD_TYPES or fname.startswith("_"):
                continue
            if fobj.type in ("one2many", "many2many"):
                continue
            readable.append(fname)

        data = rec.read(readable[:45])[0]
        clean_data = {}
        for k, v in data.items():
            if v is False or v is None or v == "":
                continue
            if isinstance(v, str) and "<" in v and ">" in v:
                clean_data[k] = self._clean_html(v)[:800]
            else:
                clean_data[k] = self._serialize_value(v)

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

        return {
            "model": model_name,
            "model_description": Model._description,
            "res_id": rec.id,
            "display_name": rec.display_name,
            "fields": clean_data,
        }

    def _tool_search_knowledge_base(self, query, limit=5, referenced_records=None):
        if "second.brain.document" not in self.env:
            return {"error": "Modul Second Brain (second.brain.document) tidak terinstal."}
        Doc = self.env["second.brain.document"]
        kw = (query or "").strip()
        limit = max(1, min(int(limit or 5), 10))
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
        results = []
        for d in docs:
            snippet = (d.content_raw or "")[:600]
            results.append({
                "id": d.id,
                "name": d.name,
                "folder": d.folder,
                "doc_type": d.doc_type,
                "program_code": d.program_code or "",
                "tags": d.tags or "",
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
        return {
            "query": kw,
            "count": len(results),
            "documents": results,
        }

    def _tool_get_erp_quick_summary(self):
        summary = {}
        probe_models = [
            ("res.company", "Entitas / Perusahaan", None),
            ("res.partner", "Total Partner / Muzakki / Wakif / Mustahik", None),
            ("account.move", "Jurnal & Transaksi Akuntansi", "amount_total"),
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
            if mname in self.env:
                try:
                    Model = self.env[mname]
                    cnt = Model.search_count([])
                    item = {
                        "label": label,
                        "count": cnt,
                    }
                    if amount_field and amount_field in Model._fields and Model._fields[amount_field].store:
                        row = Model._read_group([], [], [f"{amount_field}:sum"])[0]
                        item["total_amount"] = float(row[0] or 0.0)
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

        page_context = page_context or {}
        session_info = self.get_or_create_session(session_id)
        session = self.env["ai.copilot.session"].browse(session_info["session_id"])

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
        Message.create({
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
        reply_text = self._run_agent_loop(
            prompt=prompt,
            session=session,
            page_snapshot=page_snapshot,
            tools_used=tools_used,
            referenced_records=referenced_records,
        )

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
        })

        return {
            "session_id": session.id,
            "session_name": session.name,
            "message": {
                "id": assistant_msg.id,
                "role": "assistant",
                "content": reply_text,
                "context_model": assistant_msg.context_model or "",
                "context_res_id": assistant_msg.context_res_id or False,
                "context_page_title": assistant_msg.context_page_title or "",
                "tools_used": tools_used,
                "records": referenced_records[:8],
                "create_date": fields.Datetime.to_string(assistant_msg.create_date),
            },
        }

    def _run_agent_loop(self, prompt, session, page_snapshot, tools_used, referenced_records):
        settings = self._get_llm_settings()
        if not settings["api_key"]:
            return self._fallback_local_agent(prompt, page_snapshot, tools_used, referenced_records)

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
            "3. Gunakan Bahasa Indonesia yang profesional, ringkas, dan terstruktur (gunakan bullet points atau tabel Markdown jika menampilkan daftar/angka).\n"
            "4. Format mata uang Rupiah dengan rapi (contoh: `Rp 125.000.000`)."
        )

        messages = [{"role": "system", "content": system_prompt}]

        # Include recent conversation history (last 6 messages prior to the new user message)
        prior_msgs = session.message_ids[:-1][-6:]
        for m in prior_msgs:
            if m.role in ("user", "assistant") and m.content:
                messages.append({"role": m.role, "content": m.content})

        messages.append({"role": "user", "content": prompt})
        tools_schema = self._get_openai_tools_schema()

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings['api_key']}",
        }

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
                    timeout=35,
                )
                if resp.status_code != 200:
                    _logger.warning("LLM API status %s: %s", resp.status_code, resp.text[:300])
                    break

                resp_data = self._parse_llm_response(resp)
                if not resp_data:
                    break

                choice = (resp_data.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                tool_calls = msg.get("tool_calls") or []

                if not tool_calls:
                    content = (msg.get("content") or "").strip()
                    if content:
                        return content
                    break

                # Append assistant message with tool_calls
                messages.append({
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    "tool_calls": tool_calls,
                })

                # Execute each requested tool call
                for tc in tool_calls:
                    fn = tc.get("function") or {}
                    t_name = fn.get("name") or ""
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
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
                messages.append({
                    "role": "user",
                    "content": "Berdasarkan seluruh hasil tool di atas, tuliskan jawaban akhir yang lengkap, rapi, dan terstruktur dalam Bahasa Indonesia.",
                })
                final_resp = requests.post(
                    settings["endpoint"],
                    headers=headers,
                    json={
                        "model": settings["model"],
                        "stream": False,
                        "messages": messages,
                    },
                    timeout=35,
                )
                if final_resp.status_code == 200:
                    final_data = self._parse_llm_response(final_resp)
                    if final_data:
                        final_text = (((final_data.get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
                        if final_text.strip():
                            return final_text.strip()
        except Exception as exc:
            _logger.warning("Koneksi ke LLM gagal, beralih ke local ORM agent: %s", exc)

        return self._fallback_local_agent(prompt, page_snapshot, tools_used, referenced_records)

    def _parse_llm_response(self, resp):
        text = resp.text.strip()
        try:
            return resp.json()
        except Exception:
            # Handle SSE stream chunks if router streamed anyway
            full_content = []
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("data:") and line != "data: [DONE]":
                    try:
                        chunk = json.loads(line[5:].strip())
                        delta = ((chunk.get("choices") or [{}])[0]).get("delta") or {}
                        if delta.get("content"):
                            full_content.append(delta["content"])
                    except Exception:
                        continue
            if full_content:
                return {"choices": [{"message": {"role": "assistant", "content": "".join(full_content)}}]}
            return None

    def _fallback_local_agent(self, prompt, page_snapshot, tools_used, referenced_records):
        """Smart local ORM responder when external LLM is offline or unconfigured."""
        q = prompt.lower()
        lines = []

        # 1. If asking about Second Brain / SOP / Fikih / Program
        if any(w in q for w in ("sop", "second brain", "dokumen", "fikih", "regulasi", "legalitas")):
            tools_used.append("search_knowledge_base")
            kb = self._tool_search_knowledge_base(prompt, limit=5, referenced_records=referenced_records)
            docs = kb.get("documents") or []
            if docs:
                lines.append(f"### 📚 Hasil Pencarian Dokumen Second Brain ({len(docs)} ditemukan)\n")
                for d in docs:
                    lines.append(f"- **{d['name']}** (`{d['folder']}` • `{d['doc_type']}`)")
                return "\n".join(lines)

        # 2. If user is on an active model page, query & aggregate that model!
        active_model = page_snapshot.get("active_model")
        if active_model and active_model in self.env:
            tools_used.append(f"aggregate_records({active_model})")
            agg = self._tool_aggregate_records(active_model)
            q_res = self._tool_query_records(active_model, limit=5, referenced_records=referenced_records)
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
            return "\n".join(lines)

        # 3. Default: Global ERP Summary
        tools_used.append("get_erp_quick_summary")
        summary = self._tool_get_erp_quick_summary().get("erp_summary") or {}
        lines.append("### 📊 Ringkasan Data Real-Time ERP\n")
        for mname, info in summary.items():
            amt_str = f" — Total: **Rp {info['total_amount']:,.0f}**" if "total_amount" in info else ""
            lines.append(f"- **{info['label']}** (`{mname}`): **{info['count']}** record{amt_str}")
        return "\n".join(lines)
