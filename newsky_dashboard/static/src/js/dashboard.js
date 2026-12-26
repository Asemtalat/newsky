/** @odoo-module **/
import { Component, onMounted, onWillUnmount, useEffect, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { formatCurrency } from "@web/core/currency";
import { _t } from "@web/core/l10n/translation";
import { user } from "@web/core/user";
import { STATE_COLORS } from "./project_scene";
import { CityView } from "./city_view";

const isArabic = () => Boolean(user.lang && user.lang.startsWith("ar"));
const locale = () => (isArabic() ? "ar-EG-u-nu-latn" : "en-US");
const reducedMotion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** 59,583,200 → 59.6M / 59.6 مليون */
export function compact(value) {
    return new Intl.NumberFormat(locale(), { notation: "compact", maximumFractionDigits: 1 }).format(value || 0);
}

/** A number that counts up to its value. */
export class CountUp extends Component {
    static template = "newsky_dashboard.CountUp";
    static props = { value: Number, format: { type: Function, optional: true } };

    setup() {
        this.state = useState({ shown: reducedMotion() ? this.props.value : 0 });
        useEffect(
            (target) => {
                const from = this.state.shown;
                if (reducedMotion() || from === target) {
                    this.state.shown = target;
                    return;
                }
                const start = performance.now();
                let frame = 0;
                const step = (now) => {
                    const t = Math.min((now - start) / 1100, 1);
                    this.state.shown = t < 1 ? from + (target - from) * (1 - Math.pow(1 - t, 3)) : target;
                    if (t < 1) {
                        frame = requestAnimationFrame(step);
                    }
                };
                frame = requestAnimationFrame(step);
                return () => cancelAnimationFrame(frame);
            },
            () => [this.props.value]
        );
    }

    get text() {
        const format = this.props.format || ((v) => Math.round(v).toLocaleString("en-US"));
        return format(this.state.shown);
    }
}

/** Raised columns over twelve months, on one scale with round steps. */
export class MonthColumns extends Component {
    static template = "newsky_dashboard.MonthColumns";
    static props = { months: Array, tone: String, onOpen: Function, onTip: Function };

    get max() {
        const top = Math.max(...this.props.months.map((m) => m.amount), 1);
        const power = Math.pow(10, Math.floor(Math.log10(top)));
        return [1, 2, 2.5, 5, 10].map((s) => s * power).find((s) => s >= top);
    }

    get ticks() {
        return [1, 0.75, 0.5, 0.25, 0].map((part) => ({ part, label: compact(this.max * part) }));
    }

    get columns() {
        const best = Math.max(...this.props.months.map((m) => m.amount));
        return this.props.months.map((m, i) => {
            const day = new Date(`${m.month}-01T12:00:00`);
            return {
                ...m,
                height: (m.amount / this.max) * 100,
                best: m.amount > 0 && m.amount === best,
                short: day.toLocaleDateString(locale(), { month: "short" }),
                long: day.toLocaleDateString(locale(), { month: "long", year: "numeric" }),
                year: i === 0 || day.getMonth() === 0 ? day.getFullYear() : "",
                delay: i * 55,
            };
        });
    }

    compact(value) {
        return compact(value);
    }
}

/** Horizontal bars of one measure. */
export class BarList extends Component {
    static template = "newsky_dashboard.BarList";
    static props = { rows: Array, tone: String, unit: { type: String, optional: true }, onOpen: Function, onTip: Function };

    get rows() {
        const byCount = this.props.unit === "count";
        const value = (row) => (byCount ? row.count : row.amount);
        const max = Math.max(...this.props.rows.map(value), 0);
        return this.props.rows.map((row, i) => ({
            ...row,
            text: byCount ? row.count.toLocaleString("en-US") : compact(row.amount),
            width: max ? (value(row) / max) * 100 : 0,
            delay: i * 70,
        }));
    }
}

export class NewskyDashboard extends Component {
    static template = "newsky_dashboard.Dashboard";
    static components = { CityView, CountUp, MonthColumns, BarList };
    static props = { "*": true };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.stateColors = STATE_COLORS;
        this.compact = compact;
        this.state = useState({ loading: true, error: "", data: null, project: 0, highlight: -1, tip: null });
        this.request = 0;
        this.open = this.open.bind(this);
        this.openUnit = this.openUnit.bind(this);
        this.openOrder = this.openOrder.bind(this);
        this.longDate = this.longDate.bind(this);
        this.money = this.money.bind(this);
        this.showTip = this.showTip.bind(this);
        onMounted(() => this.load());
        onWillUnmount(() => this.request++);
    }

    async load() {
        const request = ++this.request;
        this.state.loading = true;
        this.state.error = "";
        try {
            const data = await this.orm.call("newsky.dashboard", "get_data", [this.state.project]);
            if (request === this.request) {
                this.state.data = data;
                this.state.highlight = -1;
            }
        } catch (error) {
            if (request === this.request) {
                this.state.error = error?.data?.message || error?.message || _t("The dashboard could not be loaded.");
            }
        }
        if (request === this.request) {
            this.state.loading = false;
        }
    }

    onProject(ev) {
        this.state.project = Number(ev.target.value);
        this.load();
    }

    open(action) {
        this.state.tip = null;
        if (action) {
            this.action.doAction(action);
        }
    }

    openUnit(id) {
        this.action.doAction({
            type: "ir.actions.act_window", res_model: "product.template", res_id: id, views: [[false, "form"]], target: "current",
        });
    }

    openOrder(id) {
        this.action.doAction({
            type: "ir.actions.act_window", res_model: "sale.order", res_id: id, views: [[false, "form"]], target: "current",
        });
    }

    longDate(iso) {
        return new Date(`${iso}T12:00:00`).toLocaleDateString(locale(), { day: "numeric", month: "long", year: "numeric" });
    }

    money(value) {
        return formatCurrency(value, this.state.data.currency_id);
    }

    // one tooltip for every chart: the mark says what it is, the exact amount and the number of records
    showTip(ev, row, title) {
        if (!row) {
            this.state.tip = null;
            return;
        }
        const box = ev.currentTarget.getBoundingClientRect();
        this.state.tip = {
            left: Math.min(Math.max(box.left + box.width / 2, 120), window.innerWidth - 120),
            top: Math.max(box.top - 8, 90),
            title: title || row.label,
            amount: this.money(row.amount),
            count: row.count,
        };
    }

    hideTip() {
        this.state.tip = null;
    }

    // cards lean towards the pointer
    tilt(ev) {
        if (reducedMotion() || ev.pointerType === "touch") {
            return;
        }
        const card = ev.currentTarget, box = card.getBoundingClientRect();
        const x = (ev.clientX - box.left) / box.width - 0.5, y = (ev.clientY - box.top) / box.height - 0.5;
        card.style.setProperty("--ry", `${(x * 14).toFixed(1)}deg`);
        card.style.setProperty("--rx", `${(-y * 14).toFixed(1)}deg`);
        card.style.setProperty("--gx", `${((x + 0.5) * 100).toFixed(0)}%`);
        card.style.setProperty("--gy", `${((y + 0.5) * 100).toFixed(0)}%`);
    }

    untilt(ev) {
        for (const name of ["--rx", "--ry", "--gx", "--gy"]) {
            ev.currentTarget.style.removeProperty(name);
        }
    }

    percent(part, whole) {
        return whole ? Math.round((part / whole) * 100) : 0;
    }

    get greeting() {
        const hello = new Date().getHours() < 12 ? _t("Good morning") : _t("Good evening");
        const first = (user.name || "").trim().split(/\s+/)[0];
        return first ? `${hello}${isArabic() ? "،" : ","} ${first}` : hello;
    }

    get today() {
        return new Date().toLocaleDateString(locale(), { weekday: "long", day: "numeric", month: "long", year: "numeric" });
    }

    get stateLabels() {
        return this.state.data.units.states.map((s) => s.label);
    }

    /** Arcs of the ring: length and start of each state, out of 100. */
    get ring() {
        const { total, states } = this.state.data.units;
        let start = 0;
        return states.map((s, i) => {
            const length = total ? (s.count / total) * 100 : 0;
            const arc = { key: s.key, color: STATE_COLORS[i], length: Math.max(length - 0.8, length ? 0.4 : 0), start };
            start += length;
            return arc;
        }).filter((a) => a.length);
    }

    get soldRate() {
        const { total, states } = this.state.data.units;
        return this.percent(states[2].count, total);
    }

    zoneParts(zone) {
        return ["available", "reserved", "sold", "blocked"].map((key, i) => ({
            key, color: STATE_COLORS[i], count: zone.counts[key], width: (zone.counts[key] / zone.total) * 100,
            label: this.stateLabels[i],
        })).filter((p) => p.count);
    }

    get funnel() {
        const rows = this.state.data.crm.funnel;
        const max = Math.max(...rows.map((r) => r.count), 1);
        return rows.map((row, i) => ({ ...row, width: 34 + (row.count / max) * 66, delay: i * 90, step: i }));
    }

    get chequePlaces() {
        return this.state.data.cheques.filter((c) => c.section === "where");
    }

    get teams() {
        return this.state.data.teams.map((team) => ({ ...team, rate: this.percent(team.month, team.target) }));
    }

    shortDate(iso) {
        return new Date(`${iso}T12:00:00`).toLocaleDateString(locale(), { day: "numeric", month: "short" });
    }
}

registry.category("lazy_components").add("NewskyDashboard", NewskyDashboard);
