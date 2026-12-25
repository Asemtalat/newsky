/** @odoo-module **/
import { App, Component, onMounted, onWillStart, onWillUnmount, useEffect, useRef, useState, whenReady } from "@odoo/owl";
import { makeEnv, startServices } from "@web/env";
import { getTemplate } from "@web/core/templates";
import { _t, appTranslateFn } from "@web/core/l10n/translation";
import { formatCurrency } from "@web/core/currency";
import { rpc } from "@web/core/network/rpc";
import { sprintf } from "@web/core/utils/strings";
import { user } from "@web/core/user";
import { BrokerCity, matchOf } from "./broker_city";

const FRESH = 45000; // the units are read again this often
const TONES = { contracting: "#e76624", reservation: "#e76624", installment: "#338ced", delivery: "#d9a514", maintenance: "#c65bd0" };

export class BrokerApp extends Component {
    static template = "newsky_broker_portal.App";
    static components = { BrokerCity };
    static props = { preview: { type: [Number, Boolean] }, project: { type: [Number, Boolean] }, languages: Array };

    setup() {
        this.form = useRef("form");
        this.state = useState({
            data: null, error: "", tab: "city", lens: "state", unit: null, detail: null, plan: 0, photo: 0, compare: [], comparing: false,
            sheet: null, busy: false, toasts: [], showing: false, wish: { down: 0, monthly: 0, type: "", area: 0 },
        });
        this.locale = user.lang === "ar" || (document.documentElement.lang || "").startsWith("ar") ? "ar-EG-u-nu-latn" : "en-GB";
        this.money = (amount) => formatCurrency(amount || 0, this.state.data.currency_id, { digits: [false, 0], noSymbol: false });
        this.compact = (amount) => this.short(amount);
        this.date = (iso) => (iso ? new Date(`${iso}T00:00:00`).toLocaleDateString(this.locale, { day: "numeric", month: "short", year: "numeric" }) : "");
        this.openUnit = (unit) => this.onUnit(unit);
        this.register = (city) => (this.city = city);
        this.onLens = (key) => (this.state.lens = key);
        this.onKey = (ev) => {
            if (ev.key === "Escape") {
                this.state.sheet = null;
                this.state.comparing = false;
                this.state.showing = false;
            }
        };
        this.onSeen = () => !document.hidden && this.load(true);
        onWillStart(() => this.load());
        onMounted(() => {
            this.timer = setInterval(() => !document.hidden && this.load(true), FRESH);
            document.addEventListener("visibilitychange", this.onSeen);
            document.addEventListener("keydown", this.onKey);
        });
        onWillUnmount(() => {
            clearInterval(this.timer);
            document.removeEventListener("visibilitychange", this.onSeen);
            document.removeEventListener("keydown", this.onKey);
        });
        useEffect(() => {
            const first = this.state.sheet && this.form.el && this.form.el.querySelector("input, select");
            first && first.focus();
        }, () => [this.state.sheet]);
        // new wishes, new colours
        useEffect(() => {
            if (this.city && this.city.engine && this.state.lens === "match") {
                this.city.paint();
            }
        }, () => Object.values(this.state.wish));
    }

    // ── reading ──────────────────────────────────────────────────────
    call(route, params = {}) {
        return rpc(route, this.props.preview === false ? params : { ...params, preview: this.props.preview }, { silent: true });
    }

    async load(quiet) {
        try {
            const project = this.state.data ? this.state.data.project_id : this.props.project || null;
            const data = await this.call("/broker/data", { project_id: project });
            const text = JSON.stringify(data);
            if (text === this.seen) {
                return;
            }
            const same = this.seen && JSON.stringify(data.scene) === JSON.stringify(this.state.data.scene);
            this.seen = text;
            // the city is built again only when one of its units changed
            this.state.data = same ? { ...data, scene: this.state.data.scene } : data;
            this.afterLoad(data);
        } catch (error) {
            if (!quiet) {
                this.state.error = this.why(error);
            }
        }
    }

    afterLoad(data) {
        const units = new Map(this.units.map((u) => [u.id, u]));
        this.state.compare = this.state.compare.filter((id) => units.has(id));
        if (this.state.unit) {
            const unit = units.get(this.state.unit.id);
            if (!unit) {
                this.say(sprintf(_t("Unit %s is no longer available."), this.state.unit.code), "warn");
                this.onUnit(null);
            } else {
                this.state.unit = unit;
            }
        }
        if (!this.state.wish.down && this.units.length) {
            const plans = this.units.flatMap((u) => u.plans);
            const middle = (key) => plans.map((p) => p[key]).filter(Boolean).sort((a, b) => a - b)[Math.floor(plans.length / 3)] || 0;
            Object.assign(this.state.wish, { down: this.round(middle("down")), monthly: this.round(middle("monthly")) });
        }
        document.title = data.company;
    }

    why(error) {
        return (error && error.data && error.data.message) || _t("Something went wrong. Check your connection and try again.");
    }

