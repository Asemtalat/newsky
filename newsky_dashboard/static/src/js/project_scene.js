/** @odoo-module **/
import { Component, onMounted, onWillUnmount, useEffect, useRef, useState } from "@odoo/owl";

// Available, reserved, sold, blocked: checked for colour blindness and contrast on the dark ground of the model
export const STATE_COLORS = ["#00a888", "#e76624", "#338ced", "#7c89ad"];
const FLOOR = 0.62; // height of a storey
const GAP = 0.05; // slab between two storeys
const TILT = 0.52; // how much the ground is seen from above
const RISE = 0.86;

function shade(hex, factor) {
    const n = parseInt(hex.slice(1), 16);
    const mix = (c) => Math.max(0, Math.min(255, Math.round(factor <= 1 ? c * factor : c + (255 - c) * (factor - 1))));
    return `rgb(${mix(n >> 16)},${mix((n >> 8) & 255)},${mix(n & 255)})`;
}

/** Rows and columns of ``count`` units, as square as possible. */
function gridOf(count) {
    const rows = Math.max(1, Math.floor(Math.sqrt(count)));
    return { rows, cols: Math.ceil(count / rows) };
}

/** Places rectangles in rows, about as wide as deep. Gives each one x and y, returns the size used. */
function pack(items, gap) {
    const area = items.reduce((sum, i) => sum + (i.w + gap) * (i.d + gap), 0);
    const limit = Math.max(Math.sqrt(area) * 1.25, ...items.map((i) => i.w));
    let x = 0, y = 0, depth = 0, width = 0;
    for (const item of items) {
        if (x && x + item.w > limit + 0.01) {
            x = 0;
            y += depth + gap;
            depth = 0;
        }
        item.x = x;
        item.y = y;
        x += item.w + gap;
        depth = Math.max(depth, item.d);
        width = Math.max(width, x - gap);
    }
    return { w: width, d: y + depth };
}

/** The project as blocks on plates: one plate for each zone, one stack of storeys for each building. */
export function layoutProject(scene) {
    const zones = scene.zones.map((zone) => {
        const buildings = zone.buildings.map((building) => {
            const detached = building.floors.length === 1;
            const most = Math.max(...building.floors.map((f) => f.units.length));
            const grid = gridOf(most);
            const step = detached ? 1.7 : 1;
            const boxes = [];
            building.floors.forEach((floor, level) => {
                floor.units.forEach((unit, i) => {
                    boxes.push({
                        unit, level, floor: floor.name, building: building.name, zone: zone.name, roof: detached,
                        dx: (i % grid.cols) * step, dy: Math.floor(i / grid.cols) * step,
                    });
                });
            });
            const pad = step - 1;
            return { boxes, name: building.name, levels: building.floors.length, detached,
                     w: grid.cols * step - pad, d: grid.rows * step - pad };
        });
        const size = pack(buildings, 1.1);
        return { name: zone.name, buildings, w: size.w + 1.6, d: size.d + 1.6 };
    });
    const size = pack(zones, 0.9);
    // the room needed to turn all the way round without leaving the canvas
    const points = zones.flatMap((z) => [
        [z.x, z.y, z.w, z.d, 0],
        ...z.buildings.map((b) => [z.x + 0.8 + b.x, z.y + 0.8 + b.y, b.w, b.d, b.levels * FLOOR + 0.9]),
    ]).flatMap(([x, y, w, d, high]) => [[x, y, high], [x + w, y, high], [x, y + d, high], [x + w, y + d, high]]);
    let top = 0, bottom = 0, reach = 1;
    for (const [x, y, high] of points) {
        const radius = Math.hypot(x - size.w / 2, y - size.d / 2);
        reach = Math.max(reach, radius);
        top = Math.min(top, -radius * TILT - high * RISE);
        bottom = Math.max(bottom, radius * TILT + 0.3);
    }
    return { zones, reach, top, bottom, w: size.w, d: size.d, count: zones.reduce((s, z) => s + z.buildings.reduce((t, b) => t + b.boxes.length, 0), 0) };
}

