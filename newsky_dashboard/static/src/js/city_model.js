/** @odoo-module **/
// What the city is made of (blocks placed from the plan of the project) and what its colours say (the nine dimensions).
import { _t } from "@web/core/l10n/translation";
import { sprintf } from "@web/core/utils/strings";
import { layoutProject, STATE_COLORS } from "./project_scene";
import { STRIDE } from "./city_engine";

export const STOREY = 0.74;
const WALL = 0.67;
const NONE = "#59627c"; // a unit the current dimension says nothing about
// fixed order, told apart with colour blindness on a dark ground
const KINDS = ["#338ced", "#e76624", "#00a888", "#c65bd0", "#d9a514", "#7c89ad"];
const RAMPS = {
    price: ["#173a5e", "#2467a8", "#3a97e8", "#79c4ff"],
    area: ["#33205f", "#5e35b1", "#9163ee", "#cdb4ff"],
    demand: ["#4f1740", "#9c2174", "#e0409f", "#ff86c8"],
    paid: ["#12402c", "#167a4c", "#25b871", "#94f2bd"],
    late: ["#5a1613", "#a32219", "#ea3b2a", "#ff9a7d"],
    delivery: ["#4a3205", "#8d6109", "#d39a16", "#ffdc7a"],
    floor: ["#0b3b45", "#0f6f80", "#19a7bd", "#8be9f5"],
};

export function rgb(hex) {
    const n = parseInt(hex.slice(1), 16);
    // the screen brightens the picture, the light needs the plain value
    return [n >> 16, (n >> 8) & 255, n & 255].map((c) => Math.pow(c / 255, 1.9));
}

function mixHex(a, b, t) {
    const part = (hex, i) => parseInt(hex.slice(1 + i * 2, 3 + i * 2), 16);
    return "#" + [0, 1, 2].map((i) => Math.round(part(a, i) + (part(b, i) - part(a, i)) * t).toString(16).padStart(2, "0")).join("");
}

function ramp(name, t) {
    const steps = RAMPS[name], x = Math.min(Math.max(t, 0), 1) * (steps.length - 1), i = Math.min(Math.floor(x), steps.length - 2);
    return mixHex(steps[i], steps[i + 1], x - i);
}

/** The nine dimensions. Each one is offered only when the user may read what it shows. */
export function dimensions() {
    return [
        { key: "state", icon: "fa-th-large", label: _t("Status"), hint: _t("Which units are for sale, reserved, sold or blocked") },
        { key: "price", icon: "fa-tag", label: _t("Price per m²"), hint: _t("The lighter the unit, the higher its price per square metre") },
        { key: "area", icon: "fa-arrows-alt", label: _t("Area"), hint: _t("The lighter the unit, the larger it is") },
        { key: "type", icon: "fa-home", label: _t("Unit type"), hint: _t("One colour for each type of unit") },
        { key: "demand", icon: "fa-heart", label: _t("Demand"), hint: _t("A beam of light above each unit customers ask for"), needs: "demand" },
        { key: "time", icon: "fa-clock-o", label: _t("Time"), hint: _t("Play the sales again, day by day"), needs: "signed" },
        { key: "paid", icon: "fa-money", label: _t("Collection"), hint: _t("Share of each contract already paid"), needs: "paid" },
        { key: "late", icon: "fa-exclamation-triangle", label: _t("Overdue"), hint: _t("Units with installments past their date"), needs: "paid" },
        { key: "delivery", icon: "fa-key", label: _t("Delivery"), hint: _t("The lighter the unit, the later its delivery year") },
    ];
}

