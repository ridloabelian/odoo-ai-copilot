import test from "node:test";
import assert from "node:assert/strict";

import {
    buildQuickPrompts,
    extractPageContextFromParts,
    formatMarkdownToRawHtml,
    hasPageContextChanged,
} from "../static/src/utils/copilot_utils.js";

test("formatMarkdownToRawHtml escapes XSS and rejects unsafe link schemes", () => {
    const md = [
        '<script>alert("xss")</script>',
        '<img src=x onerror="alert(1)">',
        "Klik [aman](https://odoo.com/docs?a=1&b=2) dan [bahaya](javascript:alert(1)) serta [data](data:text/html,hi).",
    ].join("\n");

    const html = formatMarkdownToRawHtml(md);
    assert.ok(!html.includes("<script>"));
    assert.ok(!html.includes("<img"));
    assert.ok(html.includes("&lt;script&gt;"));
    assert.ok(html.includes('href="https://odoo.com/docs?a=1&amp;b=2"'));
    assert.ok(html.includes('rel="noopener noreferrer"'));
    assert.ok(!html.includes("javascript:"));
    assert.ok(!html.includes("data:text/html"));
});

test("formatMarkdownToRawHtml preserves fenced code blocks untouched", () => {
    const md = [
        "### Contoh Kode",
        "",
        "```python",
        "# Ini bukan heading HTML",
        "def total(a, b):",
        "    # **jangan bold**",
        "",
        "    return a + b",
        "```",
        "",
        "- Item *miring* dan **tebal**",
        "1. Langkah pertama",
        "2. Langkah kedua",
        "",
        "> Catatan penting",
        "---",
    ].join("\n");

    const html = formatMarkdownToRawHtml(md);
    assert.ok(html.includes('<h6 class="fw-bold text-success mt-2 mb-1">Contoh Kode</h6>'));
    assert.ok(
        html.includes(
            "<pre><code># Ini bukan heading HTML\ndef total(a, b):\n    # **jangan bold**\n\n    return a + b</code></pre>"
        )
    );
    assert.ok(!html.includes("<pre><code><h"));
    assert.ok(html.includes('<ul class="ps-3 mb-2"><li>Item <em>miring</em> dan <strong>tebal</strong></li></ul>'));
    assert.ok(html.includes('<ol class="ps-3 mb-2"><li>Langkah pertama</li><li>Langkah kedua</li></ol>'));
    assert.ok(html.includes('<blockquote class="o_ai_blockquote">Catatan penting</blockquote>'));
    assert.ok(html.includes('<hr class="my-2"/>'));
});

test("formatMarkdownToRawHtml renders Markdown tables even without trailing newline", () => {
    const md = [
        "| Modul | Total |",
        "| --- | ---: |",
        "| **Sales** | Rp 1.500.000 |",
        "| CRM | 12 |",
    ].join("\n");

    const html = formatMarkdownToRawHtml(md);
    assert.ok(html.includes('<div class="table-responsive"><table>'));
    assert.ok(html.includes("<thead><tr><th>Modul</th><th>Total</th></tr></thead>"));
    assert.ok(html.includes("<tbody><tr><td><strong>Sales</strong></td><td>Rp 1.500.000</td></tr>"));
    assert.ok(html.includes("<tr><td>CRM</td><td>12</td></tr></tbody>"));
});

test("extractPageContextFromParts handles Odoo 20 URLs, pager navigation, and title cleanup", () => {
    // 1. Standard controller props
    const ctx1 = extractPageContextFromParts({
        ctrl: {
            props: { resModel: "sale.order", resId: 10, domain: [["state", "=", "sale"]] },
            view: { type: "list" },
            displayName: "Sales Orders",
        },
        pathname: "/odoo/sales",
        search: "",
        docTitle: "Sales Orders - Odoo",
    });
    assert.equal(ctx1.model, "sale.order");
    assert.equal(ctx1.res_id, 10);
    assert.equal(ctx1.view_type, "list");
    assert.equal(ctx1.page_title, "Sales Orders");

    // 2. Fallback from /odoo/<model>/<id> path
    const ctx2 = extractPageContextFromParts({
        ctrl: null,
        pathname: "/odoo/m-account.move/42",
        search: "?debug=1",
        docTitle: "INV/2026/0042 - Odoo",
    });
    assert.equal(ctx2.model, "account.move");
    assert.equal(ctx2.res_id, 42);
    assert.equal(ctx2.view_type, "form");
    assert.equal(ctx2.page_title, "INV/2026/0042");
    assert.equal(ctx2.url_path, "/odoo/m-account.move/42?debug=1");

    // 3. Form view pager updates URL ID while stale props hold old ID
    const ctx3 = extractPageContextFromParts({
        ctrl: {
            props: { resModel: "res.partner", resId: 10 },
            state: { resId: 10 },
            view: { type: "form" },
            displayName: "Partner B",
        },
        pathname: "/odoo/res.partner/25",
        docTitle: "Partner B - Amal Produktif ERP",
    });
    assert.equal(ctx3.res_id, 25);
});

test("hasPageContextChanged accurately detects changes", () => {
    const a = { model: "sale.order", res_id: 1, view_type: "form", page_title: "SO1", url_path: "/odoo/sale.order/1", domain: [] };
    const b = { ...a, domain: [] };
    const c = { ...a, res_id: 2 };
    assert.equal(hasPageContextChanged(a, b), false);
    assert.equal(hasPageContextChanged(a, c), true);
});

test("buildQuickPrompts adapts to form, list, and installed module capabilities", () => {
    const formPrompts = buildQuickPrompts({ model: "sale.order", res_id: 7 });
    assert.equal(formPrompts.length, 3);
    assert.ok(formPrompts[0].prompt.includes("sale.order #7"));

    const listPrompts = buildQuickPrompts({ model: "res.partner", res_id: null });
    assert.equal(listPrompts.length, 3);
    assert.ok(listPrompts[0].label.includes("res.partner"));

    const zakatPrompts = buildQuickPrompts({}, { has_zakat_waqf: true, has_second_brain: true });
    assert.deepEqual(
        zakatPrompts.map((p) => p.label),
        ["Ringkasan Eksekutif ERP", "Total Zakat & Wakaf", "Cari SOP di Second Brain"]
    );

    const standardErpPrompts = buildQuickPrompts({}, { has_sale: true, has_knowledge: true });
    assert.deepEqual(
        standardErpPrompts.map((p) => p.label),
        ["Ringkasan Eksekutif ERP", "Ringkasan Penjualan", "Cari Artikel Knowledge"]
    );

    const minimalPrompts = buildQuickPrompts({}, {});
    assert.deepEqual(
        minimalPrompts.map((p) => p.label),
        ["Ringkasan Eksekutif ERP", "Daftar Modul & Data Utama", "Top 5 Partner / Kontak"]
    );
});