    get units() {
        const scene = this.state.data && this.state.data.scene;
        return scene ? scene.zones.flatMap((z) => z.buildings.flatMap((b) => b.floors.flatMap((f) => f.units.filter((u) => !u.closed)
            .map((u) => Object.assign(u, { where: [z.name, b.name, f.name].filter(Boolean).join(" · ") }))))) : [];
    }

    get openUnits() {
        return this.units.filter((u) => u.state === 0);
    }

    get labels() {
        return [_t("Available"), _t("You asked for it"), _t("Held for your client"), _t("Not offered")];
    }

    short(amount) {
        const value = Math.abs(amount || 0), [cut, digits] = value >= 1e6 ? [1e6, 2] : value >= 1e4 ? [1e3, 0] : value >= 1e3 ? [1e3, 1] : [1, 0];
        const text = (amount / cut).toLocaleString("en-US", { maximumFractionDigits: digits });
        return sprintf(cut === 1e6 ? _t("%s M") : cut === 1e3 ? _t("%s K") : "%s", text);
    }

    round(value) {
        const step = Math.pow(10, Math.max(Math.floor(Math.log10(value || 1)) - 1, 0));
        return Math.ceil(value / step) * step;
    }

    // ── what the page shows ──────────────────────────────────────────
    get tabs() {
        const { clients, requests } = this.state.data;
        return [
            { key: "city", icon: "fa-building", label: _t("Units"), count: this.openUnits.length },
            { key: "clients", icon: "fa-users", label: _t("My Clients"), count: clients.length },
            { key: "requests", icon: "fa-hand-paper-o", label: _t("My Requests"), count: requests.filter((r) => r.state === "waiting").length },
        ];
    }

    setTab(key) {
        this.state.tab = this.state.tab === key ? "city" : key;
    }

    async setProject(ev) {
        this.onUnit(null);
        this.city && this.city.closeUnit();
        this.state.data.project_id = Number(ev.target.value);
        this.state.wish.down = 0;
        await this.load();
    }

    async setLang(code) {
        await rpc("/broker/lang", { code });
        window.location.reload();
    }

    get types() {
        return [...new Set(this.openUnits.map((u) => u.type).filter(Boolean))];
    }

    get limits() {
        const plans = this.openUnits.flatMap((u) => u.plans), most = (key) => this.round(Math.max(1, ...plans.map((p) => p[key])));
        const down = most("down"), monthly = most("monthly");
        return { down, monthly, area: Math.ceil(Math.max(1, ...this.openUnits.map((u) => u.area))), stepDown: Math.max(1, down / 200), stepMonthly: Math.max(1, monthly / 200) };
    }

    get matches() {
        return this.openUnits.map((unit) => ({ unit, plan: matchOf(unit, this.state.wish) })).filter((m) => m.plan)
            .sort((a, b) => b.unit.area - a.unit.area || a.unit.price - b.unit.price);
    }

    // ── a unit ───────────────────────────────────────────────────────
    async onUnit(unit) {
        this.state.unit = unit;
        this.state.detail = null;
        this.state.photo = 0;
        if (!unit) {
            return;
        }
        this.state.plan = 0;
        try {
            const detail = await this.call("/broker/unit", { unit_id: unit.id });
            if (this.state.unit && this.state.unit.id === unit.id) {
                this.state.detail = detail;
                const best = matchOf(unit, this.state.wish);
                if (this.state.lens === "match" && best) {
                    this.state.plan = Math.max(0, detail.plans.findIndex((p) => p.id === best.id));
                }
            }
        } catch (error) {
            this.say(this.why(error), "warn");
            this.load(true);
        }
    }

    photoUrl(path) {
        return this.props.preview === false ? path : `${path}?preview=${this.props.preview}`;
    }

    get plan() {
        const { detail, plan } = this.state;
        return detail && detail.plans[plan];
    }

    rowsOf(plan) {
        const names = { contracting: _t("Down payment"), reservation: _t("Reservation"), installment: _t("Installments"), delivery: _t("On delivery"), maintenance: _t("Maintenance") };
        return plan.rows.map((row, i) => ({
            key: i, label: names[row.type] || row.type, color: TONES[row.type] || "#7c89ad", total: row.total, share: (row.total / plan.total) * 100,
            detail: row.count > 1 ? sprintf(_t("%(count)s × %(amount)s, %(every)s"), { count: row.count, amount: this.money(row.each), every: this.every(row) }) : "",
        }));
    }

    every(row) {
        if (row.period !== "month") {
            return sprintf(_t("every %s days"), row.every);
        }
        return { 1: _t("every month"), 3: _t("every 3 months"), 6: _t("every 6 months"), 12: _t("every year") }[row.every] || sprintf(_t("every %s months"), row.every);
    }

