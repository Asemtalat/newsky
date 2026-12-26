/** @odoo-module **/
// The land around the project: the Giza plateau with its pyramids, the Sphinx, the Grand Egyptian Museum and the desert.
// Sizes, distances between the monuments and the directions they face are the surveyed ones. The project looks at them from
// the north-west; only the distance from the project is shortened, so that they can be seen as through a long lens.

// one metre is ``reach / 150``. On the ground x and z; the camera of the first picture looks along VIEW.
const NORTH = [-0.282, 0.959], EAST = [-0.959, -0.282];
export const VIEW = [-0.479, -0.878];
const DISTANCE = 1560; // metres from the project to the pyramid of Khafre, on the picture
const RAD = Math.PI / 180;

// metres to the north and to the east of the pyramid of Khafre
const PYRAMIDS = [
    { north: 339, east: 322, base: 230.3, height: 138.5, look: 0 }, // Khufu, without the stones lost at its top
    { north: 0, east: 0, base: 215.3, height: 136.4, look: 1 }, // Khafre, with what is left of its casing
    { north: -400, east: -241, base: 103.4, height: 61, look: 2 }, // Menkaure
    { north: 362, east: 500, base: 49, height: 24, look: 3 },
    { north: 296, east: 500, base: 49, height: 25, look: 3 },
    { north: 232, east: 502, base: 46, height: 28, look: 3 },
    { north: -512, east: -196, base: 44, height: 27, look: 3 },
    { north: -514, east: -248, base: 37, height: 20, look: 3 },
    { north: -516, east: -296, base: 37, height: 20, look: 3 },
];
const SPHINX = { north: -94, east: 651 };

/** A direction given as a bearing (from north, clockwise) and a height above the horizon, in degrees. */
export function heading(bearing, height) {
    const s = Math.sin(bearing * RAD), c = Math.cos(bearing * RAD), flat = Math.cos(height * RAD);
    return [(EAST[0] * s + NORTH[0] * c) * flat, Math.sin(height * RAD), (EAST[1] * s + NORTH[1] * c) * flat];
}

export function smooth(a, b, v) {
    const t = Math.min(Math.max((v - a) / (b - a), 0), 1);
    return t * t * (3 - 2 * t);
}

function noise(x, z) {
    const at = (i, j) => {
        const v = Math.sin(i * 127.1 + j * 311.7) * 43758.5453;
        return v - Math.floor(v);
    };
    const i = Math.floor(x), j = Math.floor(z), u = smooth(0, 1, x - i), v = smooth(0, 1, z - j);
    return (at(i, j) * (1 - u) + at(i + 1, j) * u) * (1 - v) + (at(i, j + 1) * (1 - u) + at(i + 1, j + 1) * u) * v;
}

/** The site for a project of a given size: where things stand and how high the ground is. */
export function planSite(reach) {
    const m = reach / 150;
    const khafre = [VIEW[0] * DISTANCE * m, VIEW[1] * DISTANCE * m];
    const spot = (north, east) => [khafre[0] + (EAST[0] * east + NORTH[0] * north) * m, khafre[1] + (EAST[1] * east + NORTH[1] * north) * m];
    // to the left of the pyramids, as from the north-west
    const turn = 25 * RAD, c = Math.cos(turn), s = Math.sin(turn);
    const toMuseum = [VIEW[0] * c + VIEW[1] * s, -VIEW[0] * s + VIEW[1] * c];
    const museum = [toMuseum[0] * 1010 * m, toMuseum[1] * 1010 * m];
    const road = reach * 2.05; // the desert road passes between the project and the plateau
    const ground = (x, z) => {
        const away = Math.hypot(x, z), along = x * VIEW[0] + z * VIEW[1], beside = x * VIEW[1] - z * VIEW[0];
        const k = 1 / reach;
        const open = smooth(2.2 * reach, 5.5 * reach, away) * smooth(0.25 * reach, 1.1 * reach, Math.abs(along - road));
        const dunes = (noise(x * k * 0.9 + 7, z * k * 0.9) * 0.7 + noise(x * k * 2.3, z * k * 2.3 + 3) * 0.24 + noise(x * k * 6, z * k * 6) * 0.05) * reach * 0.13;
        // the plateau stands some forty metres above the valley
        const px = along - DISTANCE * m, pz = beside, edge = noise(x * k * 1.7, z * k * 1.7) * 0.35 * reach;
        const plateau = 1 - smooth(4.6 * reach, 6.6 * reach, Math.hypot(px * 1.25, pz) + edge);
        const flat = 1 - smooth(1.9 * reach, 3 * reach, Math.hypot(x - museum[0], z - museum[1]));
        const free = dunes * open * (1 - plateau * 0.85) + plateau * 42 * m;
        return free * (1 - flat) + flat * 10 * m * open - 0.13;
    };
    return { m, reach, spot, museum, toMuseum, road, ground };
}

