# -*- coding: utf-8 -*-
"""Standalone pytest unit tests for odoo_ai_copilot (no Odoo server required)."""

import datetime
import importlib.util
import json
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

try:
    import requests
except ImportError:
    requests = None

REPO_ROOT = Path(__file__).resolve().parents[1]
ENGINE_PATH = REPO_ROOT / "models" / "ai_copilot_engine.py"
SESSION_PATH = REPO_ROOT / "models" / "ai_copilot_session.py"


class FakeAccessError(Exception):
    pass


class FakeUserError(Exception):
    pass


class FakeField:
    def __init__(
        self,
        name,
        ftype="char",
        string=None,
        store=True,
        comodel_name=None,
        groups=None,
        selection=None,
        accessible=None,
    ):
        self.name = name
        self.type = ftype
        self.string = string or name.replace("_", " ").title()
        self.store = store
        self.comodel_name = comodel_name
        self.groups = groups
        self._selection = selection or []
        self._accessible = accessible

    def _description_selection(self, env):
        return list(self._selection)


class FakeFieldWithIsAccessible(FakeField):
    def is_accessible(self, env):
        if self._accessible is not None:
            return bool(self._accessible)
        if self.groups:
            return env.user.has_groups(self.groups)
        return True


class FakeRecord:
    def __init__(self, model, rec_id, data):
        object.__setattr__(self, "_model", model)
        object.__setattr__(self, "id", rec_id)
        object.__setattr__(self, "_data", data)

    def exists(self):
        if self.id in self._model._records:
            return self
        return FakeRecordset(self._model, [])

    def __bool__(self):
        return self.id in self._model._records

    def __getattr__(self, key):
        if key == "display_name":
            return self._data.get("display_name") or self._data.get("name") or f"#{self.id}"
        if key == "message_ids" and self._model._name == "ai.copilot.session":
            msg_model = self._model.env["ai.copilot.message"]
            rows = [
                FakeRecord(msg_model, mid, mdata)
                for mid, mdata in sorted(msg_model._records.items())
                if mdata.get("session_id") == self.id
            ]
            return FakeRecordset(msg_model, rows)
        if key == "message_count" and self._model._name == "ai.copilot.session":
            return len(self.message_ids)
        if key in self._model._broken_fields:
            raise FakeAccessError(f"Cannot compute {key}")
        if key in self._data:
            val = self._data[key]
            fobj = self._model._fields.get(key)
            if fobj and fobj.type in ("one2many", "many2many"):
                comodel = self._model.env.get(fobj.comodel_name)
                if comodel and isinstance(val, list):
                    recs = [FakeRecord(comodel, rid, comodel._records[rid]) for rid in val if rid in comodel._records]
                    return FakeRecordset(comodel, recs)
            if fobj and fobj.type == "many2one" and isinstance(val, tuple):
                comodel = self._model.env.get(fobj.comodel_name)
                if comodel and val[0] in comodel._records:
                    return FakeRecord(comodel, val[0], comodel._records[val[0]])
                stub = types.SimpleNamespace(id=val[0], display_name=val[1])
                return stub
            return val
        return False

    def __getitem__(self, key):
        return getattr(self, key)

    def __setattr__(self, key, value):
        self._data[key] = value

    def write(self, vals):
        self._data.update(vals)
        return True

    def read(self, field_names):
        if self._model._broken_fields.intersection(field_names):
            raise FakeAccessError("Broken field inside batch read")
        out = {"id": self.id}
        for fname in field_names:
            out[fname] = self._data.get(fname, False)
        if "display_name" in field_names and not out.get("display_name"):
            out["display_name"] = self.display_name
        return [out]


class FakeRecordset:
    def __init__(self, model, records):
        self._model = model
        self._records = list(records)

    def __iter__(self):
        return iter(self._records)

    def __len__(self):
        return len(self._records)

    def __bool__(self):
        return bool(self._records)

    def __getitem__(self, item):
        res = self._records[item]
        if isinstance(item, slice):
            return FakeRecordset(self._model, res)
        return res

    def filtered(self, fn):
        return FakeRecordset(self._model, [r for r in self._records if fn(r)])

    def unlink(self):
        for r in self._records:
            self._model._records.pop(r.id, None)
        if self._model._name == "ai.copilot.session":
            msg_model = self._model.env["ai.copilot.message"]
            sids = {r.id for r in self._records}
            for mid in [k for k, v in msg_model._records.items() if v.get("session_id") in sids]:
                msg_model._records.pop(mid, None)
        self._records = []
        return True

    def exists(self):
        if not self._records:
            return self
        return FakeRecordset(self._model, [r for r in self._records if r.id in self._model._records])

    def __getattr__(self, key):
        if len(self._records) == 1:
            return getattr(self._records[0], key)
        if not self._records:
            return False
        raise AttributeError(key)

    def __setattr__(self, key, value):
        if key in ("_model", "_records"):
            object.__setattr__(self, key, value)
            return
        if len(self._records) == 1:
            setattr(self._records[0], key, value)
            return
        object.__setattr__(self, key, value)

    def write(self, vals):
        for r in self._records:
            r.write(vals)
        return True


