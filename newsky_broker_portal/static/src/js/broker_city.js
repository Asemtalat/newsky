/** @odoo-module **/
// The city as a broker sees it: nine dimensions made for selling, the view from each unit, and a story for the client.
import { _t } from "@web/core/l10n/translation";
import { sprintf } from "@web/core/utils/strings";
import { CityView } from "@newsky_dashboard/js/city_view";
import { VIEW } from "@newsky_dashboard/js/giza";
import { STOREY, readDimension, readScale, rgb } from "@newsky_dashboard/js/city_model";

const AHEAD = 9; // how far the eye looks from a balcony
const clamp = (v, low, high) => Math.min(Math.max(v, low), high);

/** Does one of the payment plans of the unit suit the client? Returns the best one. */
export function matchOf(unit, wish) {
    if (unit.closed || unit.state !== 0 || (wish.type && unit.type !== wish.type) || (wish.area && unit.area < wish.area)) {
        return null;
    }
    const plans = (unit.plans || []).filter((p) => p.down <= wish.down && p.monthly <= wish.monthly);
    if (!plans.length) {
        return null;
    }
    // the closer to what the client can pay, the better the unit he gets for it
    const use = (p) => (p.down / Math.max(wish.down, 1) + p.monthly / Math.max(wish.monthly, 1)) / 2;
    return plans.reduce((a, b) => (use(b) > use(a) ? b : a), plans[0]);
}

export class BrokerCity extends CityView {
    static template = "newsky_broker_portal.City";
    static props = {
        scene: Object,
        highlight: Number,
        labels: Array,
        formatMoney: Function,
        compact: Function,
        formatDate: Function,
        onOpen: Function,
        wish: Object,
        register: Function,
        onLens: Function,
    };

    setup() {
        super.setup();
        this.keepsPlace = true;
        this.state.looking = false;
        this.blend = 0;
        this.props.register(this);
    }

    // ── nine dimensions ──────────────────────────────────────────────
    catalogue() {
        return [
            { key: "state", icon: "fa-th-large", label: _t("Availability"), hint: _t("What you can sell now, what you asked for and what is held for your clients") },
            { key: "price", icon: "fa-tag", label: _t("Price"), hint: _t("The lighter the unit, the higher its price") },
            { key: "meter", icon: "fa-area-chart", label: _t("Price per m²"), hint: _t("The lighter the unit, the higher its price per square metre") },
            { key: "area", icon: "fa-arrows-alt", label: _t("Area"), hint: _t("The lighter the unit, the larger it is") },
            { key: "type", icon: "fa-home", label: _t("Unit type"), hint: _t("One colour for each type of unit") },
            { key: "floor", icon: "fa-bars", label: _t("Floor"), hint: _t("The lighter the unit, the higher its floor") },
            { key: "monthly", icon: "fa-calendar", label: _t("Installment"), hint: _t("The easiest monthly installment of each unit") },
            { key: "delivery", icon: "fa-key", label: _t("Delivery"), hint: _t("The lighter the unit, the later its delivery year") },
            { key: "match", icon: "fa-magic", label: _t("Client's budget"), hint: _t("Beams of light on the units your client can pay for") },
        ];
    }

    read(key, units, options) {
        const { compact } = this.props, open = (u) => !u.closed;
        const number = (get) => (u) => (open(u) ? get(u) || null : null);
        let result;
        if (key === "price") {
            result = readScale(units, "price", number((u) => u.price), compact);
        } else if (key === "meter") {
            result = readScale(units, "demand", number((u) => u.area && u.price / u.area), compact);
        } else if (key === "area") {
            result = readScale(units, "area", number((u) => u.area), (v) => sprintf(_t("%s m²"), options.count(v)));
        } else if (key === "floor") {
            result = readScale(units, "floor", (u) => (open(u) && !u.roof ? u.level + 1 : null), (v) => String(v));
        } else if (key === "monthly") {
            result = readScale(units, "paid", number((u) => u.monthly), compact, (t) => ({ glow: (1 - t) * 0.3 }));
        } else if (key === "delivery") {
            result = readScale(units, "delivery", number((u) => u.delivery && Number(u.delivery.slice(0, 4))), (v) => String(v));
        } else if (key === "match") {
            const found = units.map((u) => matchOf(u, this.props.wish));
            result = {
                marks: found.map((plan) => (plan ? { color: "#00c896", glow: 0.45, beam: 0.75, spark: 0.3, group: 0 } : { color: "#6a645a", glow: 0, beam: 0, spark: 0, group: -1 })),
                legend: [{ color: "#00c896", label: _t("Within the budget"), count: found.filter(Boolean).length, group: 0 }],
            };
        } else if (key === "type") {
            // the types of the closed units are not known
            const inside = units.filter(open), part = readDimension("type", inside, options), marks = new Map(inside.map((u, i) => [u, part.marks[i]]));
            result = { marks: units.map((u) => marks.get(u)), legend: part.legend };
        } else {
            result = readDimension("state", units, options);
        }
        units.forEach((unit, i) => {
            if (unit.closed) {
                result.marks[i] = { color: "#5d584f", glow: 0, beam: 0, spark: 0, group: key === "state" ? 3 : -1 };
            }
        });
        return result;
    }