// ── shapes ─────────────────────────────────────────────────────────────
class Mesh {
    constructor() {
        this.data = [];
    }
    /** One triangle, turned so that it faces away from ``inside``. */
    add(a, b, c, inside, normals) {
        const u = b.map((v, i) => v - a[i]), w = c.map((v, i) => v - a[i]);
        let n = [u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]];
        const l = Math.hypot(...n);
        if (!l) {
            return;
        }
        n = n.map((v) => v / l);
        let points = [a, b, c];
        if (inside && n.reduce((sum, v, i) => sum + v * (a[i] - inside[i]), 0) < 0) {
            n = n.map((v) => -v);
            points = [a, c, b];
        }
        for (const p of points) {
            this.data.push(...p, ...(normals ? normals(p) : n));
        }
    }
    quad(a, b, c, d, inside, normals) {
        this.add(a, b, c, inside, normals);
        this.add(a, c, d, inside, normals);
    }
    get array() {
        return new Float32Array(this.data);
    }
}

/** A pyramid one wide and one high whose faces have lost some of their stones. */
function pyramid(cut) {
    const mesh = new Mesh(), rows = 26, columns = 26;
    for (let side = 0; side < 4; side++) {
        const at = (i, j) => {
            const t = (i / rows) * cut, half = 0.5 * (1 - t);
            const rough = i === 0 || (i === rows && cut === 1) ? 0 : noise(i * 1.9 + side * 31, j * 1.7) * 0.011 + (j === 0 || j === columns ? 0.004 : 0);
            const x = ((j / columns) * 2 - 1) * Math.max(half - rough, 0), z = Math.max(half - rough, 0);
            return [[x, t, z], [z, t, -x], [-x, t, -z], [-z, t, x]][side];
        };
        for (let i = 0; i < rows; i++) {
            for (let j = 0; j < columns; j++) {
                mesh.quad(at(i, j), at(i, j + 1), at(i + 1, j + 1), at(i + 1, j), [0, 0, 0]);
            }
        }
    }
    if (cut < 1) {
        const h = 0.5 * (1 - cut) - 0.004;
        mesh.quad([-h, cut, h], [h, cut, h], [h, cut, -h], [-h, cut, -h], [0, 0, 0]);
    }
    return mesh.array;
}

/** The museum: a chamfered triangle in plan, its roof folded in bands that open like a fan towards the pyramids. */
function museum() {
    const mesh = new Mesh(), bands = 7, middle = [0, 0, -0.4];
    for (let i = 0; i < bands; i++) {
        const a = i / bands - 0.5, b = (i + 1) / bands - 0.5, back = 0.42;
        const front = 0.8 + 0.2 * Math.sin((i + 0.5) * 1.35), rear = 0.34 + (i % 2) * 0.12;
        // the front leans and steps back a little from band to band
        const z = -0.05 * (i % 2), za = z - Math.abs(a) * 0.1, zb = z - Math.abs(b) * 0.1;
        const f = [[a, 0, za], [b, 0, zb], [b, front, zb - 0.03], [a, front, za - 0.03]];
        const r = [[a * back, 0, -0.8], [b * back, 0, -0.8], [b * back, rear, -0.8], [a * back, rear, -0.8]];
        mesh.quad(...f, middle);
        mesh.quad(r[1], r[0], r[3], r[2], middle);
        mesh.quad(f[3], f[2], r[2], r[3], [0, -5, 0]);
        mesh.quad(f[1], r[1], r[2], f[2], [a, 0, -0.4]);
        mesh.quad(f[0], r[0], r[3], f[3], [b, 0, -0.4]);
    }
    return mesh.array;
}

/** A crown of palm leaves, seen from both sides. */
function palm() {
    const mesh = new Mesh(), leaves = 13;
    for (let i = 0; i < leaves; i++) {
        const angle = (i / leaves) * Math.PI * 2 + (i % 3) * 0.2, lift = 0.32 + (i % 3) * 0.26, c = Math.cos(angle), s = Math.sin(angle);
        const at = (t, side) => {
            const out = t * 0.5 * (1 - 0.18 * t), up = lift * Math.sin(t * 2.5) * 0.62 - t * t * 0.34, wide = side * 0.055 * Math.sin(Math.min(t * 1.15 + 0.12, 1) * Math.PI);
            return [c * out - s * wide, up - Math.abs(side) * 0.035, s * out + c * wide];
        };
        for (let k = 0; k < 5; k++) {
            const t = k / 5, u = (k + 1) / 5;
            for (const side of [-1, 1]) {
                const q = [at(t, 0), at(t, side), at(u, side), at(u, 0)];
                mesh.quad(...q);
                mesh.quad(q[3], q[2], q[1], q[0]);
            }
        }
    }
    return mesh.array;
}