class FakeModel:
    def __init__(self, env, name, description, fields_dict, records=None, readable=True, empty_read_group=False):
        self.env = env
        self._name = name
        self._description = description
        self._fields = dict(fields_dict)
        self._fields.setdefault("id", FakeField("id", "integer", store=True))
        self._records = {}
        self._next_id = 1
        self._readable = readable
        self._empty_read_group = empty_read_group
        self._broken_fields = set()
        for rec in (records or []):
            rid = rec.get("id", self._next_id)
            self._next_id = max(self._next_id, rid + 1)
            copy = dict(rec)
            copy["id"] = rid
            copy.setdefault("display_name", copy.get("name") or f"#{rid}")
            self._records[rid] = copy

    def sudo(self):
        return self

    def has_access(self, op):
        return self._readable

    def _eval_leaf(self, rec, leaf):
        fpath, op, val = leaf
        cur = rec.get(fpath.split(".")[0], False)
        if isinstance(cur, tuple) and len(cur) == 2 and isinstance(cur[0], int):
            cur_cmp = cur[0] if isinstance(val, int) else cur[1]
        else:
            cur_cmp = cur
        if op == "=":
            return cur_cmp == val
        if op == "!=":
            return cur_cmp != val
        if op == ">":
            return cur_cmp is not False and cur_cmp > val
        if op == ">=":
            return cur_cmp is not False and cur_cmp >= val
        if op == "<":
            return cur_cmp is not False and cur_cmp < val
        if op == "<=":
            return cur_cmp is not False and cur_cmp <= val
        if op == "ilike":
            return str(val or "").lower() in str(cur_cmp or "").lower()
        if op == "like":
            return str(val or "") in str(cur_cmp or "")
        if op == "in":
            return cur_cmp in (val or [])
        if op == "not in":
            return cur_cmp not in (val or [])
        return True

    def _eval_domain(self, rec, domain):
        if not domain:
            return True

        def _parse(idx):
            tok = domain[idx]
            if tok == "!":
                res, nxt = _parse(idx + 1)
                return (not res), nxt
            if tok == "&":
                l, nxt = _parse(idx + 1)
                r, end = _parse(nxt)
                return (l and r), end
            if tok == "|":
                l, nxt = _parse(idx + 1)
                r, end = _parse(nxt)
                return (l or r), end
            return self._eval_leaf(rec, tok), idx + 1

        idx = 0
        while idx < len(domain):
            ok, idx = _parse(idx)
            if not ok:
                return False
        return True

    def _matching_records(self, domain, order=None):
        if order and (";" in order or "--" in order):
            raise ValueError(f"Unsafe order clause reached ORM: {order}")
        rows = [r for r in self._records.values() if self._eval_domain(r, domain or [])]
        if order:
            clauses = [c.strip() for c in order.split(",") if c.strip()]
            for clause in reversed(clauses):
                parts = clause.split()
                fname = parts[0]
                desc = len(parts) > 1 and parts[1].lower() == "desc"
                rows.sort(key=lambda r: (r.get(fname) is False or r.get(fname) is None, r.get(fname) or 0), reverse=desc)
        else:
            rows.sort(key=lambda r: r["id"])
        return rows

    def search_count(self, domain=None):
        return len(self._matching_records(domain))

    def search(self, domain=None, limit=None, order=None):
        rows = self._matching_records(domain, order=order)
        if limit:
            rows = rows[:limit]
        return FakeRecordset(self, [FakeRecord(self, r["id"], r) for r in rows])

    def search_read(self, domain=None, fields=None, limit=None, order=None):
        rows = self._matching_records(domain, order=order)
        if limit:
            rows = rows[:limit]
        out = []
        for r in rows:
            item = {"id": r["id"]}
            for f in (fields or []):
                item[f] = r.get(f, False)
            out.append(item)
        return out

    def browse(self, rec_id):
        if isinstance(rec_id, int) and rec_id in self._records:
            return FakeRecord(self, rec_id, self._records[rec_id])
        return FakeRecordset(self, [])

    def create(self, vals):
        rid = self._next_id
        self._next_id += 1
        data = dict(vals)
        data["id"] = rid
        data.setdefault("create_date", datetime.datetime(2026, 12, 5, 10, 0, 0))
        data.setdefault("write_date", datetime.datetime(2026, 12, 5, 10, 0, 0))
        data.setdefault("display_name", data.get("name") or f"#{rid}")
        self._records[rid] = data
        return FakeRecord(self, rid, data)

    def _read_group(self, domain, groupby, aggregates, limit=None):
        if self._empty_read_group:
            return []
        rows = self._matching_records(domain)
        if not groupby:
            if not rows:
                return []
            res = []
            for agg in aggregates:
                if agg == "__count":
                    res.append(len(rows))
                else:
                    fname, fn = agg.split(":")
                    vals = [float(r.get(fname) or 0.0) for r in rows]
                    if fn == "sum":
                        res.append(sum(vals))
                    elif fn == "avg":
                        res.append(sum(vals) / len(vals))
                    elif fn == "min":
                        res.append(min(vals))
                    elif fn == "max":
                        res.append(max(vals))
            return [tuple(res)]

        gb = groupby[0]
        gb_field, gb_gran = (gb.split(":", 1) + [""])[:2]
        buckets = {}
        for r in rows:
            val = r.get(gb_field, False)
            if gb_gran and isinstance(val, (datetime.date, datetime.datetime)):
                if gb_gran == "year":
                    key = datetime.date(val.year, 1, 1)
                elif gb_gran == "month":
                    key = datetime.date(val.year, val.month, 1)
                else:
                    key = val
            elif isinstance(val, tuple) and len(val) == 2:
                key = types.SimpleNamespace(id=val[0], display_name=val[1])
            else:
                key = val
            # group by hashable representation
            hkey = key.id if hasattr(key, "id") else key
            buckets.setdefault(hkey, (key, []))[1].append(r)

        out = []
        for _hkey, (gobj, grp_rows) in buckets.items():
            entry = [gobj]
            for agg in aggregates:
                if agg == "__count":
                    entry.append(len(grp_rows))
                else:
                    fname, _fn = agg.split(":")
                    entry.append(sum(float(x.get(fname) or 0.0) for x in grp_rows))
            out.append(tuple(entry))
        return out[:limit] if limit else out


