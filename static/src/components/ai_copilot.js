/** @odoo-module **/

import { Component, markup, onMounted, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

// Shared reactive singleton state across Systray, Floating Drawer & Studio Action
const sharedCopilotState = proxy({
    isOpen: false,
    isExpanded: false,
    loading: false,
    initialized: false,
    showConfig: false,
    sessionId: null,
    sessionName: "Sesi AI Copilot",
    inputPrompt: "",
    messages: [],
    config: {
        endpoint: "",
        model: "gemini-3.8-flash-combo",
        has_api_key: false,
        masked_api_key: "",
        is_admin: false,
    },
    configForm: {
        endpoint: "",
        model: "",
        apiKey: "",
    },
    pageContext: {
        page_title: "Dashboard",
        model: null,
        res_id: null,
        view_type: null,
        domain: [],
        url_path: "",
    },
});

function extractPageContext(actionService) {
    let ctrl = null;
    try {
        ctrl = actionService?.currentController || null;
    } catch {
        ctrl = null;
    }

    const action = ctrl?.action || {};
    const props = ctrl?.props || {};
    const state = ctrl?.state || ctrl?.currentState || {};

    let model = props.resModel || action.res_model || null;
    let resId = state.resId || props.resId || action.res_id || null;
    let viewType = ctrl?.view?.type || props.type || (action.tag ? "client_action" : null);
    let pageTitle =
        ctrl?.displayName ||
        action.display_name ||
        action.name ||
        document.title.replace(/\s*-\s*Amal Produktif ERP.*$/i, "").replace(/\s*-\s*Odoo.*$/i, "") ||
        "Halaman Aktif";

    // Parse URL fallback for Odoo 20 path routing (/odoo/<model>/<id>)
    const path = window.location.pathname || "";
    if (!model && path.startsWith("/odoo/")) {
        const segments = path.replace(/^\/odoo\//, "").split("/").filter(Boolean);
        for (let i = 0; i < segments.length; i++) {
            const seg = segments[i];
            if (seg.includes(".") && !seg.startsWith("action-")) {
                model = seg.replace(/^m-/, "");
                if (segments[i + 1] && /^\d+$/.test(segments[i + 1])) {
                    resId = parseInt(segments[i + 1], 10);
                    viewType = viewType || "form";
                }
                break;
            }
        }
    }

    if (typeof resId === "string" && /^\d+$/.test(resId)) {
        resId = parseInt(resId, 10);
    } else if (typeof resId !== "number") {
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
        url_path: window.location.pathname + window.location.search,
    };
}

function formatMarkdownToHtml(rawText) {
    if (!rawText) {
        return markup("");
    }
    // 1. Escape raw HTML tags first for safety
    let html = String(rawText)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;");

    // 2. Code blocks ```lang ... ```
    html = html.replace(/```(?:\w+)?\n([\s\S]*?)```/g, (_, code) => {
        return `<pre><code>${code.trim()}</code></pre>`;
    });

    // 3. Markdown Tables
    html = html.replace(
        /((?:^\|.+\|\s*\n)+)/gm,
        (tableBlock) => {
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
                if (idx === 1 && cells.every((c) => /^[-:\s]+$/.test(c))) {
                    return;
                }
                if (idx === 0) {
                    out += "<thead><tr>" + cells.map((c) => `<th>${c}</th>`).join("") + "</tr></thead>";
                } else {
                    if (!inBody) {
                        out += "<tbody>";
                        inBody = true;
                    }
                    out += "<tr>" + cells.map((c) => `<td>${c}</td>`).join("") + "</tr>";
                }
            });
            if (inBody) {
                out += "</tbody>";
            }
            out += "</table></div>";
            return out;
        }
    );

    // 4. Headings, Bold, Italic, Inline Code
    html = html
        .replace(/^####\s+(.+)$/gm, '<h6 class="fw-bold mt-2 mb-1">$1</h6>')
        .replace(/^###\s+(.+)$/gm, '<h6 class="fw-bold text-success mt-2 mb-1">$1</h6>')
        .replace(/^##\s+(.+)$/gm, '<h5 class="fw-bold text-success mt-2 mb-1">$1</h5>')
        .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
        .replace(/`([^`\n]+)`/g, '<code class="px-1 rounded bg-light text-danger">$1</code>');

    // 5. Bullet lists & line breaks
    const lines = html.split("\n");
    const processed = [];
    let inList = false;
    for (const line of lines) {
        const bulletMatch = line.match(/^\s*[-*]\s+(.+)$/);
        if (bulletMatch) {
            if (!inList) {
                processed.push('<ul class="ps-3 mb-2">');
                inList = true;
            }
            processed.push(`<li>${bulletMatch[1]}</li>`);
        } else {
            if (inList) {
                processed.push("</ul>");
                inList = false;
            }
            if (line.trim() === "") {
                processed.push("<br/>");
            } else {
                processed.push(`<div>${line}</div>`);
            }
        }
    }
    if (inList) {
        processed.push("</ul>");
    }

    return markup(processed.join(""));
}

// ============================================================================
// 1. Systray Item Component (Top-Right Navbar on Every Page)
// ============================================================================
export class AiCopilotSystray extends Component {
    static template = "odoo_ai_copilot.SystrayItem";
    props = useProps({});

    setup() {
        this.action = useService("action");
        this.uiState = sharedCopilotState;
    }

    toggleCopilot() {
        this.uiState.pageContext = extractPageContext(this.action);
        this.uiState.isOpen = !this.uiState.isOpen;
    }
}

registry.category("systray").add(
    "odoo_ai_copilot.SystrayItem",
    { Component: AiCopilotSystray },
    { sequence: 25 }
);

// ============================================================================
// 2. Floating Panel + Slide-Over Drawer (Mounted Globally via main_components)
// ============================================================================
export class AiCopilotFloatingPanel extends Component {
    static template = "odoo_ai_copilot.FloatingPanel";
    props = useProps({});

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.uiState = sharedCopilotState;

        this._onKeyDown = (ev) => {
            if (ev.altKey && (ev.key === "a" || ev.key === "A")) {
                ev.preventDefault();
                if (this.uiState.isOpen) {
                    this.closeDrawer();
                } else {
                    this.openDrawer();
                }
            } else if (ev.key === "Escape" && this.uiState.isOpen) {
                this.closeDrawer();
            }
        };

        this._contextTimer = null;

        onMounted(() => {
            window.addEventListener("keydown", this._onKeyDown);
            this._contextTimer = setInterval(() => {
                if (this.uiState.isOpen) {
                    this.refreshPageContext();
                }
            }, 1500);
        });

        onWillUnmount(() => {
            window.removeEventListener("keydown", this._onKeyDown);
            if (this._contextTimer) {
                clearInterval(this._contextTimer);
            }
        });
    }

    async ensureSessionLoaded() {
        if (this.uiState.initialized) {
            return;
        }
        try {
            const data = await this.orm.call("ai.copilot.engine", "get_or_create_session", [
                this.uiState.sessionId,
            ]);
            this.applySessionData(data);
            this.uiState.initialized = true;
        } catch (err) {
            console.warn("AI Copilot init warning:", err);
        }
    }

    applySessionData(data) {
        if (!data) {
            return;
        }
        this.uiState.sessionId = data.session_id;
        this.uiState.sessionName = data.session_name || "Sesi AI Copilot";
        this.uiState.messages = data.messages || [];
        if (data.config) {
            this.uiState.config = data.config;
            this.uiState.configForm.endpoint = data.config.endpoint || "";
            this.uiState.configForm.model = data.config.model || "";
        }
        this.scrollToBottom();
    }

    async openDrawer() {
        this.refreshPageContext();
        this.uiState.isOpen = true;
        await this.ensureSessionLoaded();
        this.scrollToBottom();
    }

    closeDrawer() {
        this.uiState.isOpen = false;
    }

    toggleExpand() {
        this.uiState.isExpanded = !this.uiState.isExpanded;
    }

    toggleConfigPanel() {
        this.uiState.showConfig = !this.uiState.showConfig;
        if (this.uiState.showConfig && this.uiState.config) {
            this.uiState.configForm.endpoint = this.uiState.config.endpoint || "";
            this.uiState.configForm.model = this.uiState.config.model || "";
            this.uiState.configForm.apiKey = "";
        }
    }

    async saveConfig() {
        try {
            const cfg = await this.orm.call("ai.copilot.engine", "save_copilot_config", [
                this.uiState.configForm.endpoint,
                this.uiState.configForm.model,
                this.uiState.configForm.apiKey || null,
            ]);
            this.uiState.config = cfg;
            this.uiState.showConfig = false;
            this.notification.add("Konfigurasi AI Copilot berhasil disimpan.", { type: "success" });
        } catch (err) {
            this.notification.add(`Gagal menyimpan konfigurasi: ${err.message || err}`, {
                type: "danger",
            });
        }
    }

    refreshPageContext() {
        this.uiState.pageContext = extractPageContext(this.action);
    }

    getQuickPrompts() {
        const ctx = this.uiState.pageContext || {};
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
        return [
            {
                icon: "fa-tachometer",
                label: "Ringkasan Eksekutif ERP",
                prompt: "Berikan ringkasan eksekutif real-time seluruh data di ERP saat ini (Zakat, Wakaf, Akuntansi, LKS, GPER, dan Second Brain).",
            },
            {
                icon: "fa-heart",
                label: "Total Zakat & Wakaf",
                prompt: "Berapa total penerimaan donasi zakat, penyaluran zakat, ikrar wakaf, dan nilai aset wakaf saat ini?",
            },
            {
                icon: "fa-book",
                label: "Cari SOP di Second Brain",
                prompt: "Tampilkan daftar dokumen SOP dan pedoman penting yang ada di Second Brain.",
            },
        ];
    }

    async sendQuickPrompt(promptText) {
        this.uiState.inputPrompt = promptText;
        await this.sendMessage();
    }

    onComposerKeydown(ev) {
        if (ev.key === "Enter" && !ev.shiftKey) {
            ev.preventDefault();
            this.sendMessage();
        }
    }

    async sendMessage() {
        const prompt = (this.uiState.inputPrompt || "").trim();
        if (!prompt || this.uiState.loading) {
            return;
        }

        await this.ensureSessionLoaded();
        this.refreshPageContext();

        this.uiState.inputPrompt = "";
        this.uiState.loading = true;

        // Optimistically append user message
        this.uiState.messages.push({
            id: `temp_${Date.now()}`,
            role: "user",
            content: prompt,
            tools_used: [],
            records: [],
        });
        this.scrollToBottom();

        try {
            const res = await this.orm.call("ai.copilot.engine", "ask_copilot", [
                prompt,
                this.uiState.sessionId,
                this.uiState.pageContext,
            ]);
            if (res && res.message) {
                this.uiState.sessionId = res.session_id;
                this.uiState.sessionName = res.session_name;
                this.uiState.messages.push(res.message);
            }
        } catch (err) {
            this.uiState.messages.push({
                id: `err_${Date.now()}`,
                role: "assistant",
                content: `Maaf, terjadi kendala saat memproses permintaan: **${err.message || err}**`,
                tools_used: [],
                records: [],
            });
        } finally {
            this.uiState.loading = false;
            this.scrollToBottom();
        }
    }

    async startNewSession() {
        this.refreshPageContext();
        try {
            const data = await this.orm.call("ai.copilot.engine", "create_new_session", [
                this.uiState.pageContext,
            ]);
            this.applySessionData(data);
        } catch (err) {
            this.notification.add(`Gagal membuat sesi baru: ${err.message || err}`, {
                type: "danger",
            });
        }
    }

    async clearMessages() {
        if (!this.uiState.sessionId) {
            this.uiState.messages = [];
            return;
        }
        try {
            const data = await this.orm.call("ai.copilot.engine", "clear_session_messages", [
                this.uiState.sessionId,
            ]);
            this.applySessionData(data);
        } catch (err) {
            this.notification.add(`Gagal membersihkan pesan: ${err.message || err}`, {
                type: "danger",
            });
        }
    }

    openReferencedRecord(rec) {
        if (!rec || !rec.model || !rec.res_id) {
            return;
        }
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: rec.model,
            res_id: rec.res_id,
            views: [[false, "form"]],
            target: "current",
        });
    }

    renderMarkdown(content) {
        return formatMarkdownToHtml(content);
    }

    scrollToBottom() {
        setTimeout(() => {
            const el = document.querySelector(".o_ai_messages_container");
            if (el) {
                el.scrollTop = el.scrollHeight;
            }
        }, 50);
    }
}

registry.category("main_components").add("odoo_ai_copilot.FloatingPanel", {
    Component: AiCopilotFloatingPanel,
});

// ============================================================================
// 3. Full-Page Client Action (AI Copilot Studio)
// ============================================================================
export class AiCopilotStudioWorkspace extends Component {
    static template = "odoo_ai_copilot.StudioWorkspace";
    props = useProps({
        ...standardActionServiceProps,
    });

    setup() {
        this.action = useService("action");
        this.uiState = sharedCopilotState;
    }

    openGlobalDrawer() {
        this.uiState.pageContext = extractPageContext(this.action);
        this.uiState.isOpen = true;
    }
}

registry.category("actions").add("odoo_ai_copilot_workspace", AiCopilotStudioWorkspace);
