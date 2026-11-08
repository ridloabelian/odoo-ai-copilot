# Odoo AI Page Copilot (`odoo_ai_copilot`)

**Context-Aware AI Assistant on Every Page for Odoo 20 (Community & Enterprise)**

`odoo_ai_copilot` brings an enterprise-grade, context-aware AI Copilot to every screen of your Odoo 20 ERP. Unlike basic WYSIWYG text generators, this module embeds a slide-over assistant in the top navigation bar (**✨ Tanya AI** / `Alt+A`) that automatically understands which page, model, and record you are viewing, and safely queries real database data using autonomous **ORM Function Calling**.

---

## ✨ Key Features

1. **Every-Page Systray & Slide-Over Drawer (`Alt + A`)**
   - Accessible from any list view, form view, kanban board, dashboard, or custom client action.
   - Supports both Light Mode and Dark Mode (`body.o_dark_mode`).
2. **Real-Time Page Context Awareness**
   - Automatically detects the active Odoo model (`res_model`), active record (`res_id`), view type (`list`, `form`, `kanban`, `client_action`), and active domain filter.
   - Dynamically adapts 1-click quick prompt suggestions based on the current page.
3. **Autonomous ORM Tool Calling (Respects User Access Rights)**
   - `list_installed_models`: Discovers installed Odoo models by keyword.
   - `get_model_schema`: Inspects fields, types, and relations of any model before querying.
   - `query_records`: Executes filtered `search_read` queries across any model.
   - `aggregate_records`: Computes `COUNT`, `SUM`, `AVG`, `MIN`, `MAX`, and grouped breakdowns (`GROUP BY`).
   - `get_record_detail`: Inspects all fields of a specific record.
   - `search_knowledge_base`: Searches internal SOPs & knowledge documents (`second.brain.document` when installed).
   - `get_erp_quick_summary`: Generates an executive snapshot across installed modules.
4. **Interactive Deep-Link Record Chips**
   - Every record or document referenced by the AI is displayed as a clickable chip that opens the corresponding Odoo Form View directly.
5. **OpenAI-Compatible Multi-Provider Support**
   - Works out-of-the-box with **OpenAI**, **Google Gemini**, **9router**, **OpenRouter**, **Groq**, **Anthropic (via OpenAI-compatible proxy)**, and local **Ollama**.
   - Includes a built-in local ORM fallback responder if the external LLM endpoint is offline or unconfigured.

---

## 🚀 Installation

1. Copy or clone `odoo_ai_copilot` into your Odoo `addons` directory:
   ```bash
   git clone https://github.com/ridloabelian/odoo-ai-copilot.git odoo_ai_copilot
   ```
2. Install the module via Odoo CLI or Apps menu:
   ```bash
   odoo -d <your_database> -i odoo_ai_copilot --stop-after-init
   ```
3. Configure your LLM Endpoint, Model Name, and API Key directly from the **⚙️ Settings** icon inside the AI Copilot drawer (or via `ir.config_parameter` keys `odoo_ai_copilot.api_endpoint`, `odoo_ai_copilot.model_name`, `odoo_ai_copilot.api_key`).

---

## 📄 License

Licensed under **LGPL-3.0 or later** (`LGPL-3`).