class FakeICP:
    def __init__(self, initial=None):
        self.store = dict(initial or {})

    def sudo(self):
        return self

    def get_str(self, key):
        return self.store.get(key, "")

    def set_str(self, key, value):
        self.store[key] = value


class FakeUser:
    def __init__(self, uid=2, name="Admin", groups=None):
        self.id = uid
        self.name = name
        self._groups = set(groups or {"base.group_user", "base.group_system"})

    def has_group(self, xmlid):
        return xmlid in self._groups

    def has_groups(self, groups_str):
        parts = [g.strip() for g in groups_str.split(",") if g.strip()]
        neg = [g[1:].strip() for g in parts if g.startswith("!")]
        pos = [g for g in parts if not g.startswith("!")]
        if any(g in self._groups for g in neg):
            return False
        return any(g in self._groups for g in pos) if pos else True


class FakeEnv(dict):
    def __init__(self, user=None, company_name="Test Corp"):
        super().__init__()
        self.user = user or FakeUser()
        self.company = types.SimpleNamespace(id=1, name=company_name)


def _load_engine_classes():
    """Dynamically load ai_copilot_session.py and ai_copilot_engine.py with isolated fake odoo stubs."""
    odoo_mod = types.ModuleType("odoo")
    api_mod = types.ModuleType("odoo.api")
    api_mod.model = lambda fn: fn
    api_mod.depends = lambda *args: (lambda fn: fn)

    fields_mod = types.ModuleType("odoo.fields")

    class _FieldFactory:
        def __init__(self, *args, **kwargs):
            self.args = args
            self.kwargs = kwargs

    for fname in ("Char", "Integer", "Boolean", "Text", "Selection", "Many2one", "One2many"):
        setattr(fields_mod, fname, _FieldFactory)

    class _DatetimeHelper:
        @staticmethod
        def now():
            return datetime.datetime(2026, 12, 5, 12, 0, 0)

        @staticmethod
        def to_string(dt):
            if isinstance(dt, datetime.datetime):
                return dt.strftime("%Y-%m-%d %H:%M:%S")
            if isinstance(dt, datetime.date):
                return dt.isoformat()
            return str(dt or "")

        def __call__(self, *args, **kwargs):
            return _FieldFactory(*args, **kwargs)

    fields_mod.Datetime = _DatetimeHelper()

    models_mod = types.ModuleType("odoo.models")

    class BaseFakeOdooModel:
        pass

    models_mod.Model = BaseFakeOdooModel
    models_mod.AbstractModel = BaseFakeOdooModel

    exceptions_mod = types.ModuleType("odoo.exceptions")
    exceptions_mod.AccessError = FakeAccessError
    exceptions_mod.UserError = FakeUserError

    odoo_mod.api = api_mod
    odoo_mod.fields = fields_mod
    odoo_mod.models = models_mod
    odoo_mod.exceptions = exceptions_mod
    odoo_mod._ = lambda s: s

    saved = {}
    targets = {
        "odoo": odoo_mod,
        "odoo.api": api_mod,
        "odoo.fields": fields_mod,
        "odoo.models": models_mod,
        "odoo.exceptions": exceptions_mod,
    }
    if requests is None:
        req_mod = types.ModuleType("requests")
        req_exc_mod = types.ModuleType("requests.exceptions")

        class _RequestException(Exception):
            pass

        class _Timeout(_RequestException):
            pass

        req_exc_mod.RequestException = _RequestException
        req_exc_mod.Timeout = _Timeout
        req_mod.exceptions = req_exc_mod
        req_mod.post = lambda *args, **kwargs: None
        targets["requests"] = req_mod
        targets["requests.exceptions"] = req_exc_mod

    for k, v in targets.items():
        saved[k] = sys.modules.get(k)
        sys.modules[k] = v

    try:
        sess_spec = importlib.util.spec_from_file_location("_test_ai_copilot_session", SESSION_PATH)
        sess_mod = importlib.util.module_from_spec(sess_spec)
        sess_spec.loader.exec_module(sess_mod)

        eng_spec = importlib.util.spec_from_file_location("_test_ai_copilot_engine", ENGINE_PATH)
        eng_mod = importlib.util.module_from_spec(eng_spec)
        eng_spec.loader.exec_module(eng_mod)
        return eng_mod, sess_mod
    finally:
        for k, old in saved.items():
            if old is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = old