/** 3D model of the project drawn on a canvas: drag to turn it, hover a unit to read it, click to open it. */
export class ProjectScene extends Component {
    static template = "newsky_dashboard.ProjectScene";
    static props = {
        scene: Object,
        highlight: { type: Number },
        labels: Array,
        formatMoney: Function,
        onOpen: Function,
    };

    setup() {
        this.canvas = useRef("canvas");
        this.reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        this.state = useState({ tip: null, turning: !this.reduced });
        this.angle = 0.7;
        this.polygons = [];
        this.hover = null;
        this.drag = null;
        this.visible = true;
        this.lastTime = 0;
        this.wake = () => {
            if (!this.frame && !this.gone && this.visible && !document.hidden) {
                this.lastTime = 0;
                this.frame = requestAnimationFrame((t) => this.tick(t));
            }
        };
        useEffect(
            () => {
                this.model = layoutProject(this.props.scene);
                this.start = this.reduced ? -1e6 : performance.now();
                this.hover = null;
                this.state.tip = null;
                this.wake();
            },
            () => [this.props.scene]
        );
        useEffect(() => this.wake(), () => [this.props.highlight, this.state.turning]);
        onMounted(() => {
            this.resizeObserver = new ResizeObserver(() => this.wake());
            this.resizeObserver.observe(this.canvas.el);
            this.viewObserver = new IntersectionObserver(([entry]) => {
                this.visible = entry.isIntersecting;
                this.wake();
            });
            this.viewObserver.observe(this.canvas.el);
            document.addEventListener("visibilitychange", this.wake);
        });
        onWillUnmount(() => {
            this.gone = true;
            cancelAnimationFrame(this.frame);
            this.resizeObserver.disconnect();
            this.viewObserver.disconnect();
            document.removeEventListener("visibilitychange", this.wake);
        });
    }

    tick(now) {
        this.frame = null;
        const elapsed = this.lastTime ? Math.min(now - this.lastTime, 60) : 0;
        this.lastTime = now;
        const turning = this.state.turning && !this.drag && !this.hover;
        if (turning) {
            this.angle += elapsed * 0.00012;
        }
        this.draw(now);
        const building = now - this.start < 3200;
        if ((turning || building) && this.visible && !document.hidden && !this.gone) {
            this.frame = requestAnimationFrame((t) => this.tick(t));
        }
    }

