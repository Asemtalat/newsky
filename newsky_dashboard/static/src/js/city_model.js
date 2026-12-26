/** @odoo-module **/
// What the city is made of (blocks placed from the plan of the project) and what its colours say (the nine dimensions).
import { _t } from "@web/core/l10n/translation";
import { sprintf } from "@web/core/utils/strings";
import { layoutProject, STATE_COLORS } from "./project_scene";
import { STRIDE } from "./city_engine";
import { VIEW, buildSite, planSite } from "./giza";

export const STOREY = 0.74;
const WALL = 0.67;
const NONE = "#59627c"; // a unit the current dimension says nothing about
// fixed order, told apart with colour blindness on a dark ground
const KINDS = ["#338ced", "#e76624", "#00a888", "#c65bd0", "#d9a514", "#7c89ad"];
const RAMPS = {
    price: ["#1f5590", "#2f7cc6", "#3a97e8", "#79c4ff"],
    area: ["#50329a", "#5e35b1", "#9163ee", "#cdb4ff"],
    demand: ["#7f2368", "#9c2174", "#e0409f", "#ff86c8"],
    paid: ["#176844", "#167a4c", "#25b871", "#94f2bd"],
    late: ["#8c211b", "#a32219", "#ea3b2a", "#ff9a7d"],
    delivery: ["#7a540c", "#8d6109", "#d39a16", "#ffdc7a"],
    floor: ["#0f5f70", "#138398", "#19a7bd", "#8be9f5"],
};