ENG_MOD, SESS_MOD = _load_engine_classes()
EngineCls = ENG_MOD.AiCopilotEngine
TimeoutErrorCls = requests.exceptions.Timeout if requests is not None else ENG_MOD.requests.exceptions.Timeout


def make_engine(is_admin=True, extra_models=None, empty_read_group=False):
    groups = {"base.group_user", "base.group_system"} if is_admin else {"base.group_user"}
    user = FakeUser(uid=2 if is_admin else 7, name="Admin" if is_admin else "Staff", groups=groups)
    env = FakeEnv(user=user)
    env["ir.config_parameter"] = FakeICP()

    session_model = FakeModel(
        env,
        "ai.copilot.session",
        "AI Copilot Session",
        {
            "name": FakeField("name", "char"),
            "user_id": FakeField("user_id", "many2one", comodel_name="res.users"),
            "context_model": FakeField("context_model", "char"),
            "context_res_id": FakeField("context_res_id", "integer"),
            "context_page_title": FakeField("context_page_title", "char"),
            "write_date": FakeField("write_date", "datetime"),
            "message_count": FakeField("message_count", "integer", store=False),
        },
    )
    message_model = FakeModel(
        env,
        "ai.copilot.message",
        "AI Copilot Message",
        {
            "session_id": FakeField("session_id", "many2one", comodel_name="ai.copilot.session"),
            "role": FakeField("role", "selection"),
            "content": FakeField("content", "text"),
            "response_mode": FakeField("response_mode", "selection"),
            "latency_ms": FakeField("latency_ms", "integer"),
        },
    )
    env["ai.copilot.session"] = session_model
    env["ai.copilot.message"] = message_model

    partner_model = FakeModel(
        env,
        "res.partner",
        "Contact",
        {
            "name": FakeField("name", "char"),
            "display_name": FakeField("display_name", "char"),
            "email": FakeField("email", "char"),
            "secret_notes": FakeField("secret_notes", "char"),
            "api_token": FakeField("api_token", "char"),
            "internal_cost": FakeFieldWithIsAccessible("internal_cost", "float", groups="base.group_system"),
            "category_id": FakeField("category_id", "many2many", comodel_name="res.partner.category"),
        },
        records=[
            {
                "id": 10,
                "name": "PT Amanah",
                "email": "amanah@example.com",
                "secret_notes": "TOP_SECRET",
                "api_token": "tok_999",
                "internal_cost": 500.0,
                "category_id": [1, 2],
            },
            {
                "id": 11,
                "name": "CV Berkah",
                "email": "berkah@example.com",
                "secret_notes": "SECRET_2",
                "api_token": "tok_888",
                "internal_cost": 900.0,
                "category_id": [],
            },
        ],
    )
    cat_model = FakeModel(
        env,
        "res.partner.category",
        "Partner Tags",
        {"name": FakeField("name", "char"), "display_name": FakeField("display_name", "char")},
        records=[{"id": 1, "name": "VIP"}, {"id": 2, "name": "Donor"}],
    )
    sale_line_model = FakeModel(
        env,
        "sale.order.line",
        "Sales Order Line",
        {"name": FakeField("name", "char"), "display_name": FakeField("display_name", "char")},
        records=[{"id": 101, "name": "Produk A x2"}, {"id": 102, "name": "Produk B x1"}],
    )
    sale_model = FakeModel(
        env,
        "sale.order",
        "Sales Order",
        {
            "name": FakeField("name", "char"),
            "display_name": FakeField("display_name", "char"),
            "partner_id": FakeField("partner_id", "many2one", comodel_name="res.partner"),
            "date_order": FakeField("date_order", "date"),
            "amount_total": FakeField("amount_total", "monetary"),
            "state": FakeField("state", "selection", selection=[("draft", "Quotation"), ("sale", "Sales Order")]),
            "note": FakeField("note", "html"),
            "order_line": FakeField("order_line", "one2many", comodel_name="sale.order.line"),
            "computed_unstored": FakeField("computed_unstored", "float", store=False),
        },
        records=[
            {
                "id": 1,
                "name": "SO001",
                "partner_id": (10, "PT Amanah"),
                "date_order": datetime.date(2026, 11, 10),
                "amount_total": 1500000.0,
                "state": "sale",
                "note": "<p>Catatan <b>penting</b></p>",
                "order_line": [101, 102],
            },
            {
                "id": 2,
                "name": "SO002",
                "partner_id": (11, "CV Berkah"),
                "date_order": datetime.date(2026, 12, 5),
                "amount_total": 2500000.0,
                "state": "draft",
                "note": "<p>Draft order</p>",
                "order_line": [],
            },
        ],
        empty_read_group=empty_read_group,
    )

    env["res.partner"] = partner_model
    env["res.partner.category"] = cat_model
    env["sale.order.line"] = sale_line_model
    env["sale.order"] = sale_model
    env["ir.config_parameter_dummy"] = None
    env.pop("ir.config_parameter_dummy", None)
    # Blocked models intentionally present in env to test blocking
    env["res.users.apikeys"] = FakeModel(
        env,
        "res.users.apikeys",
        "API Keys",
        {"name": FakeField("name", "char"), "key": FakeField("key", "char")},
        records=[{"id": 1, "name": "Secret Key", "key": "xyz"}],
    )
    env["ir.model"] = FakeModel(
        env,
        "ir.model",
        "Models",
        {"model": FakeField("model", "char"), "name": FakeField("name", "char"), "transient": FakeField("transient", "boolean")},
        records=[
            {"id": 1, "model": "res.partner", "name": "Contact", "transient": False},
            {"id": 2, "model": "sale.order", "name": "Sales Order", "transient": False},
            {"id": 3, "model": "ir.config_parameter", "name": "System Parameters", "transient": False},
            {"id": 4, "model": "res.users.apikeys", "name": "User API Keys", "transient": False},
        ],
    )
    if extra_models:
        for k, v in extra_models.items():
            env[k] = v

    engine = EngineCls()
    engine.env = env
    return engine