/** Places everything, in the space of the engine: x and z on the ground, y up, the project in the middle. */
export function planCity(scene) {
    const plan = layoutProject(scene);
    const cx = plan.w / 2, cz = plan.d / 2;
    const units = [], buildings = [];
    let order = 0;
    for (const zone of plan.zones) {
        for (const building of zone.buildings) {
            const x = zone.x + 0.8 + building.x - cx, z = zone.y + 0.8 + building.y - cz;
            const delay = 0.35 + order++ * 0.12;
            const place = { name: building.name, zone: zone.name, x: x + building.w / 2, z: z + building.d / 2, w: building.w, d: building.d,
                            levels: building.levels, detached: building.detached, units: [] };
            for (const box of building.boxes) {
                const unit = { ...box.unit, building: box.building, zone: box.zone, floor: box.floor, level: box.level, roof: box.roof, place,
                               x: x + box.dx + 0.47, z: z + box.dy + 0.47, y: 0.12 + box.level * STOREY,
                               delay: delay + box.level * 0.16, seed: (units.length * 0.618) % 1 };
                units.push(unit);
                place.units.push(unit);
            }
            place.delay = delay;
            buildings.push(place);
        }
    }
    const zones = plan.zones.map((z) => ({ name: z.name, x: z.x + z.w / 2 - cx, z: z.y + z.d / 2 - cz, w: z.w, d: z.d }));
    return { units, buildings, zones, w: plan.w, d: plan.d, reach: Math.hypot(plan.w, plan.d) / 2 + 2,
             high: Math.max(...buildings.map((b) => b.levels), 1) * STOREY };
}

class Blocks {
    constructor() {
        this.data = [];
    }
    add(x, y, z, w, h, d, color, { kind = 0, glow = 0, seed = 0, level = 0, delay = -100, dim = 0, lit = 0 } = {}) {
        this.data.push(x, y, z, kind, w, h, d, seed, ...color, glow, level, delay, dim, lit);
    }
    get array() {
        return new Float32Array(this.data);
    }
}

function random(seed) {
    let s = seed;
    return () => {
        s = (s * 16807) % 2147483647;
        return s / 2147483647;
    };
}

