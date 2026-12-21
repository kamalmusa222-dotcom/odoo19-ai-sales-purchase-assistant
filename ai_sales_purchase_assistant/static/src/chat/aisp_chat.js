import { Component, markup, onMounted, onWillStart, useRef, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Layout } from "@web/search/layout";
import { _t } from "@web/core/l10n/translation";

const TOOL_LABELS = {
    sales_summary: _t("Reading sales"),
    purchase_summary: _t("Reading purchases"),
    reorder_suggestions: _t("Checking the demand forecast"),
    search_products: _t("Searching products"),
    search_partners: _t("Searching contacts"),
    customer_insights: _t("Analysing the customer"),
    customer_segments: _t("Reading customer segments"),
    vendor_ranking: _t("Comparing vendors"),
    price_alerts: _t("Checking purchase prices"),
    cross_sell: _t("Finding products bought together"),
    open_documents: _t("Reading open documents"),
    create_draft_quotation: _t("Created a draft quotation"),
    create_draft_rfq: _t("Created a draft RFQ"),
};

export class AispChat extends Component {
    static template = "ai_sales_purchase_assistant.Chat";
    static components = { Layout };
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.listRef = useRef("list");
        this.inputRef = useRef("input");
        this.state = useState({
            data: null,
            conversationId: false,
            messages: [],
            text: "",
            sending: false,
            pending: "",
        });
        onWillStart(() => this.load(false));
        onMounted(() => {
            const question = this.props.action?.context?.aisp_question;
            if (question) {
                this.state.text = question;
                this.send();
            } else {
                this.inputRef.el?.focus();
            }
        });
    }

    async load(conversationId) {
        const data = await this.orm.call("aisp.conversation", "get_assistant_data", [conversationId]);
        this.state.data = data;
        this.state.data.greeting = markup(data.greeting);
        this.state.conversationId = data.current_id;
        this.state.messages = data.messages.map((m) => this.prepare(m));
        this.scroll();
    }

    prepare(message) {
        return { ...message, html: markup(message.html || "") };
    }

    toolLabel(name) {
        return TOOL_LABELS[name] || name;
    }

    newConversation() {
        this.state.conversationId = false;
        this.state.messages = [];
        this.inputRef.el?.focus();
    }

    openConversation(id) {
        this.load(id);
    }

    async deleteConversation(id) {
        await this.orm.unlink("aisp.conversation", [id]);
        await this.load(this.state.conversationId === id ? false : this.state.conversationId);
    }

    scroll() {
        requestAnimationFrame(() => {
            const el = this.listRef.el;
            if (el) {
                el.scrollTop = el.scrollHeight;
            }
        });
    }

    onKeydown(ev) {
        if (ev.key === "Enter" && !ev.shiftKey) {
            ev.preventDefault();
            this.send();
        }
    }

    useSuggestion(text) {
        this.state.text = text;
        this.send();
    }

    async send() {
        const text = this.state.text.trim();
        if (!text || this.state.sending) {
            return;
        }
        this.state.sending = true;
        this.state.pending = text;
        this.state.text = "";
        this.scroll();
        try {
            const result = await this.orm.call("aisp.conversation", "ask", [text, this.state.conversationId]);
            const isNew = !this.state.conversationId;
            this.state.conversationId = result.conversation_id;
            this.state.messages.push(...result.messages.map((m) => this.prepare(m)));
            if (isNew) {
                this.state.data.conversations.unshift({ id: result.conversation_id, name: result.name });
            }
        } catch (error) {
            this.state.text = text;
            throw error;
        } finally {
            this.state.sending = false;
            this.state.pending = "";
            this.scroll();
            this.inputRef.el?.focus();
        }
    }

    openRecord(record) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: record.model,
            res_id: record.id,
            views: [[false, "form"]],
        });
    }

    onBodyClick(ev) {
        // internal links in answers open inside Odoo
        const link = ev.target.closest("a[href^='/odoo/']");
        if (!link) {
            return;
        }
        const match = link.getAttribute("href").match(/^\/odoo\/([\w.]+)\/(\d+)/);
        if (match && match[1].includes(".")) {
            ev.preventDefault();
            this.openRecord({ model: match[1], id: parseInt(match[2]) });
        }
    }

    openSettings() {
        this.action.doAction("ai_sales_purchase_assistant.action_aisp_settings");
    }

    get suggestions() {
        return [
            _t("Which products should we buy this week, and from which vendor?"),
            _t("Top 10 customers by revenue this year"),
            _t("Which customers are at risk of churning?"),
            _t("Sales by month for the last 6 months"),
            _t("Which vendors are often late?"),
            _t("Show open quotations older than two weeks"),
        ];
    }
}

registry.category("actions").add("ai_sales_purchase_assistant.chat", AispChat);