# ---------------------------------------------------------------------------
# 1. Security Tests
# ---------------------------------------------------------------------------
def test_blocked_models_rejected_everywhere():
    engine = make_engine(is_admin=True)
    for m in ("ir.config_parameter", "res.users.apikeys", "ai.copilot.session", "ai.copilot.message"):
        assert "error" in engine._tool_get_model_schema(m)
        assert "error" in engine._tool_query_records(m)
        assert "error" in engine._tool_aggregate_records(m)
        assert "error" in engine._tool_get_record_detail(m, 1)
        snap = engine._build_page_context_snapshot({"model": m, "res_id": 1})
        assert "snapshot_note" in snap

    listed = engine._tool_list_installed_models("")
    model_names = {x["model"] for x in listed["models"]}
    assert "res.users.apikeys" not in model_names
    assert "ir.config_parameter" not in model_names
    assert "sale.order" in model_names


def test_sensitive_fields_and_group_permissions_redacted():
    staff_engine = make_engine(is_admin=False)
    schema = staff_engine._tool_get_model_schema("res.partner")
    names = {f["name"] for f in schema["fields"]}
    assert "name" in names
    assert "email" in names
    assert "secret_notes" not in names
    assert "api_token" not in names
    assert "internal_cost" not in names

    q = staff_engine._tool_query_records(
        "res.partner",
        fields_list=["name", "secret_notes", "api_token", "internal_cost"],
    )
    rec = q["records"][0]
    assert "secret_notes" not in rec
    assert "api_token" not in rec
    assert "internal_cost" not in rec

    detail = staff_engine._tool_get_record_detail("res.partner", 10)
    assert "secret_notes" not in detail["fields"]
    assert "api_token" not in detail["fields"]
    assert "internal_cost" not in detail["fields"]