/** Everything that does not change with the data. */
export function buildSurroundings(city) {
    const solid = new Blocks(), balls = new Blocks(), far = new Blocks(), light = new Blocks();
    const next = random(77);
    const asphalt = [0.075, 0.08, 0.1], grass = [0.13, 0.3, 0.12], stone = [0.52, 0.5, 0.46], white = [0.6, 0.61, 0.63], trunk = [0.2, 0.12, 0.07];
    const lamp = [1.7, 1.15, 0.6], neon = [0.05, 0.75, 1.1];
    const road = 2.1, W = city.w + road * 2, D = city.d + road * 2;
    // the island
    solid.add(0, -0.72, 0, W + 0.9, 0.62, D + 0.9, [0.3, 0.27, 0.23]);
    solid.add(0, -0.1, 0, W + 0.5, 0.1, D + 0.5, stone);
    solid.add(0, -0.02, 0, W, 0.03, D, asphalt, { kind: 5 });
    for (const [x, z, w, d] of [[0, (D + 0.94) / 2, W + 0.94, 0.05], [0, -(D + 0.94) / 2, W + 0.94, 0.05],
                                [(W + 0.94) / 2, 0, 0.05, D + 0.94], [-(W + 0.94) / 2, 0, 0.05, D + 0.94]]) {
        solid.add(x, -0.24, z, w, 0.05, d, neon, { kind: 2, glow: 0.7 });
    }
    // dashes of the ring road
    const ringW = city.w / 2 + road / 2, ringD = city.d / 2 + road / 2;
    for (let x = -ringW; x < ringW; x += 0.7) {
        solid.add(x, 0.005, ringD, 0.3, 0.012, 0.035, white);
        solid.add(x, 0.005, -ringD, 0.3, 0.012, 0.035, white);
    }
    for (let z = -ringD; z < ringD; z += 0.7) {
        solid.add(ringW, 0.005, z, 0.035, 0.012, 0.3, white);
        solid.add(-ringW, 0.005, z, 0.035, 0.012, 0.3, white);
    }
    const tree = (x, z, size) => {
        solid.add(x, 0.05, z, 0.05 * size, 0.3 * size, 0.05 * size, trunk);
        const green = [0.09 + next() * 0.09, 0.27 + next() * 0.16, 0.08];
        balls.add(x, 0.2 * size, z, 0.46 * size, 0.46 * size, 0.46 * size, green, { kind: 3 });
        balls.add(x + 0.05, 0.42 * size, z - 0.03, 0.32 * size, 0.34 * size, 0.32 * size, green.map((v) => v * 1.25), { kind: 3 });
    };
    const post = (x, z, dx, dz) => {
        solid.add(x, 0, z, 0.03, 0.85, 0.03, [0.2, 0.22, 0.28]);
        solid.add(x + dx * 0.12, 0.84, z + dz * 0.12, 0.05 + Math.abs(dx) * 0.2, 0.03, 0.05 + Math.abs(dz) * 0.2, lamp, { kind: 2, glow: 1.6 });
        light.add(x + dx * 0.35, 0.022, z + dz * 0.35, 2.1, 0.001, 2.1, [1, 0.62, 0.28], { kind: 8, glow: 0.42 });
    };
    for (const zone of city.zones) {
        solid.add(zone.x, 0, zone.z, zone.w, 0.05, zone.d, stone);
        solid.add(zone.x, 0.04, zone.z, zone.w - 0.3, 0.04, zone.d - 0.3, grass);
        const hw = zone.w / 2 - 0.36, hd = zone.d / 2 - 0.36;
        for (let x = -hw; x <= hw + 0.01; x += (2 * hw) / Math.max(1, Math.round(hw * 1.5))) {
            for (const side of [-hd, hd]) {
                tree(zone.x + x, zone.z + side, 0.75 + next() * 0.45);
            }
        }
        for (let z = -hd + 1; z <= hd - 0.9; z += 1.1) {
            for (const side of [-hw, hw]) {
                tree(zone.x + side, zone.z + z, 0.7 + next() * 0.45);
            }
        }
    }
    // what no zone uses is a park
    const free = (x, z) => city.zones.every((o) => Math.abs(x - o.x) > o.w / 2 + 0.95 || Math.abs(z - o.z) > o.d / 2 + 0.95);
    const cols = Math.floor(city.w), rows = Math.floor(city.d);
    for (let i = 0; i < cols; i++) {
        for (let j = 0; j < rows; j++) {
            const w = city.w / cols, d = city.d / rows, x = (i + 0.5) * w - city.w / 2, z = (j + 0.5) * d - city.d / 2;
            if (!free(x, z)) {
                continue;
            }
            const path = [[1, 0], [-1, 0], [0, 1], [0, -1]].some(([a, b]) => !free(x + a * w, z + b * d) || Math.abs(x + a * w) > city.w / 2 || Math.abs(z + b * d) > city.d / 2);
            solid.add(x, 0, z, w, 0.05, d, path ? stone.map((v) => v * 0.75) : grass);
            if (path) {
                if ((i + j) % 2) {
                    tree(x, z, 0.8 + next() * 0.4);
                }
            } else if (next() < 0.62) {
                tree(x + next() * 0.5 - 0.25, z + next() * 0.5 - 0.25, 0.9 + next() * 0.7);
            }
        }
    }
    const step = Math.max(1.9, (city.w + city.d) / 30);
    for (let x = -city.w / 2; x <= city.w / 2 + 0.1; x += step) {
        post(x, city.d / 2 + road - 0.1, 0, -1);
        post(x, -city.d / 2 - road + 0.1, 0, 1);
    }
    for (let z = -city.d / 2 + 1; z <= city.d / 2 - 0.9; z += step) {
        post(city.w / 2 + road - 0.1, z, -1, 0);
        post(-city.w / 2 - road + 0.1, z, 1, 0);
    }
    for (const b of city.buildings) {
        if (b.detached) {
            // a garden with its pool for each house
            for (const unit of b.units) {
                solid.add(unit.x, 0.075, unit.z, 1.5, 0.02, 1.5, [0.19, 0.4, 0.17]);
                solid.add(unit.x + 0.02, 0.085, unit.z + 0.62, 0.6, 0.025, 0.24, white);
                solid.add(unit.x + 0.02, 0.1, unit.z + 0.62, 0.52, 0.02, 0.17, [0.05, 0.55, 0.75], { kind: 6 });
            }
            continue;
        }
        solid.add(b.x, 0.06, b.z, b.w + 0.34, 0.06, b.d + 0.34, white.map((v) => v * 0.8));
        for (let level = 1; level <= b.levels; level++) {
            // the slab above each storey sticks out as a balcony
            solid.add(b.x, 0.12 + level * STOREY - (STOREY - WALL), b.z, b.w + (level === b.levels ? 0.06 : 0.17), STOREY - WALL, b.d + 0.17, white,
                { level: level - 1, delay: b.delay + (level - 1) * 0.16 });
        }
        const top = 0.12 + b.levels * STOREY, up = { level: b.levels - 1, delay: b.delay + b.levels * 0.16 };
        for (const [x, z, w, d] of [[0, 1, 1, 0], [0, -1, 1, 0], [1, 0, 0, 1], [-1, 0, 0, 1]]) {
            solid.add(b.x + x * (b.w / 2), top, b.z + z * (b.d / 2), w * b.w + 0.05, 0.11, d * b.d + 0.05, white, up);
        }
        solid.add(b.x - b.w * 0.18, top, b.z - b.d * 0.1, 0.5, 0.3, 0.42, [0.62, 0.64, 0.68], up);
        solid.add(b.x + b.w * 0.24, top, b.z + b.d * 0.18, 0.24, 0.13, 0.24, [0.45, 0.48, 0.55], up);
        solid.add(b.x + b.w * 0.24, top, b.z - b.d * 0.16, 0.24, 0.13, 0.24, [0.45, 0.48, 0.55], up);
        solid.add(b.x - b.w * 0.18, top + 0.3, b.z - b.d * 0.1, 0.02, 0.55, 0.02, [0.6, 0.6, 0.65], up);
        solid.add(b.x - b.w * 0.18, top + 0.85, b.z - b.d * 0.1, 0.06, 0.06, 0.06, [2.4, 0.1, 0.08], { ...up, kind: 2, glow: 1.4 });
    }
    // the city on the other shore
    const R = city.reach;
    for (let i = 0; i < 420; i++) {
        const angle = next() * Math.PI * 2, near = R * (4.4 + next() * 2.6);
        const tall = R * (0.12 + Math.pow(next(), 3) * 0.95) * (0.65 + 0.5 * Math.sin(angle * 3 + 1));
        const wide = R * (0.09 + next() * 0.13);
        far.add(Math.cos(angle) * near, -0.6, Math.sin(angle) * near, wide, Math.max(tall, R * 0.07), wide * (0.7 + next() * 0.6),
            [0.24, 0.27, 0.36].map((v) => v * (0.7 + next() * 0.6)), { kind: 4, seed: next() * 40 });
    }
    return { solid: solid.array, balls: balls.array, far: far.array, light: light.array, ring: { w: ringW, d: ringD } };
}

