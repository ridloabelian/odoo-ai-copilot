/** @odoo-module **/

export function escapeHtml(str) {
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");
}

function formatInlineMarkdown(rawLine) {
    const inlinePlaceholders = [];
    const storeInline = (html) => {
        const token = `%%AIINLINE_${inlinePlaceholders.length}%%`;
        inlinePlaceholders.push(html);
        return token;
    };

    // 1. Protect inline code spans before bold/italic/link rules
    let text = rawLine.replace(/`([^`\n]+)`/g, (_, code) =>
        storeInline(`<code class="px-1 rounded bg-light text-danger">${code}</code>`)
    );

    // 2. Allow only http(s) links; strip unsafe schemes (javascript:, data:, etc.)
    text = text.replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_, label, url) => {
        const trimmedUrl = url.trim();
        if (/^https?:\/\//i.test(trimmedUrl)) {
            const safeHref = trimmedUrl.replace(/"/g, "&quot;");
            return storeInline(
                `<a href="${safeHref}" target="_blank" rel="noopener noreferrer">${label}</a>`
            );
        }
        return label;
    });

    // 3. Bold & Italic
    text = text
        .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
        .replace(/(^|[^*])\*([^\s*](?:[^*\n]*[^\s*])?)\*(?!\*)/g, "$1<em>$2</em>");

    // 4. Restore inline placeholders
    return text.replace(/%%AIINLINE_(\d+)%%/g, (_, idx) => inlinePlaceholders[Number(idx)] ?? "");
}

export function formatMarkdownToRawHtml(rawText) {
    if (!rawText) {
        return "";
    }

    // 1. Normalize line endings and escape raw HTML tags first for XSS safety
    let html = escapeHtml(String(rawText).replace(/\r\n?/g, "\n"));

    const blockPlaceholders = [];
    const storeBlock = (blockHtml) => {
        const token = `%%AICOPILOT_BLOCK_${blockPlaceholders.length}%%`;
        blockPlaceholders.push(blockHtml);
        return token;
    };

    // 2. Extract fenced code blocks before any heading/bold/list/newline processing
    html = html.replace(/```(?:[^\n`]*)\n([\s\S]*?)```/g, (_, code) => {
        const cleaned = code.replace(/^\n+|\n+$/g, "");
        return `\n${storeBlock(`<pre><code>${cleaned}</code></pre>`)}\n`;
    });

    // 3. Convert Markdown tables and extract into placeholders
    html = html.replace(/((?:^\|.+\|[ \t]*(?:\n|$)){2,})/gm, (tableBlock) => {
        const rows = tableBlock
            .trim()
            .split("\n")
            .map((r) => r.trim())
            .filter((r) => r.startsWith("|") && r.endsWith("|"));
        if (rows.length < 2) {
            return tableBlock;
        }
        let out = '<div class="table-responsive"><table>';
        let inBody = false;
        rows.forEach((row, idx) => {
            const cells = row
                .slice(1, -1)
                .split("|")
                .map((c) => c.trim());
            if (idx === 1 && cells.every((c) => /^[-:\s]+$/.test(c) && c.includes("-"))) {
                return;
            }
            if (idx === 0) {
                out +=
                    "<thead><tr>" +
                    cells.map((c) => `<th>${formatInlineMarkdown(c)}</th>`).join("") +
                    "</tr></thead>";
            } else {
                if (!inBody) {
                    out += "<tbody>";
                    inBody = true;
                }
                out +=
                    "<tr>" +
                    cells.map((c) => `<td>${formatInlineMarkdown(c)}</td>`).join("") +
                    "</tr>";
            }
        });
        if (inBody) {
            out += "</tbody>";
        }
        out += "</table></div>";
        return `\n${storeBlock(out)}\n`;
    });

    // 4. Line-by-line block processing (headings, blockquotes, lists, hr, paragraphs)
    const lines = html.split("\n");
    const processed = [];
    let listType = null; // "ul" | "ol" | null
    let lastWasBlank = false;

    const closeList = () => {
        if (listType) {
            processed.push(`</${listType}>`);
            listType = null;
        }
    };

    for (const line of lines) {
        const trimmed = line.trim();

        if (/^%%AICOPILOT_BLOCK_\d+%%$/.test(trimmed)) {
            closeList();
            processed.push(trimmed);
            lastWasBlank = false;
            continue;
        }

        if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(trimmed)) {
            closeList();
            processed.push('<hr class="my-2"/>');
            lastWasBlank = false;
            continue;
        }

        let headingMatch = null;
        if ((headingMatch = trimmed.match(/^####\s+(.+)$/))) {
            closeList();
            processed.push(`<h6 class="fw-bold mt-2 mb-1">${formatInlineMarkdown(headingMatch[1])}</h6>`);
            lastWasBlank = false;
            continue;
        }
        if ((headingMatch = trimmed.match(/^###\s+(.+)$/))) {
            closeList();
            processed.push(
                `<h6 class="fw-bold text-success mt-2 mb-1">${formatInlineMarkdown(headingMatch[1])}</h6>`
            );
            lastWasBlank = false;
            continue;
        }
        if ((headingMatch = trimmed.match(/^##\s+(.+)$/))) {
            closeList();
            processed.push(
                `<h5 class="fw-bold text-success mt-2 mb-1">${formatInlineMarkdown(headingMatch[1])}</h5>`
            );
            lastWasBlank = false;
            continue;
        }
        if ((headingMatch = trimmed.match(/^#\s+(.+)$/))) {
            closeList();
            processed.push(
                `<h5 class="fw-bold text-success mt-2 mb-1">${formatInlineMarkdown(headingMatch[1])}</h5>`
            );
            lastWasBlank = false;
            continue;
        }

        const quoteMatch = trimmed.match(/^&gt;\s*(.*)$/);
        if (quoteMatch) {
            closeList();
            processed.push(
                `<blockquote class="o_ai_blockquote">${formatInlineMarkdown(quoteMatch[1])}</blockquote>`
            );
            lastWasBlank = false;
            continue;
        }

        const ulMatch = line.match(/^\s*[-*]\s+(.+)$/);
        if (ulMatch) {
            if (listType !== "ul") {
                closeList();
                processed.push('<ul class="ps-3 mb-2">');
                listType = "ul";
            }
            processed.push(`<li>${formatInlineMarkdown(ulMatch[1])}</li>`);
            lastWasBlank = false;
            continue;
        }

        const olMatch = line.match(/^\s*\d+\.\s+(.+)$/);
        if (olMatch) {
            if (listType !== "ol") {
                closeList();
                processed.push('<ol class="ps-3 mb-2">');
                listType = "ol";
            }
            processed.push(`<li>${formatInlineMarkdown(olMatch[1])}</li>`);
            lastWasBlank = false;
            continue;
        }

        if (trimmed === "") {
            closeList();
            if (!lastWasBlank && processed.length > 0) {
                processed.push("<br/>");
                lastWasBlank = true;
            }
            continue;
        }

        closeList();
        processed.push(`<div>${formatInlineMarkdown(line)}</div>`);
        lastWasBlank = false;
    }

    closeList();
    while (processed.length > 0 && processed[processed.length - 1] === "<br/>") {
        processed.pop();
    }

    // 5. Restore code block & table placeholders
    return processed
        .join("")
        .replace(/%%AICOPILOT_BLOCK_(\d+)%%/g, (_, idx) => blockPlaceholders[Number(idx)] ?? "");
}

export function extractPageContextFromParts({ ctrl, pathname = "", search = "", docTitle = "" } = {}) {
    const action = ctrl?.action || {};
    const props = ctrl?.props || {};
    const state = ctrl?.state || ctrl?.currentState || {};

    let model = props.resModel || action.res_model || null;
    let resId = state.resId || props.resId || action.res_id || null;
    let viewType = ctrl?.view?.type || props.type || (action.tag ? "client_action" : null);

    const cleanedDocTitle = String(docTitle || "")
        .replace(/\s*-\s*Amal Produktif ERP.*$/i, "")
        .replace(/\s*-\s*Odoo.*$/i, "")
        .trim();

    const pageTitle =
        ctrl?.displayName ||
        action.display_name ||
        action.name ||
        cleanedDocTitle ||
        "Halaman Aktif";

    // Parse Odoo 20 path routing (/odoo/<model>/<id> or /odoo/<slug>/<id>)
    let urlModel = null;
    let urlResId = null;
    const path = pathname || "";
    if (path.startsWith("/odoo/")) {
        const segments = path.replace(/^\/odoo\//, "").split("/").filter(Boolean);
        for (let i = 0; i < segments.length; i++) {
            const seg = segments[i];
            if (seg.includes(".") && !seg.startsWith("action-")) {
                urlModel = seg.replace(/^m-/, "");
                if (segments[i + 1] && /^\d+$/.test(segments[i + 1])) {
                    urlResId = parseInt(segments[i + 1], 10);
                }
                break;
            }
        }
        if (urlResId === null && segments.length >= 2 && /^\d+$/.test(segments[segments.length - 1])) {
            urlResId = parseInt(segments[segments.length - 1], 10);
        }
    }

    if (!model && urlModel) {
        model = urlModel;
        if (urlResId !== null) {
            resId = urlResId;
            viewType = viewType || "form";
        }
    } else if (model && urlResId !== null && (viewType === "form" || (!resId && urlModel === model))) {
        // On Form View, prefer URL id when pager navigation updates URL before controller props
        if (!urlModel || urlModel === model) {
            resId = urlResId;
        }
    }

    if (typeof resId === "string" && /^\d+$/.test(resId)) {
        resId = parseInt(resId, 10);
    } else if (typeof resId !== "number" || !Number.isFinite(resId)) {
        resId = null;
    }

    const rawDomain = props.domain || action.domain || [];
    const safeDomain = Array.isArray(rawDomain) ? rawDomain : [];

    return {
        page_title: pageTitle,
        model: model || null,
        res_id: resId || null,
        view_type: viewType || null,
        domain: safeDomain,
        url_path: path + (search || ""),
    };
}

export function hasPageContextChanged(prev, next) {
    if (!prev || !next) {
        return prev !== next;
    }
    return (
        prev.model !== next.model ||
        prev.res_id !== next.res_id ||
        prev.view_type !== next.view_type ||
        prev.page_title !== next.page_title ||
        prev.url_path !== next.url_path ||
        JSON.stringify(prev.domain || []) !== JSON.stringify(next.domain || [])
    );
}

export function buildQuickPrompts(pageContext = {}, capabilities = {}) {
    const ctx = pageContext || {};
    if (ctx.model && ctx.res_id) {
        return [
            {
                icon: "fa-file-text-o",
                label: "Ringkas record ini",
                prompt: `Tolong jelaskan dan ringkas seluruh informasi penting dari record ${ctx.model} #${ctx.res_id} di halaman ini.`,
            },
            {
                icon: "fa-check-circle-o",
                label: "Audit kelengkapan data",
                prompt: `Periksa apakah ada field penting yang masih kosong atau perlu ditindaklanjuti pada record ${ctx.model} #${ctx.res_id} ini.`,
            },
            {
                icon: "fa-bar-chart",
                label: "Bandingkan dengan total",
                prompt: `Berapa total keseluruhan data pada model ${ctx.model} dan bagaimana perbandingan record ini?`,
            },
        ];
    }
    if (ctx.model) {
        return [
            {
                icon: "fa-calculator",
                label: `Statistik ${ctx.model}`,
                prompt: `Hitung total jumlah record dan statistik nilai nominal pada model ${ctx.model} di halaman ini.`,
            },
            {
                icon: "fa-list-ol",
                label: "5 Data Teratas",
                prompt: `Tampilkan 5 data teratas beserta detail utamanya dari model ${ctx.model} di halaman ini.`,
            },
            {
                icon: "fa-pie-chart",
                label: "Kelompokkan per Status",
                prompt: `Kelompokkan (group by status/state/kategori) data pada model ${ctx.model} beserta totalnya.`,
            },
        ];
    }

    const prompts = [
        {
            icon: "fa-tachometer",
            label: "Ringkasan Eksekutif ERP",
            prompt: "Berikan ringkasan eksekutif real-time seluruh modul dan data utama yang terinstal di ERP saat ini.",
        },
    ];

    if (capabilities.has_zakat_waqf) {
        prompts.push({
            icon: "fa-heart",
            label: "Total Zakat & Wakaf",
            prompt: "Berapa total penerimaan donasi zakat, penyaluran zakat, ikrar wakaf, dan nilai aset wakaf saat ini?",
        });
    } else if (capabilities.has_sale) {
        prompts.push({
            icon: "fa-shopping-cart",
            label: "Ringkasan Penjualan",
            prompt: "Berikan ringkasan total pesanan penjualan (sale.order), status pesanan, dan 5 order terbaru.",
        });
    } else if (capabilities.has_account) {
        prompts.push({
            icon: "fa-money",
            label: "Ringkasan Jurnal & Faktur",
            prompt: "Berikan ringkasan statistik faktur dan transaksi akuntansi (account.move) berdasarkan statusnya.",
        });
    } else {
        prompts.push({
            icon: "fa-cubes",
            label: "Daftar Modul & Data Utama",
            prompt: "Tampilkan daftar model dan tabel data utama yang tersedia di database Odoo saat ini beserta jumlah record-nya.",
        });
    }

    if (capabilities.has_second_brain) {
        prompts.push({
            icon: "fa-book",
            label: "Cari SOP di Second Brain",
            prompt: "Tampilkan daftar dokumen SOP dan pedoman penting yang ada di Second Brain.",
        });
    } else if (capabilities.has_knowledge) {
        prompts.push({
            icon: "fa-book",
            label: "Cari Artikel Knowledge",
            prompt: "Cari dan tampilkan daftar artikel pedoman atau SOP yang tersedia di Knowledge Base.",
        });
    } else if (capabilities.has_crm) {
        prompts.push({
            icon: "fa-line-chart",
            label: "Pipeline CRM Aktif",
            prompt: "Tampilkan ringkasan pipeline peluang CRM (crm.lead) berdasarkan stage dan estimasi pendapatannya.",
        });
    } else {
        prompts.push({
            icon: "fa-users",
            label: "Top 5 Partner / Kontak",
            prompt: "Tampilkan 5 partner/kontak utama (res.partner) beserta informasi ringkasnya.",
        });
    }

    return prompts;
}