def test_order_and_domain_validation():
    engine = make_engine(is_admin=False)
    sale_model = engine.env["sale.order"]
    partner_model = engine.env["res.partner"]

    assert engine._validate_order(sale_model, "amount_total desc, id asc") == "amount_total desc, id asc"
    assert engine._validate_order(sale_model, "amount_total DESC nulls last") == "amount_total desc nulls last"
    assert engine._validate_order(sale_model, "id desc; DROP TABLE res_users--") == ""
    assert engine._validate_order(sale_model, "computed_unstored desc") == ""
    assert engine._validate_order(partner_model, "internal_cost desc") == ""
    assert engine._validate_order(partner_model, "api_token asc") == ""

    # Domain drops invalid ops, sensitive fields, inaccessible fields, and repairs dangling '|'
    dom = engine._normalize_domain(
        ["|", ("api_token", "=", "tok_999"), ("name", "ilike", "Amanah"), ("name", "evil_op", "x")],
        Model=partner_model,
    )
    assert dom == [("name", "ilike", "Amanah")]

    valid_or = engine._normalize_domain(
        ["|", ("name", "ilike", "Amanah"), ("email", "ilike", "example")],
        Model=partner_model,
    )
    assert valid_or == ["|", ("name", "ilike", "Amanah"), ("email", "ilike", "example")]


def test_config_access_control_and_endpoint_validation():
    staff = make_engine(is_admin=False)
    with pytest.raises(FakeAccessError):
        staff.save_copilot_config("https://api.openai.com/v1/chat/completions", "gpt-4o-mini")
    with pytest.raises(FakeAccessError):
        staff.test_copilot_connection()

    admin = make_engine(is_admin=True)
    for bad in ("file:///etc/passwd", "ftp://internal/v1", "not-a-url", "http://"):
        with pytest.raises(FakeUserError):
            admin._validate_endpoint_url(bad)

    assert admin._validate_endpoint_url("http://localhost:11434/v1/chat/completions") == "http://localhost:11434/v1/chat/completions"
    cfg = admin.save_copilot_config(
        "https://api.openai.com/v1/chat/completions",
        "gpt-4o",
        api_key="sk-secret-1234567890",
        max_tool_loops=99,
        timeout=5,
        response_language="en",
        custom_instructions="  Always cite record IDs.  ",
    )
    assert cfg["max_tool_loops"] == 8
    assert cfg["timeout"] == 10
    assert cfg["response_language"] == "en"
    assert cfg["custom_instructions"] == "Always cite record IDs."
    assert cfg["has_api_key"] is True
    assert "sk-secret-1234567890" not in cfg["masked_api_key"]