    factsOf(unit) {
        const rows = [[_t("Area"), unit.area && sprintf(_t("%s m²"), unit.area)], [_t("Price per m²"), unit.area && this.money(unit.price / unit.area)],
                      [_t("Rooms"), unit.rooms], [_t("Bathrooms"), unit.baths], [_t("Finishing"), unit.finishing], [_t("Delivery"), this.date(unit.delivery)]];
        return rows.filter(([, value]) => value).map(([label, value]) => ({ label, value: String(value) }));
    }

    lookOut() {
        this.city.stopTour();
        this.city.lookFrom(this.city.state.unit);
    }

    goTo(id) {
        this.state.tab = "city";
        this.state.comparing = false;
        if (!this.city || !this.city.show(id)) {
            this.say(_t("This unit is not in the project you are looking at."), "warn");
        }
    }

    // ── comparing ────────────────────────────────────────────────────
    toggleCompare(unit) {
        const at = this.state.compare.indexOf(unit.id);
        if (at >= 0) {
            this.state.compare.splice(at, 1);
        } else if (this.state.compare.length < 3) {
            this.state.compare.push(unit.id);
        } else {
            this.say(_t("You can compare three units at most."), "warn");
        }
    }

    get compared() {
        return this.state.compare.map((id) => this.units.find((u) => u.id === id)).filter(Boolean);
    }

    get compareRows() {
        const units = this.compared, low = (list) => Math.min(...list), high = (list) => Math.max(...list);
        const line = (label, get, show, best) => {
            const values = units.map(get), good = best && values.every(Boolean) && new Set(values).size > 1 ? best(values) : null;
            return { label, cells: values.map((v) => ({ text: v ? show(v) : "—", best: good !== null && v === good })) };
        };
        const down = (u) => Math.min(...u.plans.map((p) => p.down)), text = (v) => String(v);
        return [
            line(_t("Price"), (u) => u.price, this.money, low),
            line(_t("Area"), (u) => u.area, (v) => sprintf(_t("%s m²"), v), high),
            line(_t("Price per m²"), (u) => u.area && u.price / u.area, this.money, low),
            line(_t("Smallest down payment"), (u) => u.plans.length && down(u), this.money, low),
            line(_t("Installment from"), (u) => u.monthly, this.money, low),
            line(_t("Unit type"), (u) => u.type, text), line(_t("Rooms"), (u) => u.rooms, text), line(_t("Finishing"), (u) => u.finishing, text),
            line(_t("Delivery"), (u) => u.delivery, this.date),
        ];
    }

    // ── clients and requests ─────────────────────────────────────────
    get activeClients() {
        return this.state.data.clients.filter((c) => c.state === "protected");
    }

    clientState(client) {
        return { protected: sprintf(client.left === 1 ? _t("Protected for one more day") : _t("Protected for %s more days"), client.left), expired: _t("Protection is over"),
                 won: _t("Bought"), closed: _t("Closed") }[client.state];
    }

    requestState(row) {
        return { waiting: _t("Waiting for an answer"), held: sprintf(_t("Held until %s"), this.date(row.until)), ended: _t("The hold is over"), refused: _t("Refused or withdrawn") }[row.state];
    }

    openSheet(name) {
        this.state.sheet = name;
    }

    async send(work, done) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            await work();
            this.say(done, "good");
            this.state.sheet = null;
        } catch (error) {
            this.say(this.why(error), "warn");
        }
        this.state.busy = false;
        await this.load(true);
    }

    submitClient(ev) {
        const values = Object.fromEntries(new FormData(ev.target));
        const hold = this.state.sheet === "hold", unit = this.state.unit;
        if (unit && unit.state === 0) {
            values.unit_id = unit.id;
        }
        return this.send(async () => {
            const { id } = await this.call("/broker/client", { values });
            if (hold) {
                await this.call("/broker/hold", { unit_id: unit.id, lead_id: id, note: values.note });
            }
        }, hold ? _t("The client is registered and the request was sent.") : _t("The client is registered in your name."));
    }

    submitHold(ev) {
        const { lead_id, note } = Object.fromEntries(new FormData(ev.target)), unit = this.state.unit;
        return this.send(() => this.call("/broker/hold", { unit_id: unit.id, lead_id: Number(lead_id), note }), _t("Your request was sent. The answer will appear here."));
    }

    withdraw(row) {
        return this.send(() => this.call("/broker/hold/cancel", { request_id: row.id }), _t("The request was withdrawn."));
    }

    say(text, tone) {
        const toast = { id: Math.random(), text, tone };
        this.state.toasts.push(toast);
        setTimeout(() => (this.state.toasts = this.state.toasts.filter((t) => t.id !== toast.id)), 6000);
    }
}

whenReady(async () => {
    const env = makeEnv();
    await startServices(env);
    const app = new App(BrokerApp, {
        getTemplate, env, props: odoo.newskyBroker, dev: env.debug, translateFn: appTranslateFn, translatableAttributes: ["data-tooltip"],
    });
    await app.mount(document.body);
});