/** The crown of a tree: a ball with bumps, softly lit. */
function bush() {
    const mesh = new Mesh(), rings = 8, parts = 11;
    const at = (i, j) => {
        const t = (i / rings) * Math.PI, f = ((j % parts) / parts) * Math.PI * 2;
        const r = 0.5 * (i === 0 || i === rings ? 0.9 : 0.8 + 0.34 * noise(i * 1.3 + 3, (j % parts) * 1.7));
        return [Math.sin(t) * Math.cos(f) * r, 0.5 - Math.cos(t) * r, Math.sin(t) * Math.sin(f) * r];
    };
    const round = (p) => {
        const l = Math.hypot(p[0], p[1] - 0.5, p[2]) || 1;
        return [p[0] / l, (p[1] - 0.5) / l, p[2] / l];
    };
    for (let i = 0; i < rings; i++) {
        for (let j = 0; j < parts; j++) {
            mesh.quad(at(i, j), at(i, j + 1), at(i + 1, j + 1), at(i + 1, j), [0, 0.5, 0], round);
        }
    }
    return mesh.array;
}

/** A bird with its wings open. */
function bird() {
    const mesh = new Mesh();
    for (const side of [-1, 1]) {
        const w = [[0, 0, 0.22], [side * 0.5, 0, -0.05], [0, 0, -0.16]];
        mesh.add(...w);
        mesh.add(w[0], w[2], w[1]);
    }
    return mesh.array;
}

/** The ground, finer near the project. */
function terrain(site) {
    const mesh = new Mesh(), rings = 84, parts = 150, { reach, ground } = site, wide = reach * 34, e = reach * 0.05;
    const normal = ([x, , z]) => {
        const nx = ground(x - e, z) - ground(x + e, z), nz = ground(x, z - e) - ground(x, z + e), l = Math.hypot(nx, 2 * e, nz);
        return [nx / l, (2 * e) / l, nz / l];
    };
    const grid = [];
    for (let i = 0; i <= rings; i++) {
        const r = wide * Math.pow(i / rings, 2.4);
        grid.push(Array.from({ length: parts }, (_, j) => {
            const f = (j / parts) * Math.PI * 2, x = Math.cos(f) * r, z = Math.sin(f) * r;
            return [x, ground(x, z), z];
        }));
    }
    const known = new Map(), once = (p) => known.get(p) || (known.set(p, normal(p)), known.get(p));
    for (let i = 0; i < rings; i++) {
        for (let j = 0; j < parts; j++) {
            const k = (j + 1) % parts;
            mesh.quad(grid[i][j], grid[i][k], grid[i + 1][k], grid[i + 1][j], [0, -1e6, 0], once);
        }
    }
    return mesh.array;
}

export const SITE_SHAPES = { pyramid: () => pyramid(1), broken: () => pyramid(0.955), museum, palm, bush, bird };

const yawOf = (x, z) => Math.atan2(x, z);