    aim() {
        super.aim();
        if (this.marks && this.engine) {
            this.city.units.forEach((unit, i) => {
                if (unit.closed) {
                    this.wish.set(rgb("#5d584f"), i * 7);
                    this.wish.set([0, 0.35, 0.05, 0], i * 7 + 3);
                }
            });
        }
    }

    chooseLens(key) {
        super.chooseLens(key);
        this.props.onLens(key);
        const row = this.root.el.querySelector(".ns3-lenses"), button = row && row.querySelectorAll("button")[this.lenses.findIndex((lens) => lens.key === key)];
        if (button && row.scrollWidth > row.clientWidth) {
            row.scrollBy({ left: button.getBoundingClientRect().left - row.getBoundingClientRect().left - row.clientWidth / 3, behavior: this.reduced ? "auto" : "smooth" });
        }
    }

    // ── camera ───────────────────────────────────────────────────────
    get hero() {
        return document.documentElement;
    }

    free() {
        const box = this.canvas.el.getBoundingClientRect(), wide = box.width > 900;
        const sheet = this.state.looking ? 0 : this.state.unit ? 0.62 : this.state.lens === "match" ? 0.56 : 0, card = sheet ? 400 : 0;
        const rtl = document.body.classList.contains("o_rtl");
        return wide ? { width: box.width - 250, height: box.height, shift: [((card - 60) / box.width) * (rtl ? 1 : -1), 0.03] }
            
            // on a phone the sheet covers the bottom: the middle of what is left above it, under the bars
            : { width: box.width, height: box.height, shift: [0, sheet ? sheet - 0.14 : 0] };
    }

    wheel(ev) {
        ev.preventDefault();
        this.zoom(Math.exp(clamp(ev.deltaY, -60, 60) * 0.004));
    }

    /** The outer side of the unit with the longest view: how far it sees before another building. */
    openSide(unit) {
        const eye = unit.y + 0.42, out = [unit.x - unit.place.x, unit.z - unit.place.z];
        const far = ([dx, dz]) => {
            const walls = unit.place.units.filter((u) => u !== unit && u.level === unit.level).map((u) => ({ x: u.x, z: u.z, w: 0.94, d: 0.94 }))
                .concat(this.city.buildings.filter((b) => b !== unit.place && 0.12 + b.levels * STOREY > eye));
            return Math.min(40, ...walls.map((b) => {
                const ahead = dx ? (b.x - unit.x) * dx - b.w / 2 : (b.z - unit.z) * dz - b.d / 2;
                const beside = dx ? Math.abs(b.z - unit.z) < b.d / 2 + 0.3 : Math.abs(b.x - unit.x) < b.w / 2 + 0.3;
                return beside && ahead > 0 ? ahead : Infinity;
            }));
        };
        // the pyramids are worth a shorter view
        const score = (side) => far(side) + (side[0] * out[0] + side[1] * out[1]) * 0.5 + (side[0] * VIEW[0] + side[1] * VIEW[1]) * 14;
        return [[0, 1], [1, 0], [0, -1], [-1, 0]].reduce((a, b) => (score(b) > score(a) ? b : a));
    }

