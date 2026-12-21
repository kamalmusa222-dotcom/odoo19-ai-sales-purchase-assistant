import { Component, markup, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { formatCurrency } from "@web/core/currency";
import { Layout } from "@web/search/layout";
import { _t } from "@web/core/l10n/translation";

export class AispDashboard extends Component {
    static template = "ai_sales_purchase_assistant.Dashboard";
    static components = { Layout };
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.state = useState({
            data: null,
            loading: false,
            briefLoading: false,
            refreshing: false,
            question: "",
            hover: null,
        });
        onWillStart(() => this.load());
    }

    async load() {
        this.state.loading = true;
        try {
            this.state.data = await this.orm.call("aisp.dashboard", "get_dashboard_data", []);
        } finally {
            this.state.loading = false;
        }
    }

    get greeting() {
        const hour = new Date().getHours();
        if (hour < 12) {
            return _t("Good morning");
        }
        return hour < 18 ? _t("Good afternoon") : _t("Good evening");
    }

    money(value) {
        return formatCurrency(value || 0, this.state.data.currency_id);
    }

    compact(value) {
        const abs = Math.abs(value || 0);
        if (abs >= 1e6) {
            return `${(value / 1e6).toFixed(1)}M`;
        }
        if (abs >= 1e3) {
            return `${(value / 1e3).toFixed(1)}k`;
        }
        return `${Math.round(value || 0)}`;
    }

    get brief() {
        const b = this.state.data.brief;
        return b ? { ...b, html: markup(b.html) } : null;
    }

    // ------------------------------------------------------------ charts
    get monthMax() {
        const m = this.state.data.charts.months || [];
        return Math.max(1, ...m.map((x) => Math.max(x.sales, x.purchases)));
    }

    barHeight(value) {
        return `height: ${value > 0 ? Math.max(2, (value / this.monthMax) * 100) : 0}%`;
    }

    hBar(value, list) {
        const max = Math.max(1, ...list.map((x) => x.value));
        return `width: ${Math.max(1, (value / max) * 100)}%`;
    }

    showTip(ev, lines) {
        const rect = ev.currentTarget.closest(".o_aisp_chart").getBoundingClientRect();
        const target = ev.currentTarget.getBoundingClientRect();
        this.state.hover = {
            lines,
            style: `left: ${target.left - rect.left + target.width / 2}px; top: ${target.top - rect.top}px;`,
        };
    }

    hideTip() {
        this.state.hover = null;
    }

    monthTip(ev, m) {
        this.showTip(ev, [
            m.label,
            `${_t("Sales")}: ${this.money(m.sales)}`,
            `${_t("Purchases")}: ${this.money(m.purchases)}`,
        ]);
    }

    // ----------------------------------------------------------- actions
    open(xmlId, options = {}) {
        this.action.doAction(xmlId, options);
    }

    openRecord(model, id) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: model,
            res_id: id,
            views: [[false, "form"]],
        });
    }

    ask(question) {
        const q = (question ?? this.state.question).trim();
        this.action.doAction("ai_sales_purchase_assistant.action_aisp_chat", {
            additionalContext: q ? { aisp_question: q } : {},
        });
    }

    onAskKeydown(ev) {
        if (ev.key === "Enter") {
            this.ask();
        }
    }

    async generateBrief() {
        this.state.briefLoading = true;
        try {
            this.state.data.brief = await this.orm.call("aisp.dashboard", "generate_brief", []);
        } finally {
            this.state.briefLoading = false;
        }
    }

    async refreshAnalytics() {
        this.state.refreshing = true;
        try {
            await this.orm.call("aisp.dashboard", "action_refresh_now", []);
            this.notification.add(_t("Analytics recalculated."), { type: "success" });
            await this.load();
        } finally {
            this.state.refreshing = false;
        }
    }

    get priceAlertQuestion() {
        return _t("Show me the purchase price alerts and what to do about them");
    }

    get suggestions() {
        return [
            _t("What should we buy this week?"),
            _t("Who are our top 10 customers this year?"),
            _t("Which customers are at risk and what should we offer them?"),
            _t("Compare our vendors on price and delivery"),
        ];
    }
}

registry.category("actions").add("ai_sales_purchase_assistant.dashboard", AispDashboard);