# ---------------------------------------------------------------------------
# 2. ORM Tool Tests
# ---------------------------------------------------------------------------
def test_query_aggregate_and_record_detail_tools():
    engine = make_engine(is_admin=True)
    refs = []
    q = engine._tool_query_records(
        "sale.order",
        domain=[["state", "=", "sale"]],
        fields_list=["name", "note", "amount_total"],
        order="amount_total desc",
        referenced_records=refs,
    )
    assert q["total_matching_count"] == 1
    assert q["records"][0]["note"] == "Catatan penting"
    assert len(refs) == 1 and refs[0]["key"] == "sale.order:1"

    agg = engine._tool_aggregate_records("sale.order", groupby_field="date_order:month")
    assert agg["total_count"] == 2
    assert agg["sum"] == 4000000.0
    assert agg["grouped_by"] == "date_order:month"
    assert {g["group"] for g in agg["groups"]} == {"2026-11-01", "2026-12-01"}

    # Empty read_group should not crash
    empty_engine = make_engine(is_admin=True, empty_read_group=True)
    agg_empty = empty_engine._tool_aggregate_records("sale.order")
    assert "sum" not in agg_empty

    # Record detail includes one2many summary & per-field fallback when batch read fails
    detail = engine._tool_get_record_detail("sale.order", 1)
    assert "order_line" in detail["related_lines"]
    assert detail["related_lines"]["order_line"]["count"] == 2
    assert detail["related_lines"]["order_line"]["items"] == ["Produk A x2", "Produk B x1"]

    engine.env["sale.order"]._broken_fields.add("note")
    detail_fallback = engine._tool_get_record_detail("sale.order", 1)
    assert detail_fallback["fields"]["name"] == "SO001"
    assert "note" not in detail_fallback["fields"]


def test_knowledge_base_and_erp_summary_universal():
    engine = make_engine(is_admin=True)
    # Neither Second Brain nor Knowledge installed
    kb_none = engine._tool_search_knowledge_base("SOP")
    assert "error" in kb_none

    # Add both Knowledge Article and Second Brain Document
    engine.env["second.brain.document"] = FakeModel(
        engine.env,
        "second.brain.document",
        "Second Brain",
        {
            "name": FakeField("name", "char"),
            "folder": FakeField("folder", "char"),
            "doc_type": FakeField("doc_type", "char"),
            "program_code": FakeField("program_code", "char"),
            "tags": FakeField("tags", "char"),
            "content_raw": FakeField("content_raw", "text"),
        },
        records=[
            {"id": 5, "name": "SOP Penyaluran", "folder": "SOP", "doc_type": "sop", "tags": "zakat", "content_raw": "Panduan SOP"},
        ],
    )
    engine.env["knowledge.article"] = FakeModel(
        engine.env,
        "knowledge.article",
        "Knowledge Article",
        {
            "name": FakeField("name", "char"),
            "body": FakeField("body", "html"),
            "category": FakeField("category", "char"),
        },
        records=[
            {"id": 9, "name": "SOP Pengadaan Barang", "body": "<p>Langkah <b>pengadaan</b> resmi.</p>", "category": "workspace"},
        ],
    )
    refs = []
    kb_both = engine._tool_search_knowledge_base("SOP", limit=5, referenced_records=refs)
    assert kb_both["count"] == 2
    assert {d["model"] for d in kb_both["documents"]} == {"second.brain.document", "knowledge.article"}
    assert kb_both["documents"][1]["excerpt"] == "Langkah pengadaan resmi."

    caps = engine.get_installed_capabilities()
    assert caps["has_sale"] is True
    assert caps["has_knowledge"] is True
    assert caps["has_second_brain"] is True
    assert caps["has_zakat_waqf"] is False

    summary = engine._tool_get_erp_quick_summary()["erp_summary"]
    assert "sale.order" in summary
    assert summary["sale.order"]["total_amount"] == 4000000.0
    assert "knowledge.article" in summary


# ---------------------------------------------------------------------------
# 3. LLM Loop, Multi-Provider Parsing & Connection Test
# ---------------------------------------------------------------------------
def test_parse_llm_response_sse_and_think_blocks():
    engine = make_engine(is_admin=True)
    assert engine._extract_message_text("<think>internal reasoning</think>\nFinal Answer") == "Final Answer"
    assert engine._extract_message_text([{"type": "text", "text": "Part 1"}, {"type": "output_text", "text": "Part 2"}]) == "Part 1\nPart 2"

    sse_payload = "\n".join([
        'data: {"choices":[{"delta":{"content":"Halo "}}]}',
        'data: {"choices":[{"delta":{"content":"Dunia","tool_calls":[{"index":0,"id":"c1","function":{"name":"query_records","arguments":"{\\"model_name\\":"}}]}}]}',
        'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"sale.order\\"}"}}]}}]}',
        "data: [DONE]",
    ])
    mock_resp = MagicMock()
    mock_resp.json.side_effect = ValueError("Not raw json")
    mock_resp.text = sse_payload

    parsed = engine._parse_llm_response(mock_resp)
    msg = parsed["choices"][0]["message"]
    assert msg["content"] == "Halo Dunia"
    assert msg["tool_calls"][0]["function"]["name"] == "query_records"
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {"model_name": "sale.order"}


