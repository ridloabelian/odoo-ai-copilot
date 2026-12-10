# -*- coding: utf-8 -*-
{
    "name": "Odoo AI Page Copilot (Context-Aware ERP Assistant)",
    "summary": "Context-Aware AI Assistant on Every Page with Live ORM Tool Calling (Search, Aggregate, Inspect Records & Knowledge Base)",
    "description": """
Odoo AI Page Copilot — Context-Aware AI Assistant for Odoo 20
=============================================================
Brings an intelligent, context-aware AI Copilot to every page of your Odoo ERP:

- **Every-Page Systray & Slide-Over Copilot (`Alt+A`)**: Always accessible from the top navigation bar or floating button.
- **Automatic Page Context Detection**: Automatically detects the active model (`res_model`), active record (`res_id`), view type (`list`, `form`, `kanban`, `client_action`), and active domain filter.
- **Autonomous ORM Tool Calling**: Queries real database records safely across standard Odoo ERP modules (Sales, Purchase, CRM, Accounting, Inventory, Project, HR, Knowledge) and specialized modules (Zakat, Wakaf, LKS, GPER, Second Brain).
- **Security Hardening**: Per-user session isolation, blocked sensitive system models, sensitive field redaction, and strict domain/order validation.
- **Session Switcher & Connection Diagnostics**: Switch or delete past conversations, test LLM provider connectivity, and customize response language or system instructions.
- **OpenAI-Compatible Multi-Provider Support**: Works with OpenAI, Google Gemini, Anthropic (via router), 9router, OpenRouter, Groq, and local Ollama.
    """,
    "version": "20.0.2.0.0",
    "category": "Productivity/AI",
    "author": "Yayasan Amal Produktif Indonesia",
    "website": "https://github.com/ridloabelian/odoo-ai-copilot",
    "license": "LGPL-3",
    "application": True,
    "installable": True,
    "auto_install": False,
    "depends": [
        "base",
        "web",
        "mail",
    ],
    "data": [
        "security/ir.access.csv",
        "data/ir_config_parameter_data.xml",
        "views/ai_copilot_views.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "odoo_ai_copilot/static/src/scss/ai_copilot.scss",
            "odoo_ai_copilot/static/src/utils/copilot_utils.js",
            "odoo_ai_copilot/static/src/components/ai_copilot.js",
            "odoo_ai_copilot/static/src/components/ai_copilot.xml",
        ],
    },
    "images": [
        "static/description/icon.png",
    ],
}