/** Cars of the ring road, at one moment. */
export function driveCars(ring, time) {
    const blocks = new Blocks();
    const sides = [2 * ring.w, 2 * ring.d, 2 * ring.w, 2 * ring.d], around = sides[0] + sides[1] + sides[2] + sides[3];
    const count = Math.min(18, Math.max(6, Math.round(around / 4.5)));
    const paints = [[0.75, 0.76, 0.8], [0.55, 0.05, 0.05], [0.05, 0.14, 0.42], [0.08, 0.09, 0.11], [0.85, 0.62, 0.1]];
    for (let i = 0; i < count; i++) {
        const way = i % 2 ? 1 : -1, lane = way * 0.42;
        let s = (((i / count) * around + way * time * (1.15 + (i % 5) * 0.03)) % around + around) % around, side = 0;
        while (s > sides[side]) {
            s -= sides[side];
            side = (side + 1) % 4;
        }
        const spots = [[-ring.w + s, -ring.d + lane, 1, 0], [ring.w - lane, -ring.d + s, 0, 1], [ring.w - s, ring.d - lane, -1, 0], [-ring.w + lane, ring.d - s, 0, -1]];
        const [x, z, fx, fz] = spots[side], dx = fx * way, dz = fz * way, along = Math.abs(dx);
        const w = along ? 0.44 : 0.2, d = along ? 0.2 : 0.44;
        blocks.add(x, 0.045, z, w, 0.09, d, paints[i % paints.length]);
        blocks.add(x - dx * 0.03, 0.13, z - dz * 0.03, along ? 0.24 : 0.17, 0.075, along ? 0.17 : 0.24, [0.05, 0.07, 0.1]);
        blocks.add(x + dx * 0.22, 0.07, z + dz * 0.22, along ? 0.02 : 0.17, 0.035, along ? 0.17 : 0.02, [2, 1.9, 1.6], { kind: 2, glow: 1.5 });
        blocks.add(x - dx * 0.22, 0.07, z - dz * 0.22, along ? 0.02 : 0.17, 0.035, along ? 0.17 : 0.02, [2, 0.06, 0.04], { kind: 2, glow: 1.2 });
    }
    return blocks.array;
}

/** Marks and legend for units coloured by a number: the lighter, the higher. */
export function readScale(units, name, value, text, extra) {
    const marks = units.map(() => ({ color: NONE, glow: 0, beam: 0, spark: 0, group: -1 })), legend = [];
    addScale(units, marks, legend, name, value, text, extra);
    return { marks, legend };
}

