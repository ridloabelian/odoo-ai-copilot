# Odoo AI Page Copilot (`odoo_ai_copilot`)

**Context-Aware AI Assistant on Every Page for Odoo 20 (Community & Enterprise)**

`odoo_ai_copilot` brings an enterprise-grade, context-aware AI Copilot to every screen of your Odoo 20 ERP. Embedded in the top navigation bar (**✨ Tanya AI** / `Alt+A`), as a floating quick-trigger button, and as a full-page **AI Copilot Studio** workspace, it automatically understands which page, model, and record you are viewing and safely queries live database records via autonomous **ORM Function Calling**.

---

## ✨ Key Features (v20.0.2.0.0)

1. **Every-Page Systray, Slide-Over Drawer (`Alt + A`), & Interactive Studio**
   - Accessible from any list view, form view, kanban board, dashboard, or client action.
   - **AI Copilot Studio** includes a direct prompt bar, live LLM status indicator, recent conversation launcher, and capability-adapted quick prompts.
   - Full Light Mode and Dark Mode (`body.o_dark_mode`) support.
2. **Real-Time Page Context Awareness**
   - Automatically detects active Odoo model (`res_model`), active record (`res_id`, including Form View pager navigation), view type, and active domain filter.
   - Adapts 1-click quick prompt suggestions dynamically based on installed modules (Sales, CRM, Accounting, Knowledge, Zakat/Waqf, Second Brain, etc.).
3. **Universal ERP & Knowledge Base ORM Tools**
   - `list_installed_models`: Discovers installed Odoo models matching keywords.
   - `get_model_schema`: Inspects accessible fields, types, selection options, and relations.
   - `query_records`: Executes filtered, safely ordered `search_read` queries with HTML cleanup.
   - `aggregate_records`: Computes `COUNT`, `SUM`, `AVG`, `MIN`, `MAX`, and grouped breakdowns (including date granularity like `date:month` or `create_date:year`).
   - `get_record_detail`: Inspects accessible record fields plus concise `one2many`/`many2many` relation summaries (`related_lines`).
   - `search_knowledge_base`: Searches both **Odoo Knowledge** (`knowledge.article`) and **Second Brain** (`second.brain.document`).
   - `get_erp_quick_summary`: Generates an executive snapshot across installed standard Odoo ERP and specialized modules.
4. **Security Hardening**
   - **Per-User Session Isolation**: `security/ir.access.csv` restricts `ai.copilot.session` and `ai.copilot.message` records to each user (`[('user_id', '=', user.id)]`), while administrators (`base.group_system`) retain full audit access.
   - **Blocked Sensitive System Models**: Denies AI tool access to credential and configuration models (`ir.config_parameter`, `res.users.apikeys`, `auth_totp.device`, `ir.mail_server`, `payment.provider`, `payment.token`, etc.).
   - **Field-Level Redaction & Access Checks**: Strips sensitive field patterns (`password`, `secret`, `token`, `api_key`, `hash`, etc.) and enforces Odoo field-level group restrictions (`is_accessible` / `groups`).
   - **Strict Domain, Order & URL Validation**: Rejects unsafe `order` clauses, unknown domain operators, and non-`http(s)://` LLM endpoints.
   - **XSS-Safe Markdown Renderer**: Escapes raw HTML, isolates fenced code blocks & tables before inline formatting, and blocks unsafe link schemes (`javascript:`, `data:`).
5. **Session Switcher, Diagnostics & Multi-Provider Support**
   - Switch between recent chat sessions, clear messages, or delete sessions directly inside the drawer.
   - 1-click copy button, latency badge, and transparent `Local Fallback` indicator when the external LLM endpoint is offline or unconfigured.
   - Built-in **Test Koneksi** diagnostic button in the Admin Settings panel.
   - Compatible with **OpenAI**, **Google Gemini**, **Anthropic (via OpenAI-compatible proxy)**, **9router**, **OpenRouter**, **Groq**, and local **Ollama** (including chunked SSE responses and `<think>` block cleanup).

---

## 🚀 Installation

1. Clone `odoo_ai_copilot` into your Odoo `addons` directory:
   ```bash
   git clone https://github.com/ridloabelian/odoo-ai-copilot.git odoo_ai_copilot
   ```
2. Install or upgrade the module via Odoo CLI or Apps menu:
   ```bash
   odoo -d <your_database> -i odoo_ai_copilot --stop-after-init
   ```
3. Configure settings via the **⚙️ Settings** icon in the AI Copilot drawer (or via `ir.config_parameter` / environment variables):

| `ir.config_parameter` Key | Environment Variable Fallback | Default | Description |
| --- | --- | --- | --- |
| `odoo_ai_copilot.api_endpoint` | `ODOO_AI_COPILOT_ENDPOINT` | `https://api.openai.com/v1/chat/completions` | OpenAI-compatible chat completions URL (`http://` or `https://`) |
| `odoo_ai_copilot.model_name` | `ODOO_AI_COPILOT_MODEL` | `gpt-4o-mini` | Model or router combo identifier |
| `odoo_ai_copilot.api_key` | `ODOO_AI_COPILOT_API_KEY` | `""` | Provider API key (stored server-side, masked in UI) |
| `odoo_ai_copilot.max_tool_loops` | — | `4` | Max autonomous tool-calling iterations (`1`–`8`) |
| `odoo_ai_copilot.timeout` | `ODOO_AI_COPILOT_TIMEOUT` | `45` | Request timeout in seconds (`10`–`120`) |
| `odoo_ai_copilot.response_language` | — | `id` | Preferred response language (`id`, `en`, or `auto`) |
| `odoo_ai_copilot.custom_instructions` | — | `""` | Optional organization-specific instructions appended to the system prompt |

---

## 🧪 Automated Testing

Run standalone backend unit tests (no Odoo server required):
```bash
pytest tests/test_engine_unit.py -v
```

Run standalone frontend utility unit tests:
```bash
node --test tests/test_frontend.mjs
```

Run full Odoo integration tests inside an Odoo 20 environment:
```bash
odoo -d <test_db> -i odoo_ai_copilot --test-enable --test-tags /odoo_ai_copilot --stop-after-init
```

---

## 📄 License

Licensed under **LGPL-3.0 or later** (`LGPL-3`).
