# -*- coding: utf-8 -*-
try:
    import odoo  # noqa: F401
except ImportError:
    odoo = None

if odoo is not None:
    from . import test_ai_copilot
