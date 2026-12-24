/** @odoo-module **/
import { Component, onMounted, useEffect, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { formatCurrency } from "@web/core/currency";
import { DateTimeInput } from "@web/core/datetime/datetime_input";
import { deserializeDate, formatDate, serializeDate } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";
import { user } from "@web/core/user";

const MAX_AMOUNTS = 3;

// أقسام اللوحة بالترتيب. بطاقة بلا قسم معروف تظهر في «أخرى» فلا تضيع بطاقات موديولات الربط.
const SECTIONS = [
    {
        key: "where",
        icon: "fa-map-marker",
        title: _t("Where the incoming cheques are now"),
        hint: _t("How the incoming cheques are split between the company safe, the banks and the vendors"),
    },
    {
        key: "attention",
        icon: "fa-bell-o",
        title: _t("Needs Follow-up"),
        hint: _t("Upcoming dates, rejections and circulating cheques that must be recovered"),
    },
    { key: "other", icon: "fa-th-large", title: _t("Other"), hint: "" },
];

const PRESETS = [
    { key: "all", label: _t("All") },
    { key: "month", label: _t("This Month") },
    { key: "next30", label: _t("Next 30 Days") },
    { key: "next_month", label: _t("Next Month") },
];

// لون البطاقة له كلمة تقابله: اللون وحده لا يحمل المعنى
const TONE_FLAGS = { amber: _t("Warning"), red: _t("Needs an Action") };

// ألوان شريط التوزيع: ثمانية ألوان تصنيفية بترتيب ثابت، فُحصت بمدقّق الألوان (فصل عند عمى الألوان وتباين ≥ 3:1).
// اللون يتبع الكيان لا ترتيبه: «بالخزنة» أخضر دائمًا ولو اختفت بطاقة قبله.
const DIST_COLORS = {
    at_company: "#0e9f6e",
    bank_keep: "#2a78d6",
    presented: "#d55181",
    endorsed: "#6250d6",
};
const DIST_FALLBACK = ["#c2410c", "#0e7490", "#7c3aed", "#475569"];

function isoDate(d) {
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function startOfToday() {
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    return today;
}

function prefersReducedMotion() {
    try {
        return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    } catch {
        return false;
    }
}

/**
 * رقم يعدّ تصاعديًا إلى قيمته عند الظهور أو التغيّر (أول ما تُحمَّل اللوحة وعند تغيير المرشحات).
 * يحترم «تقليل الحركة» فيعرض القيمة فورًا. القيمة النهائية هي التي يقرؤها أي قارئ شاشة (لا منطقة حيّة تُعلن
 * الأرقام الوسيطة).
 */
export class OctaCountUp extends Component {
    static template = "octa_cheque_management.CountUp";
    static props = { value: Number, duration: { type: Number, optional: true } };

    setup() {
        this.state = useState({ shown: prefersReducedMotion() ? this.props.value : 0 });
        this.frame = null;
        useEffect(
            (value) => {
                this.animateTo(value);
                return () => this.stop();
            },
            () => [this.props.value]
        );
    }

    stop() {
        if (this.frame) {
            cancelAnimationFrame(this.frame);
            this.frame = null;
        }
    }

    animateTo(target) {
        this.stop();
        const from = this.state.shown;
        if (prefersReducedMotion() || from === target || typeof requestAnimationFrame !== "function") {
            this.state.shown = target;
            return;
        }
        const duration = this.props.duration || 900;
        const t0 = performance.now();
        const step = (now) => {
            const k = Math.min((now - t0) / duration, 1);
            const eased = 1 - Math.pow(1 - k, 3);
            this.state.shown = Math.round(from + (target - from) * eased);
            if (k < 1) {
                this.frame = requestAnimationFrame(step);
            } else {
                this.frame = null;
                this.state.shown = target;
            }
        };
        this.frame = requestAnimationFrame(step);
    }
}

export class OctaChequeDashboard extends Component {
    static template = "octa_cheque_management.Dashboard";
    static components = { DateTimeInput, OctaCountUp };
    static props = { "*": true };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.presets = PRESETS;
        this.skeletonCards = Array.from({ length: 8 }, (_, i) => i);
        this.state = useState({
            loading: true,
            error: "",
            data: null,
            preset: "all",
            filters: { date_from: "", date_to: "", bank_id: "", currency_id: "" },
        });
        // الصفحة تظهر فورًا بهيكل التحميل ثم تمتلئ، بدل انتظار الاستعلام قبل رسم أي شيء
        onMounted(() => this.load());
    }

    async load() {
        this.state.loading = true;
        this.state.error = "";
        const filters = {};
        for (const [key, value] of Object.entries(this.state.filters)) {
            if (value) {
                filters[key] = value;
            }
        }
        try {
            this.state.data = await this.orm.call("octa.cheque", "get_dashboard_data", [filters]);
        } catch (error) {
            this.state.error = error?.data?.message || error?.message || _t("The dashboard could not be loaded.");
        }
        this.state.loading = false;
    }

    // ── الفلاتر ──────────────────────────────────────────────────
    async onFilterChange(name, ev) {
        this.state.filters[name] = ev.target.value;
        await this.load();
    }

    dateValue(name) {
        const iso = this.state.filters[name];
        return iso ? deserializeDate(iso) : false;
    }

    async onDateApply(name, value) {
        const iso = value ? serializeDate(value) : "";
        if (iso === this.state.filters[name]) {
            return;
        }
        this.state.filters[name] = iso;
        this.state.preset = "custom";
        await this.load();
    }

    async setPreset(kind) {
        const today = new Date();
        let from = "";
        let to = "";
        if (kind === "month") {
            from = isoDate(new Date(today.getFullYear(), today.getMonth(), 1));
            to = isoDate(new Date(today.getFullYear(), today.getMonth() + 1, 0));
        } else if (kind === "next30") {
            const end = new Date(today);
            end.setDate(end.getDate() + 30);
            from = isoDate(today);
            to = isoDate(end);
        } else if (kind === "next_month") {
            from = isoDate(new Date(today.getFullYear(), today.getMonth() + 1, 1));
            to = isoDate(new Date(today.getFullYear(), today.getMonth() + 2, 0));
        }
        this.state.preset = kind;
        this.state.filters.date_from = from;
        this.state.filters.date_to = to;
        await this.load();
    }

    get hasFilters() {
        return Object.values(this.state.filters).some((value) => value);
    }

    async resetFilters() {
        for (const key of Object.keys(this.state.filters)) {
            this.state.filters[key] = "";
        }
        this.state.preset = "all";
        await this.load();
    }

    // ── العرض ────────────────────────────────────────────────────
    isSame(a, b) {
        return String(a) === String(b);
    }

    formatAmount(row) {
        return formatCurrency(row.amount, row.currency_id);
    }

    formatUpcoming(row) {
        return formatCurrency(row.amount, row.currency);
    }

    visibleAmounts(card) {
        return card.by_currency.slice(0, MAX_AMOUNTS);
    }

    hiddenCurrencies(card) {
        return Math.max(card.by_currency.length - MAX_AMOUNTS, 0);
    }

    directionLabel(direction) {
        return direction === "in" ? _t("Incoming") : _t("Outgoing");
    }

    toneFlag(card) {
        return card.count ? TONE_FLAGS[card.tone] || "" : "";
    }

    get datePlaceholder() {
        return _t("Pick a date");
    }

    get isArabic() {
        return Boolean(user.lang && user.lang.startsWith("ar"));
    }

    /** تحية الرأس حسب الوقت، مع اسم المستخدم إن توفر. */
    get greeting() {
        const hello = new Date().getHours() < 12 ? _t("Good morning") : _t("Good evening");
        const first = ((user && user.name) || "").trim().split(/\s+/)[0];
        return first ? `${hello}${this.isArabic ? "،" : ","} ${first}` : hello;
    }

    /** تاريخ اليوم بلغة المستخدم وبأرقام لاتينية (تتسق مع باقي الشاشات). */
    get todayLabel() {
        try {
            return new Date().toLocaleDateString(this.isArabic ? "ar-EG-u-nu-latn" : (user.lang || "en-US"), {
                weekday: "long",
                day: "numeric",
                month: "long",
                year: "numeric",
            });
        } catch {
            return formatDate(deserializeDate(isoDate(new Date())));
        }
    }

    cardByKey(key) {
        const cards = this.state.data ? this.state.data.cards : [];
        return cards.find((c) => c.key === key);
    }

    /**
     * أين الأوراق الواردة القائمة الآن: حصة كل مكان (خزنة / بنك / تحصيل / مورد) من الإجمالي.
     * مصدرها بطاقات قسم «where» نفسها فلا رقم جديد ولا استعلام إضافي.
     */
    get distribution() {
        const cards = this.state.data ? this.state.data.cards : [];
        const where = cards.filter((c) => c.section === "where");
        const total = where.reduce((sum, c) => sum + c.count, 0);
        let spare = 0;
        const parts = where.map((card) => ({
            key: card.key,
            label: card.label,
            count: card.count,
            percent: total ? Math.round((card.count / total) * 100) : 0,
            color: DIST_COLORS[card.key] || DIST_FALLBACK[spare++ % DIST_FALLBACK.length],
            card,
        }));
        // قيمة الأوراق الواردة القائمة بكل عملة (مجموع قيم بطاقات القسم)
        const byCurrency = new Map();
        for (const card of where) {
            for (const row of card.by_currency) {
                const known = byCurrency.get(row.currency_id) || { ...row, amount: 0, count: 0 };
                known.amount += row.amount;
                known.count += row.count;
                byCurrency.set(row.currency_id, known);
            }
        }
        const amounts = [...byCurrency.values()].sort((a, b) => b.count - a.count);
        return { total, parts, amounts };
    }

    get liveAmounts() {
        return this.distribution.amounts.slice(0, 2);
    }

    get liveHiddenCurrencies() {
        return Math.max(this.distribution.amounts.length - 2, 0);
    }

    /** شرائح الرأس: بطاقتان من بطاقات «تحتاج متابعة» تُعرضان كأرقام كبيرة (للقراءة السريعة). */
    get headlineCards() {
        return ["due_soon", "rejected"].map((key) => this.cardByKey(key)).filter(Boolean);
    }

    /** الأقسام التي فيها بطاقات، مع الحفاظ على ترتيب البطاقات القادم من السيرفر. */
    get sections() {
        const cards = this.state.data ? this.state.data.cards : [];
        const known = new Set(SECTIONS.map((s) => s.key));
        return SECTIONS.map((section) => ({
            ...section,
            cards: cards.filter((c) =>
                section.key === "other" ? !known.has(c.section) || c.section === "other" : c.section === section.key
            ),
        })).filter((section) => section.cards.length);
    }

    formatDueDate(row) {
        return row.due_date_eff ? formatDate(deserializeDate(row.due_date_eff)) : "";
    }

    /** كم يومًا يفصل عن الاستحقاق: اليوم/غدًا أو بعد N، مع صنف لون للقريب جدًا. */
    dueWhen(row) {
        if (!row.due_date_eff) {
            return { label: "", cls: "" };
        }
        const days = Math.round((new Date(`${row.due_date_eff}T00:00:00`) - startOfToday()) / 86400000);
        if (days <= 0) {
            return { label: _t("Today"), cls: "o_octa_when_today" };
        }
        if (days === 1) {
            return { label: _t("Tomorrow"), cls: "o_octa_when_soon" };
        }
        if (days === 2) {
            return { label: _t("In two days"), cls: "o_octa_when_soon" };
        }
        const label = days <= 10 ? _t("In %s days", days) : _t("After %s days", days);
        return { label, cls: days <= 3 ? "o_octa_when_soon" : "" };
    }

    // ── الفتح ────────────────────────────────────────────────────
    openCard(card) {
        return this.action.doAction({
            type: "ir.actions.act_window",
            name: card.label,
            res_model: "octa.cheque",
            views: [
                [false, "list"],
                [false, "kanban"],
                [false, "form"],
            ],
            domain: card.domain,
            context: { create: false },
        });
    }

    openCheque(row) {
        return this.action.doAction({
            type: "ir.actions.act_window",
            res_model: "octa.cheque",
            res_id: row.id,
            views: [[false, "form"]],
        });
    }

    onRowKeydown(ev, row) {
        if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            this.openCheque(row);
        }
    }

    openPending() {
        return this.action.doAction("octa_cheque_management.action_octa_cheque_acc_pending");
    }
}

registry.category("actions").add("octa_cheque_dashboard", OctaChequeDashboard);