    draw(now) {
        const canvas = this.canvas.el;
        const width = canvas.clientWidth, height = canvas.clientHeight;
        if (!width || !height) {
            return;
        }
        const ratio = Math.min(window.devicePixelRatio || 1, 2);
        if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
            canvas.width = Math.round(width * ratio);
            canvas.height = Math.round(height * ratio);
        }
        const ctx = canvas.getContext("2d");
        ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
        ctx.clearRect(0, 0, width, height);
        const model = this.model;
        const cos = Math.cos(this.angle), sin = Math.sin(this.angle);
        const scale = Math.min((width - 24) / (2 * model.reach), (height - 96) / (model.bottom - model.top));
        const cx = width / 2, cy = 40 - model.top * scale;
        const depthOf = (x, y) => (x - model.w / 2) * sin + (y - model.d / 2) * cos;
        const at = (x, y, z) => [
            cx + ((x - model.w / 2) * cos - (y - model.d / 2) * sin) * scale,
            cy + depthOf(x, y) * TILT * scale - z * RISE * scale,
        ];
        const fill = (points, color, line) => {
            ctx.beginPath();
            points.forEach(([px, py], i) => (i ? ctx.lineTo(px, py) : ctx.moveTo(px, py)));
            ctx.closePath();
            ctx.fillStyle = color;
            ctx.fill();
            if (line) {
                ctx.strokeStyle = line;
                ctx.lineWidth = 0.7;
                ctx.stroke();
            }
        };
        // the four sides of a block: two corners and the direction they face
        const sides = [[0, 0, 1, 0, 0, -1], [1, 0, 1, 1, 1, 0], [1, 1, 0, 1, 0, 1], [0, 1, 0, 0, -1, 0]];
        const facing = sides.filter(([, , , , nx, ny]) => nx * sin + ny * cos > 0.02);
        const light = ([, , , , nx, ny]) => 0.72 + 0.24 * (nx * cos - ny * sin);
        const slab = (x, y, w, d, low, high, color) => {
            for (const side of facing) {
                const [ax, ay, bx, by] = side;
                fill([at(x + ax * w, y + ay * d, low), at(x + bx * w, y + by * d, low),
                      at(x + bx * w, y + by * d, high), at(x + ax * w, y + ay * d, high)], shade(color, light(side) * 0.8));
            }
            fill([at(x, y, high), at(x + w, y, high), at(x + w, y + d, high), at(x, y + d, high)], color);
        };
        const polygons = [];
        const detailed = model.count <= 700;
        const block = (x, y, z, box) => {
            const { unit } = box;
            const dimmed = this.props.highlight >= 0 && this.props.highlight !== unit.state;
            const hovered = this.hover === unit;
            const base = STATE_COLORS[unit.state];
            const lift = hovered ? 1.35 : 1;
            const size = 0.94, high = z + FLOOR - GAP;
            const px = x + 0.03, py = y + 0.03;
            ctx.globalAlpha *= dimmed ? 0.16 : 1;
            for (const side of facing) {
                const [ax, ay, bx, by] = side;
                const p = (t, h) => at(px + (ax + (bx - ax) * t) * size, py + (ay + (by - ay) * t) * size, h);
                const face = [p(0, z), p(1, z), p(1, high), p(0, high)];
                fill(face, shade(base, light(side) * lift));
                polygons.push([face, box]);
                if (detailed) {
                    const glass = unit.state === 2 ? "rgba(255,226,150,.92)" : "rgba(226,240,255,.5)";
                    for (const t of [0.16, 0.58]) {
                        fill([p(t, z + 0.15), p(t + 0.26, z + 0.15), p(t + 0.26, high - 0.13), p(t, high - 0.13)], glass);
                    }
                }
            }
            const roof = [at(px, py, high), at(px + size, py, high), at(px + size, py + size, high), at(px, py + size, high)];
            if (box.roof) {
                const top = at(px + size / 2, py + size / 2, high + 0.5);
                for (const side of facing) {
                    const [ax, ay, bx, by] = side;
                    const face = [at(px + ax * size, py + ay * size, high), at(px + bx * size, py + by * size, high), top];
                    fill(face, shade(base, (light(side) + 0.35) * lift));
                    polygons.push([face, box]);
                }
            } else {
                fill(roof, shade(base, 1.22 * lift), "rgba(10,16,40,.35)");
                polygons.push([roof, box]);
            }
        };
        const byDepth = (list, key) => [...list].sort((a, b) => key(a) - key(b));
        let order = 0;
        const zones = byDepth(model.zones, (z) => depthOf(z.x + z.w / 2, z.y + z.d / 2));
        for (const zone of zones) {
            slab(zone.x, zone.y, zone.w, zone.d, -0.28, 0, "#24407f");
            slab(zone.x + 0.25, zone.y + 0.25, zone.w - 0.5, zone.d - 0.5, 0, 0.05, "#2f6f5e");
        }
        const tree = (x, y) => {
            const [sx, sy] = at(x, y, 0.05);
            const r = 0.2 * scale;
            ctx.fillStyle = "#6b4a2f";
            ctx.fillRect(sx - r * 0.12, sy - r * 1.1, r * 0.24, r * 1.1);
            const leaf = ctx.createRadialGradient(sx - r * 0.3, sy - r * 1.9, r * 0.1, sx, sy - r * 1.6, r);
            leaf.addColorStop(0, "#9be27f");
            leaf.addColorStop(1, "#2f8f4f");
            ctx.fillStyle = leaf;
            ctx.beginPath();
            ctx.arc(sx, sy - r * 1.6, r, 0, Math.PI * 2);
            ctx.fill();
        };
        const tags = [];
        for (const zone of zones) {
            const corners = [[0.5, 0.5], [zone.w - 0.5, 0.5], [0.5, zone.d - 0.5], [zone.w - 0.5, zone.d - 0.5]];
            const items = zone.buildings.map((b) => ({ building: b, depth: depthOf(zone.x + 0.8 + b.x + b.w / 2, zone.y + 0.8 + b.y + b.d / 2) }));
            items.push(...corners.map(([tx, ty]) => ({ tree: [zone.x + tx, zone.y + ty], depth: depthOf(zone.x + tx, zone.y + ty) })));
            for (const item of byDepth(items, (i) => i.depth)) {
                if (item.tree) {
                    tree(...item.tree);
                    continue;
                }
                const building = item.building;
                const bx = zone.x + 0.8 + building.x, by = zone.y + 0.8 + building.y;
                const delay = order++ * 110;
                const boxes = [...building.boxes].sort(
                    (a, b) => a.level - b.level || depthOf(a.dx, a.dy) - depthOf(b.dx, b.dy));
                for (const box of boxes) {
                    // every storey lands on the one below it
                    const t = Math.min(1, Math.max(0, (now - this.start - delay - box.level * 150) / 620));
                    if (!t) {
                        continue;
                    }
                    const drop = Math.pow(1 - t, 3) * 5;
                    ctx.globalAlpha = Math.min(1, t * 1.6);
                    block(bx + box.dx, by + box.dy, 0.05 + box.level * FLOOR + drop, box);
                    ctx.globalAlpha = 1;
                }
                if (building.name) {
                    tags.push([at(bx + building.w / 2, by + building.d / 2, building.levels * FLOOR + (building.detached ? 0.9 : 0.45)), building.name]);
                }
            }
        }
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.font = "700 12px system-ui, sans-serif";
        for (const [[tx, ty], text] of tags) {
            const w = ctx.measureText(text).width + 16;
            ctx.fillStyle = "rgba(255,255,255,.94)";
            ctx.beginPath();
            ctx.roundRect(tx - w / 2, ty - 10, w, 20, 10);
            ctx.fill();
            ctx.fillStyle = "#14213d";
            ctx.fillText(text, tx, ty + 1);
        }
        this.polygons = polygons;
    }

    pick(ev) {
        const rect = this.canvas.el.getBoundingClientRect();
        const x = ev.clientX - rect.left, y = ev.clientY - rect.top;
        for (let i = this.polygons.length - 1; i >= 0; i--) {
            const [points, box] = this.polygons[i];
            let inside = false;
            for (let a = 0, b = points.length - 1; a < points.length; b = a++) {
                const [ax, ay] = points[a], [bx, by] = points[b];
                if (ay > y !== by > y && x < ((bx - ax) * (y - ay)) / (by - ay) + ax) {
                    inside = !inside;
                }
            }
            if (inside) {
                return { box, x, y, width: rect.width };
            }
        }
        return null;
    }

    onPointerDown(ev) {
        this.drag = { x: ev.clientX, angle: this.angle, moved: false };
        this.canvas.el.setPointerCapture(ev.pointerId);
    }

    onPointerMove(ev) {
        if (this.drag) {
            const move = ev.clientX - this.drag.x;
            if (Math.abs(move) > 4) {
                this.drag.moved = true;
            }
            this.angle = this.drag.angle - move * 0.008;
            this.state.tip = null;
            this.wake();
            return;
        }
        const hit = this.pick(ev);
        const unit = hit ? hit.box.unit : null;
        if (unit !== this.hover) {
            this.hover = unit;
            this.wake();
        }
        this.state.tip = hit && {
            left: Math.min(Math.max(hit.x, 110), hit.width - 110), top: hit.y, below: hit.y < 165,
            unit, place: [hit.box.zone, hit.box.building, hit.box.floor].filter(Boolean).join(" · "),
            label: this.props.labels[unit.state], color: STATE_COLORS[unit.state],
        };
    }

    onPointerUp(ev) {
        const moved = this.drag && this.drag.moved;
        this.drag = null;
        if (!moved) {
            const hit = this.pick(ev);
            if (hit) {
                this.props.onOpen(hit.box.unit.id);
            }
        }
        this.wake();
    }

    onPointerLeave() {
        this.hover = null;
        this.state.tip = null;
        this.wake();
    }

    onPointerCancel() {
        this.drag = null;
        this.onPointerLeave();
    }

    turn(step) {
        this.angle += step;
        this.wake();
    }

    toggleTurning() {
        this.state.turning = !this.state.turning;
    }
}