export function rgb(hex) {
    const n = parseInt(hex.slice(1), 16);
    // the light needs the plain value, not the one written for the screen
    return [n >> 16, (n >> 8) & 255, n & 255].map((c) => Math.pow(c / 255, 2.2));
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
    for (const zone of plan.zones) {
        for (const building of zone.buildings) {
            const x = zone.x + 0.8 + building.x - cx, z = zone.y + 0.8 + building.y - cz;
                        const place = { name: building.name, zone: zone.name, x: x + building.w / 2, z: z + building.d / 2, w: building.w, d: building.d,
                            levels: building.levels, detached: building.detached, units: [] };
            for (const box of building.boxes) {
                const unit = { ...box.unit, building: box.building, zone: box.zone, floor: box.floor, level: box.level, roof: box.roof, place,
                               x: x + box.dx + 0.47, z: z + box.dy + 0.47, y: 0.12 + box.level * STOREY,
                               seed: (units.length * 0.618) % 1 };
                units.push(unit);
                place.units.push(unit);
            }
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
    add(x, y, z, w, h, d, color, { kind = 0, glow = 0, seed = 0, level = 0, delay = 0, dim = 0, lit = 0 } = {}) {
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
    const solid = new Blocks(), crowns = new Blocks(), palms = new Blocks(), light = new Blocks();
    const next = random(77), site = planSite(city.reach);
    const asphalt = rgb("#77746e"), grass = rgb("#6d7a45"), paving = rgb("#c4b59b"), kerb = rgb("#b5aa97"), plaster = rgb("#d9cbb2"), metal = rgb("#4a4a4c"), trunk = rgb("#6b5744");
    const lamp = [1.5, 0.95, 0.5];
    const road = 2.1, W = city.w + road * 2, D = city.d + road * 2;
    solid.add(0, -0.6, 0, W + 0.9, 0.595, D + 0.9, paving, { lit: 1 });
    solid.add(0, -0.02, 0, W, 0.03, D, asphalt, { kind: 5 });
    // the wall of the compound, open at its gate towards the road
    const hw = (W + 0.86) / 2, hd = (D + 0.86) / 2, gate = 1.5;
    const wall = (x, z, w, d) => {
        solid.add(x, 0, z, w, 0.27, d, plaster);
        solid.add(x, 0.27, z, w + 0.03, 0.025, d + 0.03, kerb);
    };
    wall(0, hd, 2 * hw, 0.07);
    wall(-hw, 0, 0.07, 2 * hd);
    wall(hw, 0, 0.07, 2 * hd);
    for (const side of [-1, 1]) {
        wall(side * (hw + gate) / 2, -hd, hw - gate, 0.07);
        solid.add(side * (gate - 0.05), 0, -hd, 0.34, 0.62, 0.3, plaster);
    }
    solid.add(0, 0.6, -hd, 2 * gate + 0.5, 0.09, 0.5, plaster);
    solid.add(0, -0.1, -hd - 0.9, 2 * gate - 0.5, 0.1, 1.9, asphalt, { kind: 5 });
    // dashes of the ring road
    const ringW = city.w / 2 + road / 2, ringD = city.d / 2 + road / 2, paint = rgb("#d8d4c8");
    for (let x = -ringW + 1; x < ringW - 0.8; x += 0.7) {
        solid.add(x, 0.005, ringD, 0.26, 0.008, 0.022, paint);
        solid.add(x, 0.005, -ringD, 0.26, 0.008, 0.022, paint);
    }
    for (let z = -ringD + 1; z < ringD - 0.8; z += 0.7) {
        solid.add(ringW, 0.005, z, 0.022, 0.008, 0.26, paint);
        solid.add(-ringW, 0.005, z, 0.022, 0.008, 0.26, paint);
    }
    const greens = ["#4f6134", "#5b6b38", "#475a33", "#66713f"].map(rgb);
    const tree = (x, z, size) => {
        const green = greens[Math.floor(next() * 4)], high = (0.24 + next() * 0.14) * size;
        solid.add(x, 0.05, z, 0.035 * size, high + 0.12 * size, 0.035 * size, trunk);
        for (const [dx, dy, dz, r] of [[0, 0, 0, 0.44], [0.13, 0.09, 0.06, 0.3], [-0.11, 0.05, -0.1, 0.31]]) {
            crowns.add(x + dx * size, high + dy * size, z + dz * size, r * size, r * 0.92 * size, r * size, green, { kind: 3, seed: next() });
        }
    };
    const palm = (x, z, size) => {
        const high = size * (0.8 + next() * 0.4);
        solid.add(x, 0.04, z, 0.055, high, 0.055, rgb("#7d664c"));
        palms.add(x, high, z, size, size, size, greens[Math.floor(next() * 4)].map((v) => v * 1.15), { kind: 13, seed: next(), dim: next() * 6 });
    };
    const post = (x, z, dx, dz) => {
        solid.add(x, 0, z, 0.022, 0.85, 0.022, metal);
        solid.add(x + dx * 0.11, 0.84, z + dz * 0.11, 0.03 + Math.abs(dx) * 0.22, 0.018, 0.03 + Math.abs(dz) * 0.22, metal);
        solid.add(x + dx * 0.17, 0.83, z + dz * 0.17, 0.03 + Math.abs(dx) * 0.08, 0.012, 0.03 + Math.abs(dz) * 0.08, lamp, { kind: 2, glow: 1.2 });
        light.add(x + dx * 0.35, 0.022, z + dz * 0.35, 2.3, 0.001, 2.3, [1, 0.6, 0.27], { kind: 8, glow: 0.24 });
    };
    for (const zone of city.zones) {
        solid.add(zone.x, 0, zone.z, zone.w, 0.05, zone.d, kerb);
        solid.add(zone.x, 0.04, zone.z, zone.w - 0.12, 0.025, zone.d - 0.12, paving, { lit: 1 });
        const w = zone.w / 2 - 0.3, d = zone.d / 2 - 0.3;
        for (const side of [-1, 1]) {
            // beds of plants along the pavement
            solid.add(zone.x, 0.06, zone.z + side * d, 2 * w + 0.3, 0.025, 0.36, grass);
            solid.add(zone.x + side * w, 0.06, zone.z, 0.36, 0.025, 2 * d - 0.36, grass);
        }
        const plant = (x, z, i) => (i % 3 === 1 ? palm(x, z, 0.8 + next() * 0.3) : tree(x, z, 0.72 + next() * 0.4));
        let i = 0;
        for (let x = -w; x <= w + 0.01; x += (2 * w) / Math.max(1, Math.round(w * 1.5))) {
            for (const side of [-d, d]) {
                plant(zone.x + x, zone.z + side, i++);
            }
        }
        for (let z = -d + 1; z <= d - 0.9; z += 1.1) {
            for (const side of [-w, w]) {
                plant(zone.x + side, zone.z + z, i++);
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
            solid.add(x, 0, z, w, 0.05, d, path ? paving : grass, { lit: path ? 1 : 0 });
            if (path) {
                if ((i + j) % 2) {
                    palm(x, z, 0.85 + next() * 0.3);
                }
            } else if (next() < 0.62) {
                tree(x + next() * 0.5 - 0.25, z + next() * 0.5 - 0.25, 0.8 + next() * 0.6);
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
            // a garden with its pool for each house, and the room at the head of its stairs
            for (const unit of b.units) {
                solid.add(unit.x, 0.075, unit.z, 1.5, 0.02, 1.5, grass);
                solid.add(unit.x + 0.02, 0.085, unit.z + 0.62, 0.66, 0.025, 0.26, paving, { lit: 1 });
                solid.add(unit.x + 0.02, 0.1, unit.z + 0.62, 0.54, 0.014, 0.17, rgb("#3f9fae"), { kind: 6 });
                solid.add(unit.x - 0.24, unit.y + WALL + 0.09, unit.z - 0.2, 0.36, 0.3, 0.42, plaster);
                solid.add(unit.x - 0.24, unit.y + WALL + 0.39, unit.z - 0.2, 0.42, 0.03, 0.48, plaster);
                // a pergola of wood on the terrace
                for (let k = 0; k < 6; k++) {
                    solid.add(unit.x + 0.24, unit.y + WALL + 0.3, unit.z - 0.32 + k * 0.085, 0.36, 0.018, 0.022, rgb("#8a6038"));
                }
                for (const [dx, dz] of [[0.08, -0.32], [0.4, -0.32], [0.08, 0.105], [0.4, 0.105]]) {
                    solid.add(unit.x + dx, unit.y + WALL + 0.07, unit.z + dz, 0.02, 0.24, 0.02, rgb("#8a6038"));
                }
                crowns.add(unit.x + 0.58, 0.07, unit.z + 0.3, 0.26, 0.24, 0.26, greens[0], { kind: 3, seed: next() });
                crowns.add(unit.x - 0.58, 0.07, unit.z + 0.52, 0.24, 0.2, 0.24, greens[1], { kind: 3, seed: next() });
            }
            continue;
        }
        solid.add(b.x, 0.06, b.z, b.w + 0.34, 0.06, b.d + 0.34, paving, { lit: 1 });
        for (let level = 1; level <= b.levels; level++) {
            // the slab above each storey sticks out as a balcony, with its railing
            const up = { level: level - 1 }, out = level === b.levels ? 0.1 : 0.2, y = 0.12 + level * STOREY;
            solid.add(b.x, y - (STOREY - WALL), b.z, b.w + out, STOREY - WALL, b.d + out, plaster, up);
            if (level < b.levels) {
                for (const side of [-1, 1]) {
                    solid.add(b.x, y, b.z + side * (b.d + out - 0.02) / 2, b.w + out, 0.17, 0.012, metal, { ...up, level, kind: 19 });
                    solid.add(b.x + side * (b.w + out - 0.02) / 2, y, b.z, 0.012, 0.17, b.d + out, metal, { ...up, level, kind: 19 });
                }
            }
        }
        const top = 0.12 + b.levels * STOREY, up = { level: b.levels - 1 };
        for (const [x, z, w, d] of [[0, 1, 1, 0], [0, -1, 1, 0], [1, 0, 0, 1], [-1, 0, 0, 1]]) {
            solid.add(b.x + x * (b.w / 2), top, b.z + z * (b.d / 2), w * b.w + 0.07, 0.13, d * b.d + 0.07, plaster, up);
        }
        solid.add(b.x - b.w * 0.18, top, b.z - b.d * 0.1, 0.5, 0.34, 0.42, plaster, up);
        solid.add(b.x - b.w * 0.18, top + 0.34, b.z - b.d * 0.1, 0.56, 0.03, 0.48, kerb, up);
        // water tanks, air conditioning and a dish, as on every roof
        for (const dz of [0.02, 0.2]) {
            solid.add(b.x + b.w * 0.24, top + 0.05, b.z + b.d * dz, 0.17, 0.2, 0.17, rgb("#d5d8d8"), up);
        }
        for (let k = 0; k < Math.min(b.units.length / b.levels, 4); k++) {
            solid.add(b.x - b.w * 0.32 + k * 0.2, top, b.z + b.d * 0.34, 0.13, 0.11, 0.09, rgb("#bfc1c0"), up);
        }
        solid.add(b.x - b.w * 0.18, top + 0.37, b.z - b.d * 0.1, 0.012, 0.4, 0.012, metal, up);
    }
    const around = buildSite(site, Blocks, rgb, next);
    return {
        site, onRoad: around.onRoad, land: around.shape, ring: { w: ringW, d: ringD },
        batches: [["solid", "box", "solid", solid], ["crowns", "bush", "solid", crowns], ["palms", "palm", "solid", palms], ["pools", "box", "light", light],
                  ...around.batches].map(([name, shape, pass, blocks]) => [name, shape, pass, blocks.array]),
    };
}

const PAINTS = ["#d9dadb", "#b9bcbf", "#26282b", "#7d1d1a", "#22375a", "#e4e0d6", "#5b5f63"].map(rgb);

function car(blocks, x, y, z, hx, hz, paint, size) {
    const yaw = Math.atan2(hx, hz), put = (ahead, side, up, w, h, d, color, kind, glow = 0) =>
        blocks.add(x + (hx * ahead + hz * side) * size, y + up * size, z + (hz * ahead - hx * side) * size, w * size, h * size, d * size, color, { kind, glow, dim: yaw });
    put(0, 0, 0.03, 0.19, 0.075, 0.45, paint, 12);
    put(-0.03, 0, 0.1, 0.165, 0.065, 0.24, [0.012, 0.014, 0.017], 12);
    put(-0.03, 0, 0.16, 0.15, 0.012, 0.19, paint, 12);
    for (const side of [-1, 1]) {
        put(0.226, side * 0.065, 0.06, 0.04, 0.024, 0.01, [1.6, 1.45, 1.15], 14);
        put(-0.226, side * 0.065, 0.065, 0.04, 0.02, 0.01, [1.1, 0.03, 0.02], 14);
        put(0.14, side * 0.09, 0, 0.03, 0.07, 0.07, [0.01, 0.01, 0.01], 16);
        put(-0.14, side * 0.09, 0, 0.03, 0.07, 0.07, [0.01, 0.01, 0.01], 16);
    }
}

/** Cars inside the project and on the desert road, at one moment. */
export function driveCars({ ring, onRoad, site }, time) {
    const blocks = new Blocks(), bend = 0.95;
    // one turn of the ring road, its corners rounded; ``s`` metres after the start
    const drive = (s, w, d) => {
        const sides = [2 * (w - bend), 2 * (d - bend), 2 * (w - bend), 2 * (d - bend)], arc = (Math.PI / 2) * bend;
        const around = sides[0] * 2 + sides[1] * 2 + arc * 4;
        s = ((s % around) + around) % around;
        const from = [[-w + bend, -d], [w, -d + bend], [w - bend, d], [-w, d - bend]], heads = [[1, 0], [0, 1], [-1, 0], [0, -1]];
        for (let i = 0; i < 4; i++) {
            const [hx, hz] = heads[i], [x, z] = from[i];
            if (s < sides[i]) {
                return [x + hx * s, z + hz * s, hx, hz];
            }
            s -= sides[i];
            if (s < arc) {
                const f = s / bend, [nx, nz] = heads[(i + 1) % 4], ex = x + hx * sides[i], ez = z + hz * sides[i];
                return [ex + (hx * Math.sin(f) + nx * (1 - Math.cos(f))) * bend, ez + (hz * Math.sin(f) + nz * (1 - Math.cos(f))) * bend,
                        hx * Math.cos(f) + nx * Math.sin(f), hz * Math.cos(f) + nz * Math.sin(f)];
            }
            s -= arc;
        }
        return [from[0][0], from[0][1], 1, 0];
    };
    const length = 4 * (ring.w + ring.d), count = Math.min(9, Math.max(4, Math.round(length / 11)));
    for (let i = 0; i < count; i++) {
        const way = i % 2 ? 1 : -1, lane = way * 0.42, [x, z, hx, hz] = drive(((i * 1.37) % count) / count * length + way * time * (0.62 + (i % 4) * 0.05), ring.w - lane, ring.d - lane);
        car(blocks, x, 0.012, z, hx * way, hz * way, PAINTS[i % PAINTS.length], 0.95);
    }
    const half = site.reach * 7, side = [VIEW[1], -VIEW[0]];
    for (let i = 0; i < 26; i++) {
        const way = i % 2 ? 1 : -1, speed = 2.3 + ((i * 7) % 5) * 0.22, s = ((((i * 0.381) % 1) * 2 * half + time * speed) % (2 * half)) - half;
        const [x, z] = onRoad(way * s, way * (0.5 + (i % 4 > 1 ? 0.45 : 0)));
        car(blocks, x, -0.075, z, side[0] * way, side[1] * way, PAINTS[(i * 3) % PAINTS.length], i % 9 === 4 ? 1.7 : 1);
    }
    return blocks.array;
}

/** A flock of pigeons that turns above the project, as they do over the roofs of Giza. */
export function flyBirds(city, time) {
    const birds = new Blocks(), t = time * 0.21;
    for (let i = 0; i < 20; i++) {
        const lag = i * 0.024 + (i % 3) * 0.03, f = t - lag, r = city.reach * (0.55 + 0.16 * Math.sin(f * 0.7) + (i % 5) * 0.022);
        const x = Math.cos(f) * r, z = Math.sin(f * 1.02) * r, y = city.high + 2.6 + Math.sin(f * 1.7) * 0.9 + (i % 4) * 0.16;
        birds.add(x, y, z, 0.2, 0.2, 0.2, [0, 0, 0], { kind: 18, seed: i * 0.137, dim: Math.atan2(-Math.sin(f), Math.cos(f)) });
    }
    return birds.array;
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
                      unit.level, 0, look[at + 4], look[at + 5]], offset);
        };
        put(walls, w, unit.y, 0.94, WALL, 1);
        w += STRIDE;
        if (unit.roof) {
            put(roofs, r, unit.y + WALL, 1.02, 0.09, 20);
            r += STRIDE;
        }
    });
}