function addScale(units, marks, legend, name, value, text, extra) {
    const known = units.map(value), numbers = known.filter((v) => v !== null && v !== undefined);
    if (!numbers.length) {
        return;
    }
    const low = Math.min(...numbers), high = Math.max(...numbers);
    known.forEach((v, i) => {
        if (v !== null && v !== undefined) {
            const t = share(v, low, high);
            Object.assign(marks[i], { color: ramp(name, t), group: 0 }, extra ? extra(t, v) : {});
        }
    });
    legend.push({ ramp: `linear-gradient(90deg, ${RAMPS[name].join(",")})`, low: text(low), high: high > low ? text(high) : "" });
    if (numbers.length < units.length) {
        legend.push({ color: NONE, label: _t("Not concerned"), count: units.length - numbers.length, group: -1 });
    }
}

const share = (value, low, high) => (high > low ? (value - low) / (high - low) : 0.6);

/** Colour, glow and legend of every unit for one dimension. ``day``: the day shown by the time dimension. */
export function readDimension(key, units, { labels, money, count, day }) {
    const marks = units.map(() => ({ color: NONE, glow: 0, beam: 0, spark: 0, group: -1 }));
    const legend = [];
    const scale = (name, value, text, extra) => addScale(units, marks, legend, name, value, text, extra);
    const chips = (names, colors, groupOf) => {
        const counts = names.map(() => 0);
        units.forEach((unit, i) => {
            const group = groupOf(unit);
            counts[group]++;
            Object.assign(marks[i], { color: colors[group], group });
        });
        names.forEach((label, group) => counts[group] && legend.push({ color: colors[group], label, count: counts[group], group }));
    };
    if (key === "state" || key === "time") {
        const past = (u) => {
            if (key === "state" || !day) {
                return u.state;
            }
            if (u.state === 2 && u.signed) {
                return u.signed <= day ? 2 : 0;
            }
            return u.state === 1 && u.reserved && u.reserved > day ? 0 : u.state;
        };
        chips(labels, STATE_COLORS, past);
    } else if (key === "price") {
        scale("price", (u) => (u.area && u.price ? u.price / u.area : null), money);
    } else if (key === "area") {
        scale("area", (u) => u.area || null, (v) => sprintf(_t("%s m²"), count(v)));
    } else if (key === "type") {
        const names = [...new Set(units.map((u) => u.type || _t("Not set")))];
        const shown = names.length > KINDS.length ? [...names.slice(0, KINDS.length - 1), _t("Other")] : names;
        chips(shown, KINDS, (u) => {
            const at = shown.indexOf(u.type || _t("Not set"));
            return at < 0 ? shown.length - 1 : at;
        });
    } else if (key === "demand") {
        scale("demand", (u) => u.demand || null, count, (t) => ({ glow: 0.25 + t * 0.5, beam: 0.45 + t * 0.55 }));
    } else if (key === "paid") {
        scale("paid", (u) => (u.due ? (u.paid || 0) / u.due : null), (v) => `${Math.round(v * 100)}%`, (t, v) => ({ glow: v * 0.5, spark: v }));
    } else if (key === "late") {
        scale("late", (u) => u.late || null, money, (t) => ({ glow: -(0.45 + t * 0.55), beam: 0.12 + t * 0.2 }));
    } else if (key === "delivery") {
        scale("delivery", (u) => (u.delivery ? Number(u.delivery.slice(0, 4)) : null), (v) => String(v));
    }
    return { marks, legend };
}

/** Writes the units: ``look`` has, for each one, the colour, glow, dim and lit share shown now. */
export function writeUnits(units, look, walls, roofs) {
    let w = 0, r = 0;
    units.forEach((unit, i) => {
        const at = i * 7;
        const put = (data, offset, y, wide, high, kind) => {
            data.set([unit.x, y, unit.z, kind, wide, high, wide, unit.seed, look[at], look[at + 1], look[at + 2], look[at + 3],
                      unit.level, unit.delay + (kind ? 0 : 0.2), look[at + 4], look[at + 5]], offset);
        };
        put(walls, w, unit.y, 0.94, WALL, 1);
        w += STRIDE;
        if (unit.roof) {
            put(roofs, r, unit.y + WALL, 1.12, 0.42, 0);
            r += STRIDE;
        }
    });
}