    /** How far the eye sees from a place before a building, in one direction. */
    sees([x, y, z], az) {
        const dx = Math.sin(az), dz = Math.cos(az);
        return Math.min(60, ...this.city.buildings.flatMap((b) => (b.detached ? b.units.map((u) => ({ x: u.x, z: u.z, w: 1, d: 1, levels: 1 })) : [b]))
            .filter((b) => 0.12 + b.levels * STOREY > y).map((b) => {
                const over = (from, way, at, size) => [(at - size / 2 - from) / (way || 1e-6), (at + size / 2 - from) / (way || 1e-6)].sort((p, q) => p - q);
                const [near, far] = over(x, dx, b.x, b.w + 0.2), [low, high] = over(z, dz, b.z, b.d + 0.2);
                const enter = Math.max(near, low);
                return enter <= Math.min(far, high) && enter > 0.05 ? enter : Infinity;
            }));
    }

    /** Stands on the balcony of the unit and looks out: at the pyramids when nothing hides them. */
    lookFrom(unit) {
        const side = unit.roof ? [0, -1] : this.openSide(unit), front = Math.atan2(side[0], side[1]), giza = Math.atan2(...VIEW);
        const apart = (az) => Math.abs(Math.atan2(Math.sin(giza - az), Math.cos(giza - az)));
        this.spot = [unit.x + side[0] * 0.82, unit.y + (unit.roof ? 0.75 : 0.42), unit.z + side[1] * 0.82];
        const clear = (az) => [-0.42, -0.2, 0, 0.2, 0.42].reduce((sum, wide) => sum + Math.min(this.sees(this.spot, az + wide), 25), 0);
        const best = [-0.9, -0.75, -0.6, -0.45, -0.3, -0.15, 0, 0.15, 0.3, 0.45, 0.6, 0.75, 0.9].map((turn) => front + turn)
            .map((az) => ({ az, room: clear(az) - apart(az) * 16 })).reduce((p, q) => (q.room > p.room ? q : p));
        this.head = { az: best.az, pitch: unit.level > 1 ? -0.03 : 0.03 };
        Object.assign(this.state, { looking: true, open: false, tip: null });
        this.wake();
    }

    // from a balcony the neighbours are houses, not figures
    get natural() {
        return this.state.looking || super.natural;
    }

    get looksAround() {
        return Boolean(this.blend) !== this.state.looking;
    }

    lookAway() {
        this.state.looking = false;
        this.wake();
    }

    viewpoint(c, dt = 0.016) {
        const orbit = super.viewpoint(c);
        const goal = this.state.looking ? 1 : 0;
        this.blend = this.reduced ? goal : Math.abs(goal - this.blend) < 0.001 ? goal : this.blend + (goal - this.blend) * (1 - Math.exp(-dt * 2.6));
        if (!this.blend || !this.spot) {
            return orbit;
        }
        if (this.state.looking && this.state.turning && !this.pointers.size) {
            this.head.az += Math.sin(this.time * 0.35) * dt * 0.09; // a slow glance around
        }
        const flat = Math.cos(this.head.pitch), t = this.blend * this.blend * (3 - 2 * this.blend);
        const ahead = [Math.sin(this.head.az) * flat, Math.sin(this.head.pitch), Math.cos(this.head.az) * flat].map((v, i) => this.spot[i] + v * AHEAD);
        const mix = (a, b) => a.map((v, i) => v + (b[i] - v) * t);
        return { eye: mix(orbit.eye, this.spot), target: mix(orbit.target, ahead) };
    }

    placeTags() {
        super.placeTags();
        if (this.state.looking) {
            for (const building of this.city.buildings) {
                if (building.tag) {
                    building.tag.style.opacity = 0;
                    building.tag.style.pointerEvents = "none";
                }
            }
        }
    }

    // ── pointer ──────────────────────────────────────────────────────
    pick(ev) {
        const hit = this.state.looking ? null : super.pick(ev);
        return hit && !hit.unit.closed ? hit : null;
    }

    onPointerMove(ev) {
        const held = this.pointers.get(ev.pointerId);
        if (!held || !this.state.looking) {
            return super.onPointerMove(ev);
        }
        const dx = ev.clientX - held.x, dy = ev.clientY - held.y;
        this.moved += Math.abs(dx) + Math.abs(dy);
        this.head.az += dx * 0.004;
        this.head.pitch = clamp(this.head.pitch + dy * 0.003, -0.7, 0.6);
        held.x = ev.clientX;
        held.y = ev.clientY;
        this.wake();
    }