/** Everything that stands around the project. ``Blocks``: the list of blocks of the engine; ``hex``: a colour of the screen as light. */
export function buildSite(site, Blocks, hex, next) {
    const { m, reach, spot, ground } = site;
    const pointed = new Blocks(), broken = new Blocks(), hall = new Blocks(), stone = new Blocks(), round = new Blocks(), land = new Blocks();
    const road = new Blocks(), palms = new Blocks(), bushes = new Blocks(), light = new Blocks();
    const toNorth = yawOf(-NORTH[0], -NORTH[1]);
    for (const p of PYRAMIDS) {
        const [x, z] = spot(p.north, p.east), shape = p.look === 0 || p.look === 3 ? broken : pointed;
        const high = shape === broken ? p.height / 0.955 : p.height;
        shape.add(x, ground(x, z) - 3 * m, z, p.base * m, (high + 3) * m, p.base * m, hex(["#c9ae85", "#c8ad84", "#bfa078", "#b99b72"][p.look]), { kind: 10, seed: p.look, dim: toNorth });
    }
    // the Sphinx lies towards the east, in the hollow it was cut from
    const [sx, sz] = spot(SPHINX.north, SPHINX.east), foot = ground(sx, sz), toEast = yawOf(...EAST), sand = hex("#c2a273");
    const limb = (list, ahead, side, up, wide, high, long, kind = 16) => {
        const x = sx + (EAST[0] * ahead + NORTH[0] * side) * m, z = sz + (EAST[1] * ahead + NORTH[1] * side) * m;
        list.add(x, foot + up * m, z, wide * m, high * m, long * m, sand, { kind, dim: toEast });
    };
    limb(stone, -8, 0, 0, 17, 8, 46);
    limb(round, -8, 0, 1, 19, 13, 50);
    limb(round, -27, 0, 0, 20, 14, 18);
    limb(stone, 25, 6, 0, 4.5, 4.5, 26);
    limb(stone, 25, -6, 0, 4.5, 4.5, 26);
    limb(stone, 13, 0, 6, 9, 7, 9);
    limb(round, 14, 0, 10, 12, 11, 11);
    limb(round, 16, 0, 10.5, 7, 9, 9);

    const [mx, mz] = site.museum, face = [-site.toMuseum[0], -site.toMuseum[1]], hallYaw = yawOf(...face), mFoot = ground(mx, mz);
    hall.add(mx, mFoot - 0.02, mz, 330 * m, 40 * m, 300 * m, hex("#d8c8ac"), { kind: 11, dim: hallYaw });
    const beside = [face[1], -face[0]];
    const plaza = (out, along) => [mx + (face[0] * out + beside[0] * along) * m, mz + (face[1] * out + beside[1] * along) * m];
    const [qx, qz] = plaza(62, 0);
    road.add(qx, mFoot, qz, 330 * m, 0.03, 110 * m, hex("#cbb999"), { kind: 16, dim: hallYaw });
    const [ox, oz] = plaza(70, 24);
    stone.add(ox, mFoot, oz, 9 * m, 4 * m, 9 * m, hex("#b59c78"), { kind: 16, dim: hallYaw });
    stone.add(ox, mFoot + 4 * m, oz, 3 * m, 17 * m, 3 * m, hex("#a8703f"), { kind: 16, dim: hallYaw });

    const tall = (x, z, size) => {
        const y = ground(x, z), h = size * (0.85 + next() * 0.4);
        stone.add(x, y, z, h * 0.055, h, h * 0.055, hex("#7a6248"), { kind: 16, dim: next() * 6 });
        palms.add(x, y + h * 0.97, z, h * 1.05, h * 1.05, h * 1.05, hex(["#5d7038", "#667a3f", "#566a37"][Math.floor(next() * 3)]), { kind: 13, seed: next(), dim: next() * 6 });
    };
    for (let i = 0; i < 44; i++) {
        tall(...plaza(26 + (i % 4) * 22, -150 + Math.floor(i / 4) * 30 + next() * 5), 13 * m);
    }
    // the desert road, with its lamps, and what grows near it
    const side = [VIEW[1], -VIEW[0]], along = yawOf(...side);
    const onRoad = (s, off) => [VIEW[0] * (site.road + off) + side[0] * s, VIEW[1] * (site.road + off) + side[1] * s];
    const [rx, rz] = onRoad(0, 0), lane = 2.9;
    road.add(rx, -0.12, rz, lane, 0.045, reach * 40, hex("#6d6a65"), { kind: 17, dim: along });
    for (let s = -5 * reach; s <= 5 * reach; s += 5.2) {
        const [x, z] = onRoad(s, 0);
        stone.add(x, -0.1, z, 0.045, 1.35, 0.045, hex("#8b8d8f"), { kind: 16, dim: along });
        stone.add(x, 1.22, z, 0.95, 0.025, 0.05, hex("#8b8d8f"), { kind: 16, dim: along });
        for (const off of [-0.75, 0.75]) {
            const [lx, lz] = onRoad(s, off);
            light.add(lx, -0.06, lz, 3.4, 0.001, 3.4, [1, 0.6, 0.27], { kind: 8, glow: 0.3 });
        }
    }
    for (let i = 0; i < 46; i++) {
        const s = (next() * 2 - 1) * 6 * reach, off = (next() < 0.5 ? -1 : 1) * (2.4 + next() * 1.4);
        tall(...onRoad(s, off), 1.15);
    }
    for (let i = 0; i < 170; i++) {
        const f = next() * Math.PI * 2, r = reach * (1.35 + next() * 4), x = Math.cos(f) * r, z = Math.sin(f) * r;
        if (Math.abs(x * VIEW[0] + z * VIEW[1] - site.road) < 2.3) {
            continue;
        }
        const size = 0.12 + next() * 0.26;
        bushes.add(x, ground(x, z) - size * 0.2, z, size * 1.7, size, size * 1.5, hex(["#7d7a4e", "#8a8053", "#6c7047"][i % 3]), { kind: 3, seed: next() });
    }
    land.add(0, 0, 0, 1, 1, 1, hex("#cdb083"), { kind: 15 });
    return {
        shape: terrain(site), onRoad, lane,
        batches: [["pointed", "pyramid", "far", pointed], ["broken", "broken", "far", broken], ["hall", "museum", "far", hall], ["land", "land", "far", land],
                  ["siteStone", "box", "far", stone], ["siteRound", "ball", "far", round], ["siteRoad", "box", "far", road], ["sitePalms", "palm", "far", palms],
                  ["siteBushes", "bush", "far", bushes], ["siteLight", "box", "light", light]],
    };
}