def test_agent_loop_tool_calls_synthesis_and_fallbacks():
    engine = make_engine(is_admin=True)
    engine.save_copilot_config(
        "https://api.openai.com/v1/chat/completions",
        "gpt-4o-mini",
        api_key="sk-valid-key-123456",
        max_tool_loops=1,
        response_language="en",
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
                    "function": {"name": "aggregate_records", "arguments": json.dumps({"model_name": "sale.order"})},
                }],
            }
        }]
    }
    synth_resp = MagicMock()
    synth_resp.status_code = 200
    synth_resp.json.return_value = {
        "choices": [{"message": {"role": "assistant", "content": "<think>calc</think>Total sales: 4,000,000"}}]
    }

    with patch.object(ENG_MOD.requests, "post", side_effect=[tool_resp, synth_resp]) as mocked_post:
        res = engine.ask_copilot(
            "Total sales?",
            page_context={"model": "sale.order", "view_type": "list", "page_title": "Sales Orders"},
        )
    assert res["message"]["response_mode"] == "llm"
    assert res["message"]["content"] == "Total sales: 4,000,000"
    assert "aggregate_records(sale.order)" in res["message"]["tools_used"]
    # Verify system prompt respected English instruction
    sys_msg = mocked_post.call_args_list[0].kwargs["json"]["messages"][0]["content"]
    assert "structured English" in sys_msg

    # Timeout fallback
    with patch.object(ENG_MOD.requests, "post", side_effect=TimeoutErrorCls("timed out")):
        fb = engine.ask_copilot(
            "Check again",
            session_id=res["session_id"],
            page_context={"model": "sale.order", "view_type": "list", "page_title": "Sales Orders"},
        )
    assert fb["message"]["response_mode"] == "fallback"
    assert "Timeout" in fb["message"]["fallback_reason"]
    assert "Local Fallback" in fb["message"]["content"]


def test_connection_test_pass_and_fail():
    engine = make_engine(is_admin=True)
    # Missing API key
    res_no_key = engine.test_copilot_connection()
    assert res_no_key["ok"] is False

    engine.save_copilot_config("https://api.openai.com/v1/chat/completions", "gpt-4o-mini", api_key="sk-test-123456")

    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.json.return_value = {"choices": [{"message": {"content": "OK"}}]}
    with patch.object(ENG_MOD.requests, "post", return_value=ok_resp):
        res_ok = engine.test_copilot_connection()
    assert res_ok["ok"] is True
    assert res_ok["status_code"] == 200

    bad_resp = MagicMock()
    bad_resp.status_code = 401
    bad_resp.text = "Invalid API key"
    with patch.object(ENG_MOD.requests, "post", return_value=bad_resp):
        res_bad = engine.test_copilot_connection()
    assert res_bad["ok"] is False
    assert res_bad["status_code"] == 401


# ---------------------------------------------------------------------------
# 4. Session Lifecycle Tests
# ---------------------------------------------------------------------------
def test_session_management_and_prior_history_exclusion():
    engine = make_engine(is_admin=True)
    s1 = engine.create_new_session({"page_title": "Sales", "model": "sale.order"})
    sid1 = s1["session_id"]

    renamed = engine.rename_session(sid1, "Diskusi Sales")
    assert renamed["session_name"] == "Diskusi Sales"

    # First ask runs in fallback (no api key), creates user + assistant message
    r1 = engine.ask_copilot("Pertanyaan 1", session_id=sid1)
    assert r1["message"]["response_mode"] == "fallback"

    # Configure LLM and ask second question; verify prior_msgs excludes current user prompt!
    engine.save_copilot_config("https://api.openai.com/v1/chat/completions", "gpt-4o-mini", api_key="sk-1234567890")
    ok_resp = MagicMock()
    ok_resp.status_code = 200
    ok_resp.json.return_value = {"choices": [{"message": {"content": "Jawaban 2"}}]}
    with patch.object(ENG_MOD.requests, "post", return_value=ok_resp) as mocked_post:
        engine.ask_copilot("Pertanyaan 2", session_id=sid1)

    sent_msgs = mocked_post.call_args.kwargs["json"]["messages"]
    user_contents = [m["content"] for m in sent_msgs if m["role"] == "user"]
    assert user_contents == ["Pertanyaan 1", "Pertanyaan 2"]

    cleared = engine.clear_session_messages(sid1)
    assert cleared["messages"] == []

    after_del = engine.delete_session(sid1)
    assert after_del["session_id"] != sid1