    onPointerUp(ev) {
        if (this.state.looking) {
            this.pointers.delete(ev.pointerId);
            return;
        }
        super.onPointerUp(ev);
    }

    choose(unit) {
        super.choose(unit);
        this.props.onOpen(unit);
    }

    /** From a list of the page. */
    show(id) {
        const unit = this.city && this.city.units.find((u) => u.id === id);
        if (unit) {
            this.lookAway();
            this.stopTour();
            this.choose(unit);
        }
        return Boolean(unit);
    }

    closeUnit() {
        const was = this.state.unit;
        this.state.looking = false;
        super.closeUnit();
        if (was) {
            this.props.onOpen(null);
        }
    }

    facts(unit) {
        const { formatMoney, compact, labels } = this.props;
        const rows = [[_t("Status"), labels[unit.state]], [_t("Price"), formatMoney(unit.price)]];
        if (unit.area) {
            rows.push([_t("Area"), sprintf(_t("%s m²"), unit.area)]);
        }
        if (unit.monthly) {
            rows.push([_t("Installment from"), sprintf(_t("%s a month"), compact(unit.monthly))]);
        }
        return rows.map(([label, value]) => ({ label, value }));
    }

    // ── the story told to the client ─────────────────────────────────
    get tour() {
        const { compact, scene } = this.props, open = this.city.units.filter((u) => !u.closed && u.state === 0), steps = [];
        if (!open.length) {
            return [{ time: 5, lens: "state", light: "dusk", go: () => this.frameAll(), text: scene.project }];
        }
        const low = (key) => open.reduce((a, b) => ((key(b) || Infinity) < (key(a) || Infinity) ? b : a), open[0]);
        const top = (key) => open.reduce((a, b) => ((key(b) || 0) > (key(a) || 0) ? b : a), open[0]);
        const all = () => {
            this.near = false;
            this.frameAll();
        };
        const to = (unit, dist = 11) => () => {
            this.fly(unit.x, unit.y + 0.3, unit.z, dist);
            this.face(unit);
        };
        steps.push(this.opening);
        steps.push({ time: 6.5, lens: "state", light: "dusk", go: all, text: sprintf(
            _t("%(project)s: %(count)s units ready for you, from %(price)s."), { project: scene.project, count: open.length, price: compact(low((u) => u.price).price) }) });
        if (this.city.zones.length > 1) {
            for (const zone of this.city.zones.slice(0, 4)) {
                const inside = open.filter((u) => u.zone === zone.name);
                if (inside.length) {
                    const types = [...new Set(inside.map((u) => u.type).filter(Boolean))].join(_t(", "));
                    steps.push({ time: 5.5, lens: "type", light: "day", go: () => this.fly(zone.x, 1, zone.z, Math.max(zone.w, zone.d) * 2), text: sprintf(
                        types ? _t("%(zone)s: %(count)s units, %(types)s.") : _t("%(zone)s: %(count)s units."), { zone: zone.name, count: inside.length, types }) });
                }
            }
        }
        const easy = low((u) => u.monthly);
        if (easy.monthly) {
            steps.push({ time: 6, lens: "monthly", light: "dusk", go: to(easy), text: sprintf(
                _t("The easiest installment: %(amount)s a month, unit %(unit)s."), { amount: compact(easy.monthly), unit: easy.code }) });
        }
        const wide = top((u) => u.area);
        if (wide.area) {
            steps.push({ time: 6, lens: "area", light: "dusk", go: to(wide), text: sprintf(
                _t("The largest unit: %(area)s m², unit %(unit)s."), { area: wide.area, unit: wide.code }) });
        }
        const high = open.reduce((a, b) => (b.level > a.level ? b : a), open[0]);
        steps.push({ time: 9, lens: "state", light: "dusk", go: () => this.lookFrom(high), text: sprintf(_t("And this is the view from unit %s."), high.code) });
        return steps;
    }

    enter(index) {
        this.state.looking = false;
        super.enter(index);
    }

    stopTour() {
        if (this.state.step >= 0) {
            this.state.looking = false;
        }
        super.stopTour();
    }
}
