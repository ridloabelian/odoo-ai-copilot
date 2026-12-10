/** @odoo-module **/

import { Component, markup, onMounted, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import {
    buildQuickPrompts,
    extractPageContextFromParts,
    formatMarkdownToRawHtml,
    hasPageContextChanged,
} from "../utils/copilot_utils";

// Shared reactive singleton state across Systray, Floating Drawer & Studio Action
const sharedCopilotState = proxy({
    isOpen: false,
    isExpanded: false,
    loading: false,
    initialized: false,
    showConfig: false,
    showHistory: false,
    testingConnection: false,
    connectionTestResult: null,
    copiedMsgId: null,
    sessionId: null,
    sessionName: "Sesi AI Copilot",
    inputPrompt: "",
    studioPrompt: "",
    messages: [],
    recentSessions: [],
    capabilities: {},
    config: {
        endpoint: "",
        model: "gpt-4o-mini",
        has_api_key: false,
        masked_api_key: "",
        is_admin: false,
        max_tool_loops: 4,
        timeout: 45,
        response_language: "id",
        custom_instructions: "",
    },
    configForm: {
        endpoint: "",
        model: "",
        apiKey: "",
        max_tool_loops: 4,
        timeout: 45,
        response_language: "id",
        custom_instructions: "",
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

let activePanelInstance = null;

function extractPageContext(actionService) {
    let ctrl = null;
    try {
        ctrl = actionService?.currentController || null;
    } catch {
        ctrl = null;
    }
    return extractPageContextFromParts({
        ctrl,
        pathname: window.location.pathname || "",
        search: window.location.search || "",
        docTitle: document.title || "",
    });
}

async function openSharedCopilotDrawer(actionService, { initialPrompt = null, sessionId = null } = {}) {
    const nextCtx = extractPageContext(actionService);
    if (hasPageContextChanged(sharedCopilotState.pageContext, nextCtx)) {
        sharedCopilotState.pageContext = nextCtx;
    }
    sharedCopilotState.isOpen = true;
    if (!activePanelInstance) {
        return;
    }
    if (sessionId) {
        await activePanelInstance.selectSession(sessionId);
    } else {
        await activePanelInstance.ensureSessionLoaded();
    }
    if (initialPrompt && String(initialPrompt).trim()) {
        sharedCopilotState.inputPrompt = String(initialPrompt).trim();
        await activePanelInstance.sendMessage();
    } else {
        activePanelInstance.scrollToBottom();
    }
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

    async toggleCopilot() {
        if (this.uiState.isOpen) {
            this.uiState.isOpen = false;
            return;
        }
        await openSharedCopilotDrawer(this.action);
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
        activePanelInstance = this;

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
        this._copyTimer = null;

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
            if (this._copyTimer) {
                clearTimeout(this._copyTimer);
            }
            if (activePanelInstance === this) {
                activePanelInstance = null;
            }
        });
    }

    async ensureSessionLoaded(force = false) {
        if (this.uiState.initialized && !force) {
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
        if (Array.isArray(data.recent_sessions)) {
            this.uiState.recentSessions = data.recent_sessions;
        }
        if (data.capabilities) {
            this.uiState.capabilities = data.capabilities;
        }
        if (data.config) {
            this.uiState.config = data.config;
            this.syncConfigForm(data.config);
        }
        this.scrollToBottom();
    }

    syncConfigForm(cfg) {
        if (!cfg) {
            return;
        }
        this.uiState.configForm.endpoint = cfg.endpoint || "";
        this.uiState.configForm.model = cfg.model || "";
        this.uiState.configForm.max_tool_loops = cfg.max_tool_loops || 4;
        this.uiState.configForm.timeout = cfg.timeout || 45;
        this.uiState.configForm.response_language = cfg.response_language || "id";
        this.uiState.configForm.custom_instructions = cfg.custom_instructions || "";
    }

    async openDrawer() {
        await openSharedCopilotDrawer(this.action);
    }

    closeDrawer() {
        this.uiState.isOpen = false;
    }

    toggleExpand() {
        this.uiState.isExpanded = !this.uiState.isExpanded;
    }

    toggleConfigPanel() {
        this.uiState.showConfig = !this.uiState.showConfig;
        if (this.uiState.showConfig) {
            this.uiState.showHistory = false;
            this.uiState.connectionTestResult = null;
            this.syncConfigForm(this.uiState.config);
            this.uiState.configForm.apiKey = "";
        }
    }

    async toggleHistoryPanel() {
        this.uiState.showHistory = !this.uiState.showHistory;
        if (this.uiState.showHistory) {
            this.uiState.showConfig = false;
            await this.ensureSessionLoaded();
        }
    }

    async saveConfig() {
        try {
            const cfg = await this.orm.call("ai.copilot.engine", "save_copilot_config", [
                this.uiState.configForm.endpoint,
                this.uiState.configForm.model,
                this.uiState.configForm.apiKey || null,
                Number(this.uiState.configForm.max_tool_loops) || 4,
                Number(this.uiState.configForm.timeout) || 45,
                this.uiState.configForm.response_language || "id",
                this.uiState.configForm.custom_instructions || "",
            ]);
            this.uiState.config = cfg;
            this.syncConfigForm(cfg);
            this.uiState.configForm.apiKey = "";
            this.uiState.showConfig = false;
            this.notification.add("Konfigurasi AI Copilot berhasil disimpan.", { type: "success" });
        } catch (err) {
            this.notification.add(`Gagal menyimpan konfigurasi: ${err.message || err}`, {
                type: "danger",
            });
        }
    }

    async testConnection() {
        if (this.uiState.testingConnection) {
            return;
        }
        this.uiState.testingConnection = true;
        this.uiState.connectionTestResult = null;
        try {
            const res = await this.orm.call("ai.copilot.engine", "test_copilot_connection", []);
            this.uiState.connectionTestResult = res;
        } catch (err) {
            this.uiState.connectionTestResult = {
                ok: false,
                latency_ms: 0,
                message: err.message || String(err),
            };
        } finally {
            this.uiState.testingConnection = false;
        }
    }

    refreshPageContext() {
        const nextCtx = extractPageContext(this.action);
        if (hasPageContextChanged(this.uiState.pageContext, nextCtx)) {
            this.uiState.pageContext = nextCtx;
        }
    }

    getQuickPrompts() {
        return buildQuickPrompts(this.uiState.pageContext, this.uiState.capabilities);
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
                if (Array.isArray(res.recent_sessions)) {
                    this.uiState.recentSessions = res.recent_sessions;
                }
                this.uiState.messages.push(res.message);
            }
        } catch (err) {
            this.uiState.messages.push({
                id: `err_${Date.now()}`,
                role: "assistant",
                content: `Maaf, terjadi kendala saat memproses permintaan: **${err.message || err}**`,
                tools_used: [],
                records: [],
                response_mode: "fallback",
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
            this.uiState.initialized = true;
            this.uiState.showHistory = false;
        } catch (err) {
            this.notification.add(`Gagal membuat sesi baru: ${err.message || err}`, {
                type: "danger",
            });
        }
    }

    async selectSession(sessionId) {
        try {
            const data = await this.orm.call("ai.copilot.engine", "get_or_create_session", [
                sessionId,
            ]);
            this.applySessionData(data);
            this.uiState.initialized = true;
            this.uiState.showHistory = false;
        } catch (err) {
            this.notification.add(`Gagal membuka sesi: ${err.message || err}`, {
                type: "danger",
            });
        }
    }

    async deleteSession(sessionId, ev) {
        if (ev) {
            ev.stopPropagation();
        }
        try {
            const data = await this.orm.call("ai.copilot.engine", "delete_session", [
                sessionId,
            ]);
            this.applySessionData(data);
            this.uiState.initialized = true;
        } catch (err) {
            this.notification.add(`Gagal menghapus sesi: ${err.message || err}`, {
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

    async copyMessageContent(msg) {
        const text = msg?.content || "";
        if (!text) {
            return;
        }
        try {
            if (navigator.clipboard?.writeText) {
                await navigator.clipboard.writeText(text);
            } else {
                const ta = document.createElement("textarea");
                ta.value = text;
                ta.style.position = "fixed";
                ta.style.opacity = "0";
                document.body.appendChild(ta);
                ta.select();
                document.execCommand("copy");
                document.body.removeChild(ta);
            }
            this.uiState.copiedMsgId = msg.id;
            if (this._copyTimer) {
                clearTimeout(this._copyTimer);
            }
            this._copyTimer = setTimeout(() => {
                this.uiState.copiedMsgId = null;
            }, 1800);
        } catch (err) {
            this.notification.add(`Gagal menyalin pesan: ${err.message || err}`, {
                type: "warning",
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
        return markup(formatMarkdownToRawHtml(content));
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
        this.orm = useService("orm");
        this.action = useService("action");
        this.uiState = sharedCopilotState;

        onMounted(() => {
            this.loadStudioState();
        });
    }

    async loadStudioState() {
        if (this.uiState.initialized) {
            return;
        }
        try {
            const data = await this.orm.call("ai.copilot.engine", "get_or_create_session", [
                this.uiState.sessionId,
            ]);
            if (data) {
                this.uiState.sessionId = data.session_id;
                this.uiState.sessionName = data.session_name || "Sesi AI Copilot";
                this.uiState.messages = data.messages || [];
                this.uiState.recentSessions = data.recent_sessions || [];
                this.uiState.capabilities = data.capabilities || {};
                if (data.config) {
                    this.uiState.config = data.config;
                }
                this.uiState.initialized = true;
            }
        } catch (err) {
            console.warn("AI Copilot Studio init warning:", err);
        }
    }

    getStudioQuickPrompts() {
        return buildQuickPrompts({ model: null, res_id: null }, this.uiState.capabilities);
    }

    async openGlobalDrawer() {
        await openSharedCopilotDrawer(this.action);
    }

    async openSessionInDrawer(sessionId) {
        await openSharedCopilotDrawer(this.action, { sessionId });
    }

    async launchQuickPrompt(promptText) {
        await openSharedCopilotDrawer(this.action, { initialPrompt: promptText });
    }

    async submitStudioPrompt() {
        const prompt = (this.uiState.studioPrompt || "").trim();
        if (!prompt) {
            return;
        }
        this.uiState.studioPrompt = "";
        await openSharedCopilotDrawer(this.action, { initialPrompt: prompt });
    }

    onStudioKeydown(ev) {
        if (ev.key === "Enter" && !ev.shiftKey) {
            ev.preventDefault();
            this.submitStudioPrompt();
        }
    }
}

registry.category("actions").add("odoo_ai_copilot_workspace", AiCopilotStudioWorkspace);
