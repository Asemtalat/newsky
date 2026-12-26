/** @odoo-module **/
import { Component, onMounted, onWillUnmount, useEffect, useRef, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { sprintf } from "@web/core/utils/strings";
import { ProjectScene } from "./project_scene";
import { Engine, STRIDE, apply } from "./city_engine";
import { VIEW } from "./giza";
import { STOREY, buildSurroundings, dimensions, driveCars, flyBirds, planCity, readDimension, rgb, writeUnits } from "./city_model";

const REST = 60000; // without anybody moving the mouse, in milliseconds
const FACING = Math.atan2(-VIEW[0], -VIEW[1]); // from here the camera sees the pyramids behind the project
const REPLAY = 11; // seconds needed to play all the sales again
const LIGHTS = [
    { key: "night", icon: "fa-moon-o", value: 1 },
    { key: "dusk", icon: "fa-cloud", value: 0.42 },
    { key: "day", icon: "fa-sun-o", value: 0 },
];
const clamp = (v, low, high) => Math.min(Math.max(v, low), high);
const DAY = 86400000;
const dayOf = (iso) => Math.round(Date.parse(`${iso}T00:00:00Z`) / DAY);
const isoOf = (day) => new Date(day * DAY).toISOString().slice(0, 10);

/** The project in its real place, facing the plateau of Giza. Nine dimensions of the data colour it, time can be played again, a tour explains it. */
export class CityView extends Component {
    static template = "newsky_dashboard.CityView";
    static components = { ProjectScene };
    static props = {
        scene: Object,
        highlight: Number,
        labels: Array,
        formatMoney: Function,
        compact: Function,
        formatDate: Function,
        onOpen: Function,
        onOpenOrder: Function,
    };

    setup() {
        this.root = useRef("root");
        this.canvas = useRef("canvas");
        this.tags = useRef("tags");
        this.reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        this.state = useState({
            simple: false, lens: "state", legend: [], group: null, unit: null, tip: null, light: "dusk", open: false, natural: false, turning: !this.reduced,
            playing: false, day: 0, sold: 0, value: 0, step: -1, caption: "", full: false,
        });
        this.camera = { az: FACING, pol: 1.25, dist: 60, x: 0, y: 1, z: 0 };
        this.goal = { ...this.camera };
        this.pointers = new Map();
        this.time = 0;
        this.frames = [];
        this.smooth = this.raised = 0;
        this.visible = true;
        this.wake = () => {
            if (!this.frame && !this.gone && this.engine && this.visible && !document.hidden) {
                this.last = 0;
                this.stirred = performance.now();
                this.frame = requestAnimationFrame((t) => this.tick(t));
            }
        };
        // nobody at the screen: the picture rests, and the computer with it
        this.stir = () => {
            this.stirred = performance.now();
            if (!this.frame && !this.calm) {
                this.wake();
            }
        };
        this.onKey = (ev) => ev.key === "Escape" && this.state.step >= 0 && this.stopTour();
        this.onFull = () => {
            this.state.full = Boolean(document.fullscreenElement);
            this.frameAll();
            this.wake();
        };
        onMounted(() => {
            this.engine = Engine.create(this.canvas.el);
            if (!this.engine) {
                this.state.simple = true;
                return;
            }
            this.lost = (ev) => {
                ev.preventDefault();
                this.engine = null;
                this.state.simple = !this.gone;
            };
            this.canvas.el.addEventListener("webglcontextlost", this.lost);
            this.onWheel = (ev) => this.wheel(ev);
            this.canvas.el.addEventListener("wheel", this.onWheel, { passive: false });
            this.engine.night = 0.42;
            this.calm = this.engine.weak;
            document.addEventListener("pointermove", this.stir, { passive: true });
            this.build();
            this.resizeObserver = new ResizeObserver(() => {
                this.frameAll(true);
                this.wake();
            });
            this.resizeObserver.observe(this.canvas.el);
            this.viewObserver = new IntersectionObserver(([entry]) => {
                this.visible = entry.isIntersecting;
                this.wake();
            });
            this.viewObserver.observe(this.canvas.el);
            document.addEventListener("visibilitychange", this.wake);
            document.addEventListener("fullscreenchange", this.onFull);
            document.addEventListener("keydown", this.onKey);
        });
        useEffect(() => {
            if (this.engine && this.built !== this.props.scene) {
                this.stopTour();
                this.build();
            }
        }, () => [this.props.scene]);
        useEffect(() => {
            this.aim();
            this.wake();
        }, () => [this.props.highlight, this.state.group]);
        onWillUnmount(() => {
            this.gone = true;
            cancelAnimationFrame(this.frame);
            for (const observer of [this.resizeObserver, this.viewObserver]) {
                observer && observer.disconnect();
            }
            document.removeEventListener("visibilitychange", this.wake);
            document.removeEventListener("fullscreenchange", this.onFull);
            document.removeEventListener("keydown", this.onKey);
            document.removeEventListener("pointermove", this.stir);
            this.engine && this.engine.destroy();
        });
    }

    // ── the city ─────────────────────────────────────────────────────
    build() {
        const { scene } = this.props;
        const again = this.keepsPlace && this.built && this.built.project_id === scene.project_id;
        this.built = scene;
        this.city = planCity(scene);
        this.measured = 0;
        const units = this.city.units, engine = this.engine;
        const still = this.still = buildSurroundings(this.city);
        engine.reach = this.city.reach;
        engine.setShape("land", still.land);
        still.land = null;
        for (const batch of still.batches) {
            engine.setBatch(...batch);
        }
        still.batches = null;
        this.walls = new Float32Array(units.length * STRIDE);
        this.roofs = new Float32Array(units.filter((u) => u.roof).length * STRIDE);
        this.look = new Float32Array(units.length * 7);
        this.wish = new Float32Array(units.length * 7);
        this.flash = new Float32Array(units.length);
        this.settled = false;
        this.time = again ? this.time : 100;
        const signed = units.filter((u) => u.signed).map((u) => u.signed).sort();
        const today = dayOf(scene.today);
        this.span = signed.length ? [Math.min(dayOf(signed[0].slice(0, 8) + "01"), today - 30), today] : null;
        const opened = again && this.state.unit && units.find((u) => u.id === this.state.unit.id);
        Object.assign(this.state, { unit: opened || null, tip: null, playing: false, day: this.span ? this.span[1] : 0 });
        if (!again) {
            Object.assign(this.state, { group: null, open: false });
        }
        if (!this.lenses.some((l) => l.key === this.state.lens)) {
            this.state.lens = "state";
        }
        this.tags.el.replaceChildren();
        for (const building of this.city.buildings.filter((b) => b.name).slice(0, 60)) {
            const tag = document.createElement("button");
            tag.type = "button";
            tag.textContent = building.name;
            tag.addEventListener("click", () => this.fly(building.x, building.levels * STOREY * 0.45, building.z, 7.5 + building.levels * 0.9));
            this.tags.el.append(tag);
            building.tag = tag;
        }
        if (!again) {
            this.frameAll();
            Object.assign(this.camera, this.goal);
            if (!this.reduced && !this.calm && !sessionStorage.getItem("newsky_flight")) {
                sessionStorage.setItem("newsky_flight", "1");
                // the first picture is a flight: from the plateau, over the desert road, to the project
                const far = this.city.reach;
                this.flight = { time: 0, from: { az: FACING + 0.55, pol: 1.4, dist: far * 3.4, x: VIEW[0] * far * 7.2, y: far * 0.42, z: VIEW[1] * far * 7.2 } };
                Object.assign(this.camera, this.flight.from);
            }
        }
        this.marks = null;
        this.paint();
        this.wake();
    }

    get lenses() {
        const known = this.props.scene.known || [];
        return this.catalogue().map((d, i) => ({ ...d, number: i + 1 })).filter((d) => (!d.needs || known.includes(d.needs)) && (d.key !== "time" || this.hasTime));
    }

    // what another screen built on the city may change
    catalogue() {
        return dimensions();
    }

    read(key, units, options) {
        return readDimension(key, units, options);
    }

    /** Where the eye is and what it looks at. */
    viewpoint(c) {
        const flat = Math.sin(c.pol) * c.dist;
        const x = c.x + Math.sin(c.az) * flat, z = c.z + Math.cos(c.az) * flat;
        return { eye: [x, Math.max(c.y + Math.cos(c.pol) * c.dist, this.still.site.ground(x, z) + 0.6), z], target: [c.x, c.y, c.z] };
    }

    get hero() {
        return this.root.el.closest(".ns3-hero") || this.root.el;
    }

    get hasTime() {
        return this.props.scene.zones.some((z) => z.buildings.some((b) => b.floors.some((f) => f.units.some((u) => u.signed))));
    }

    get lens() {
        return this.lenses.find((l) => l.key === this.state.lens) || this.lenses[0];
    }

    get playLabel() {
        return _t("Play");
    }

    get pauseLabel() {
        return _t("Pause");
    }

    get lights() {
        const names = { night: _t("Night"), dusk: _t("Sunset"), day: _t("Day") };
        return LIGHTS.map((l) => ({ ...l, label: names[l.key] }));
    }

    /** Reads the current dimension into the colours of the units. */
    paint() {
        const day = this.state.lens === "time" ? isoOf(Math.round(this.state.day)) : null;
        const { marks, legend } = this.read(this.state.lens, this.city.units, {
            labels: this.props.labels, money: this.props.compact, count: (v) => Math.round(v).toLocaleString("en-US"), day });
        if (day && this.marks) {
            marks.forEach((mark, i) => {
                if (mark.group === 2 && this.marks[i].group !== 2 && this.state.playing) {
                    this.flash[i] = 1;
                }
            });
        }
        this.marks = marks;
        this.state.legend = legend;
        if (day) {
            const sold = this.city.units.filter((u, i) => marks[i].group === 2);
            this.state.sold = sold.length;
            this.state.value = sold.reduce((sum, u) => sum + (u.value || u.price || 0), 0);
        }
        const sparks = [];
        const add = (x, y, z, color, high) => sparks.push(x, y, z, Math.random(), ...color, high);
        this.city.units.forEach((unit, i) => {
            for (let n = 0; n < marks[i].spark * 14; n++) {
                add(unit.x + (Math.random() - 0.5) * 0.9, unit.place.levels * STOREY, unit.z + (Math.random() - 0.5) * 0.9, [1.5, 1.05, 0.25], 3.5);
            }
        });
        this.engine.setSparks(new Float32Array(sparks));
        this.aim();
        this.wake();
    }

    /** Where the colours must go: dimmed when something else is pointed at, lit when chosen. */
    aim() {
        if (!this.marks || !this.engine) {
            return;
        }
        const lit = [0.14, 0.4, 0.62, 0.04]; // people live in what is sold
        this.city.units.forEach((unit, i) => {
            const mark = this.marks[i], at = i * 7;
            const away = (this.props.highlight >= 0 && unit.state !== this.props.highlight)
                || (this.state.group !== null && mark.group !== this.state.group);
            const chosen = this.state.unit === unit || this.hover === unit;
            this.wish.set(rgb(mark.color), at);
            this.wish[at + 3] = chosen ? 0.95 : away ? 0 : mark.glow;
            this.wish[at + 4] = away && !chosen ? 0.85 : 0;
            this.wish[at + 5] = away ? 0 : lit[mark.group >= 0 && ["state", "time"].includes(this.state.lens) ? mark.group : unit.state];
            this.wish[at + 6] = away ? 0 : chosen && this.state.unit === unit ? 1 : mark.beam;
        });
        this.settled = false;
    }

    setLens(key) {
        this.stopTour();
        this.chooseLens(key);
    }

    chooseLens(key) {
        this.state.lens = key;
        this.state.group = null;
        this.state.playing = false;
        if (key === "time") {
            this.replay();
        }
        this.paint();
    }

    replay() {
        if (this.reduced) {
            return;
        }
        this.state.day = this.span[0];
        this.state.playing = true;
        this.wake();
    }

    togglePlay() {
        if (!this.state.playing && this.state.day >= this.span[1]) {
            this.replay();
        } else {
            this.state.playing = !this.state.playing;
        }
        this.wake();
    }

    onDay(ev) {
        this.state.playing = false;
        this.state.day = Number(ev.target.value);
        this.paint();
    }

    get dayLabel() {
        return this.props.formatDate(isoOf(Math.round(this.state.day)));
    }

    setLight(key) {
        this.state.light = key;
        this.wake();
    }

    toggleOpen() {
        this.state.open = !this.state.open;
        this.frameAll();
        this.wake();
    }

    /** The buildings as they will be, or painted with the data. */
    toggleNatural() {
        this.state.natural = !this.state.natural;
        this.wake();
    }

    get natural() {
        return this.state.natural;
    }

    toggleTurning() {
        this.state.turning = !this.state.turning;
        this.wake();
    }

    toggleFull() {
        const hero = this.hero;
        if (document.fullscreenElement) {
            document.exitFullscreen();
        } else if (hero.requestFullscreen) {
            hero.requestFullscreen().catch(() => {});
        }
    }

    // ── camera ───────────────────────────────────────────────────────
    /** The part of the picture that no panel covers. */
    free() {
        const box = this.canvas.el.getBoundingClientRect();
        const side = this.root.el.closest(".ns3-hero")?.querySelector(".ns3-hero-side")?.getBoundingClientRect();
        const covered = side && side.top < box.bottom - 40 && side.width < box.width * 0.6 ? side.width + 16 : 0;
        const left = covered && side.left < box.left + box.width / 2;
        const card = covered && this.state.unit ? 310 : 0;
        return { width: box.width - covered, height: box.height, shift: [((covered + card) / box.width) * (left ? 1 : -1), 0.07] };
    }

    frameAll(keep) {
        if (!this.city) {
            return;
        }
        const { width, height } = this.free();
        const wide = Math.min(1, (width / Math.max(height, 1)) * 0.82);
        const high = this.city.high * (this.state.open ? 2.1 : 1);
        const dist = ((this.city.reach + high * 0.3) * 2.3) / Math.max(wide, 0.35);
        if (keep && this.near) {
            return;
        }
        this.near = false;
        Object.assign(this.goal, { dist, x: 0, y: high * 0.45, z: 0, pol: 1.385 });
    }

    fly(x, y, z, dist, pol = 1.27) {
        this.near = true;
        this.flight = null;
        Object.assign(this.goal, { x, y, z, dist: Math.min(dist, this.city.reach * 3), pol });
        this.wake();
    }

    /** Turns to the side of the building the unit looks at, the short way round. */
    face(unit) {
        const x = unit.x - unit.place.x, z = unit.z - unit.place.z;
        const wanted = unit.roof || Math.hypot(x, z) < 0.1 ? this.goal.az : Math.atan2(x, z);
        const turn = Math.PI * 2;
        this.goal.az += ((((wanted - this.goal.az) % turn) + turn * 1.5) % turn) - Math.PI;
    }

    zoom(factor) {
        this.near = true;
        this.flight = null;
        this.goal.dist = clamp(this.goal.dist * factor, 3.5, this.city.reach * 5.5);
        this.wake();
    }

    reset() {
        this.stopTour();
        this.closeUnit();
        this.near = false;
        this.frameAll();
        this.home();
        this.wake();
    }

    /** Turns until the pyramids stand behind the project, the short way round. */
    home() {
        const turn = Math.PI * 2;
        this.goal.az += ((((FACING - this.goal.az) % turn) + turn * 1.5) % turn) - Math.PI;
    }

    /** The place of the project, which is worth more than any number. */
    get opening() {
        return { time: 6.5, lens: "state", light: "day", text: _t("In Giza, facing the pyramids and the Grand Egyptian Museum."), go: () => {
            this.near = false;
            this.frameAll();
            this.home();
            Object.assign(this.goal, { pol: 1.45, dist: this.goal.dist * 0.92, y: this.city.high * 0.62 });
        } };
    }

    wheel(ev) {
        // the page keeps scrolling; the city zooms in full screen, or with Ctrl (the pinch of a trackpad)
        if (!this.state.full && !ev.ctrlKey) {
            return;
        }
        ev.preventDefault();
        this.zoom(Math.exp(clamp(ev.deltaY, -60, 60) * 0.006));
    }

    // ── one picture ──────────────────────────────────────────────────
    tick(now) {
        this.frame = null;
        if (!this.engine || this.gone) {
            return;
        }
        const again = () => (this.frame = requestAnimationFrame((t) => this.tick(t)));
        try {
            if (!this.engine.prepare()) {
                again();
                return;
            }
        } catch (error) {
            console.warn("NewSky dashboard: the 3D city could not start, the simple model is used.", error);
            this.engine = null;
            this.state.simple = true;
            return;
        }
        // full speed while something is moved by hand, thirty pictures a second for the life around it
        const rush = Boolean(this.pointers.size || this.flight || !this.settled || this.apart > 0.02);
        if (!rush && this.last && now - this.last < 29) {
            again();
            return;
        }
        const real = this.last ? (now - this.last) / 1000 : 0.016;
        this.last = now;
        const dt = Math.min(real, 0.1), engine = this.engine;
        this.time += dt;
        engine.time = this.time;
        this.measure(real, rush);
        engine.resize();

        // light and storeys move to where they were asked to be
        const night = LIGHTS.find((l) => l.key === this.state.light).value, open = this.state.open ? 0.78 : 0;
        const before = engine.night + engine.explode * 10 + engine.tint * 100;
        const ease = (from, to, speed) => (this.reduced ? to : Math.abs(to - from) < 0.0004 ? to : from + (to - from) * (1 - Math.exp(-dt * speed)));
        engine.night = ease(engine.night, night, 0.9);
        engine.explode = ease(engine.explode, open, 3);
        engine.tint = ease(engine.tint, this.natural ? 0 : 1, 2.4);
        const moved = before !== engine.night + engine.explode * 10 + engine.tint * 100;

        if (this.state.playing) {
            const day = Math.round(this.state.day);
            this.state.day = Math.min(this.state.day + ((this.span[1] - this.span[0]) / REPLAY) * dt, this.span[1]);
            if (Math.round(this.state.day) !== day) {
                this.paint();
            }
            if (this.state.day >= this.span[1]) {
                this.state.playing = false;
            }
        }
        this.runTour(dt);

        // colours
        let flashing = false;
        for (let i = 0; i < this.flash.length; i++) {
            if (this.flash[i] > 0) {
                this.flash[i] = Math.max(0, this.flash[i] - dt * 0.7);
                flashing = true;
            }
        }
        if (!this.settled || flashing || this.flashed) {
            const part = this.reduced ? 1 : 1 - Math.exp(-dt * 5);
            let rest = 0;
            for (let i = 0; i < this.look.length; i++) {
                const step = this.wish[i] - this.look[i];
                this.look[i] += step * part;
                rest = Math.max(rest, Math.abs(step));
            }
            this.settled = rest < 0.003;
            const shown = flashing ? this.look.map((v, i) => (i % 7 === 3 ? v + this.flash[(i / 7) | 0] * 1.6 : v)) : this.look;
            writeUnits(this.city.units, shown, this.walls, this.roofs);
            engine.setBatch("walls", "box", "solid", this.walls);
            engine.setBatch("roofs", "box", "solid", this.roofs);
            this.writeBeams();
            this.flashed = flashing;
        }
        engine.setBatch("cars", "box", "solid", driveCars(this.still, this.time));
        engine.setBatch("birds", "bird", "far", flyBirds(this.city, engine.night > 0.7 ? -1e3 : this.time));

        // camera
        const c = this.camera, g = this.goal, touring = this.state.step >= 0;
        if (this.state.turning && !this.pointers.size && !this.hover) {
            // a slow swing that never leaves the plateau out of the picture for long
            g.az += dt * (touring ? 0.045 : 0.026) * Math.cos((this.time - 100) * 0.09);
        }
        const speed = this.pointers.size ? 14 : touring ? 1.1 : 2.3;
        if (this.flight) {
            this.flight.time += dt / 5.5;
            const t = Math.min(this.flight.time, 1), part = t * t * t * (t * (t * 6 - 15) + 10);
            for (const key of Object.keys(c)) {
                c[key] = this.flight.from[key] + (g[key] - this.flight.from[key]) * part;
            }
            this.flight = t < 1 ? this.flight : null;
        } else {
            for (const key of Object.keys(c)) {
                c[key] = ease(c[key], g[key], speed);
            }
        }
        this.apart = Math.abs(g.az - c.az) + Math.abs(g.pol - c.pol) + Math.abs(g.dist / c.dist - 1) + (Math.abs(g.x - c.x) + Math.abs(g.y - c.y) + Math.abs(g.z - c.z)) / c.dist;
        const { eye, target } = this.viewpoint(c, dt);
        if (this.time > (this.measured || 0) + 0.25 || !this.shift) {
            this.measured = this.time;
            this.room = this.free().shift;
        }
        this.shift = (this.shift || this.room).map((v, i) => ease(v, this.room[i], 3));
        engine.setCamera(eye, target, this.shift);
        engine.render({ shadows: true });
        if (!this.drawn) {
            this.drawn = true;
            this.canvas.el.classList.add("is-drawn");
        }
        this.placeTags();
        const alive = !this.reduced && !this.calm && now - this.stirred < REST;
        if (this.visible && !document.hidden && (alive || rush || moved || this.apart > 0.004 || this.state.step >= 0 || this.state.playing || this.looksAround)) {
            again();
        }
    }

    /** A slow machine gets a simpler picture instead of a jerky one. */
    measure(seconds, rush) {
        if (seconds > 0.25) { // the window is hidden, not slow
            return;
        }
        this.frames.push(seconds - (rush ? 0.016 : 0.033));
        if (this.frames.length < 24) {
            return;
        }
        const late = this.frames.sort((a, b) => a - b)[12];
        this.frames = [];
        if (late > 0.010) {
            // still slow with the simplest picture: it only moves when asked to
            this.calm = this.calm || this.engine.quality <= 0.5;
            this.engine.quality = Math.max(0.5, this.engine.quality - (late > 0.03 ? 0.35 : 0.2));
            this.smooth = 0;
        } else if (late < 0.003 && this.engine.quality < 1 && !this.engine.weak && ++this.smooth > 6 && this.raised < 3) {
            // it was slow for a moment only
            this.raised++;
            this.smooth = 0;
            this.engine.quality = Math.min(1, this.engine.quality + 0.25);
        }
    }

    writeBeams() {
        const data = [];
        this.city.units.forEach((unit, i) => {
            const at = i * 7, power = this.look[at + 6] + this.flash[i] * 1.2;
            if (power < 0.02) {
                return;
            }
            const place = unit.place;
            data.push(unit.x, 0.14 + place.levels * STOREY + (unit.roof ? 0.4 : 0), unit.z, 7, 0.34, 1.2 + power * 3.6, 0.34, 0,
                this.look[at] * 1.1 + 0.02, this.look[at + 1] * 1.1 + 0.02, this.look[at + 2] * 1.1 + 0.02, Math.min(power, 1.4) * 0.5,
                place.levels - 1, 0, 0, 0);
        });
        const chosen = this.state.unit;
        if (chosen) {
            const size = chosen.roof ? 2.6 : Math.max(chosen.place.w, chosen.place.d) + 2.2;
            const [x, z] = chosen.roof ? [chosen.x, chosen.z] : [chosen.place.x, chosen.place.z];
            data.push(x, 0.125, z, 9, size, 0.002, size, 0, 1, 0.78, 0.42, 1.2, 0, 0, 0, 0);
        }
        this.engine.setBatch("beams", "box", "light", new Float32Array(data));
    }

    placeTags() {
        const width = this.canvas.el.clientWidth, height = this.canvas.el.clientHeight;
        for (const b of this.city.buildings) {
            if (!b.tag) {
                continue;
            }
            const y = 0.12 + b.levels * STOREY + (b.levels - 1) * this.engine.explode + (b.detached ? 0.9 : 1.15);
            const [x, up, , w] = apply(this.engine.view, [b.x, y, b.z]);
            const shown = w > 0 && Math.abs(x) < 1 && Math.abs(up) < 1 && !this.flight;
            b.tag.style.opacity = shown ? 1 : 0;
            b.tag.style.pointerEvents = shown ? "" : "none";
            b.tag.style.transform = `translate(${((x + 1) / 2) * width}px, ${((1 - up) / 2) * height}px) translate(-50%, -50%) scale(${clamp(26 / w, 0.75, 1.15)})`;
        }
    }

    // ── pointer ──────────────────────────────────────────────────────
    pick(ev) {
        if (!this.engine || !this.engine.inverse) {
            return null;
        }
        const box = this.canvas.el.getBoundingClientRect();
        const px = ev.clientX - box.left, py = ev.clientY - box.top;
        const x = (px / box.width) * 2 - 1, y = 1 - (py / box.height) * 2;
        const from = this.engine.eye, to = apply(this.engine.inverse, [x, y, 0.9]);
        const ray = to.slice(0, 3).map((v, i) => v - from[i]);
        let best = null, near = Infinity;
        for (const unit of this.city.units) {
            const foot = unit.y + unit.level * this.engine.explode;
            const low = [unit.x - 0.5, foot, unit.z - 0.5], top = [unit.x + 0.5, foot + STOREY + (unit.roof ? 0.35 : 0), unit.z + 0.5];
            let enter = 0, leave = Infinity;
            for (let i = 0; i < 3; i++) {
                const a = (low[i] - from[i]) / ray[i], b = (top[i] - from[i]) / ray[i];
                enter = Math.max(enter, Math.min(a, b));
                leave = Math.min(leave, Math.max(a, b));
            }
            if (enter <= leave && enter < near) {
                near = enter;
                best = unit;
            }
        }
        return best && { unit: best, x: px, y: py, width: box.width };
    }

    onPointerDown(ev) {
        if (this.flight) { // the visitor takes over
            this.flight = null;
        }
        this.canvas.el.setPointerCapture(ev.pointerId);
        this.pointers.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
        this.moved = this.pointers.size > 1 ? this.moved : 0;
        this.state.tip = null;
        this.wake();
    }

    onPointerMove(ev) {
        const held = this.pointers.get(ev.pointerId);
        if (!held) {
            const hit = this.pick(ev), unit = hit && hit.unit;
            if (unit !== this.hover) {
                this.hover = unit;
                this.aim();
                this.wake();
            }
            this.state.tip = hit && {
                left: clamp(hit.x, 120, hit.width - 120), top: hit.y, below: hit.y < 190, unit, facts: this.facts(unit).slice(0, 4),
                color: this.marks[this.city.units.indexOf(unit)].color,
            };
            return;
        }
        const dx = ev.clientX - held.x, dy = ev.clientY - held.y;
        this.moved += Math.abs(dx) + Math.abs(dy);
        if (this.moved > 6 && this.state.step >= 0) {
            this.stopTour();
        }
        if (this.pointers.size === 2) {
            const other = [...this.pointers.entries()].find(([id]) => id !== ev.pointerId)[1];
            const was = Math.hypot(held.x - other.x, held.y - other.y), is = Math.hypot(ev.clientX - other.x, ev.clientY - other.y);
            this.zoom(was / Math.max(is, 1));
        } else if (ev.shiftKey || ev.buttons === 2) {
            const size = this.camera.dist * 0.0016, c = Math.cos(this.camera.az), s = Math.sin(this.camera.az);
            this.near = true;
            this.goal.x = clamp(this.goal.x - (dx * c + dy * s) * size, -this.city.reach, this.city.reach);
            this.goal.z = clamp(this.goal.z - (-dx * s + dy * c) * size, -this.city.reach, this.city.reach);
        } else {
            this.goal.az -= dx * 0.007;
            this.goal.pol = clamp(this.goal.pol - dy * 0.005, 0.12, 1.48);
        }
        held.x = ev.clientX;
        held.y = ev.clientY;
        this.wake();
    }

    onPointerUp(ev) {
        this.pointers.delete(ev.pointerId);
        if (this.moved < 6 && !this.pointers.size) {
            this.stopTour();
            const hit = this.pick(ev);
            hit ? this.choose(hit.unit) : this.closeUnit();
        }
        this.wake();
    }

    onPointerLeave() {
        this.hover = null;
        this.state.tip = null;
        this.aim();
        this.wake();
    }

    onPointerCancel(ev) {
        this.pointers.delete(ev.pointerId);
        this.moved = 99;
        this.onPointerLeave();
    }

    onKeyDown(ev) {
        const turn = { ArrowLeft: -0.25, ArrowRight: 0.25 }[ev.key];
        if (turn) {
            this.goal.az += turn;
        } else if (ev.key === "+" || ev.key === "=") {
            this.zoom(0.85);
        } else if (ev.key === "-") {
            this.zoom(1.18);
        } else {
            return;
        }
        ev.preventDefault();
        this.wake();
    }

    choose(unit) {
        this.state.unit = unit;
        this.state.tip = null;
        this.fly(unit.x, unit.y + unit.level * (this.state.open ? 0.78 : 0) + 0.2, unit.z, 11.5, 1.3);
        this.face(unit);
        this.aim();
    }

    closeUnit() {
        if (this.state.unit) {
            this.state.unit = null;
            this.near = false;
            this.frameAll();
            this.aim();
        }
        this.wake();
    }

    /** What is known of a unit, in words. */
    facts(unit) {
        const { formatMoney, formatDate, labels } = this.props;
        const rows = [[_t("Status"), labels[unit.state]], [_t("Price"), formatMoney(unit.price)]];
        if (unit.area) {
            rows.push([_t("Area"), sprintf(_t("%s m²"), unit.area)], [_t("Price per m²"), formatMoney(unit.price / unit.area)]);
        }
        if (unit.demand) {
            rows.push([_t("Customers asking for it"), String(unit.demand)]);
        }
        if (unit.customer) {
            rows.push([_t("Customer"), unit.customer]);
        }
        if (unit.signed) {
            rows.push([_t("Contract date"), formatDate(unit.signed)]);
        }
        if (unit.due) {
            rows.push([_t("Paid"), `${formatMoney(unit.paid || 0)} (${Math.round(((unit.paid || 0) / unit.due) * 100)}%)`]);
        }
        if (unit.late) {
            rows.push([_t("Overdue"), `${formatMoney(unit.late)} · ${sprintf(_t("%s days"), unit.late_days)}`]);
        }
        if (unit.delivery) {
            rows.push([_t("Delivery"), formatDate(unit.delivery)]);
        }
        return rows.map(([label, value]) => ({ label, value }));
    }

    place(unit) {
        return [unit.zone, unit.building, unit.floor].filter(Boolean).join(" · ");
    }

    // ── guided tour ──────────────────────────────────────────────────
    get tour() {
        const { units, zones } = this.city, { compact } = this.props;
        const known = this.lenses.map((l) => l.key), steps = [];
        const best = (list, key) => list.reduce((a, b) => ((key(b) || 0) > (key(a) || 0) ? b : a), list[0]);
        const sold = units.filter((u) => u.state === 2), sale = units.filter((u) => u.state === 0);
        const all = () => {
            this.near = false;
            this.frameAll();
        };
        const to = (unit) => () => {
            this.fly(unit.x, unit.y + 0.3, unit.z, 12);
            this.face(unit);
        };
        steps.push(this.opening);
        steps.push({ time: 6.5, lens: "state", light: "dusk", go: all, text: sprintf(
            _t("%(project)s: %(count)s units worth %(value)s, %(rate)s of them sold."),
            { project: this.props.scene.project, count: units.length, value: compact(units.reduce((s, u) => s + u.price, 0)),
              rate: `${Math.round((sold.length / units.length) * 100)}%` }) });
        if (sold.length && zones.length > 1) {
            const rates = zones.map((zone) => {
                const inside = units.filter((u) => u.zone === zone.name);
                return { zone, count: inside.filter((u) => u.state === 2).length, total: inside.length };
            });
            const top = best(rates, (r) => r.count / r.total);
            steps.push({ time: 6, lens: "state", light: "dusk", go: () => this.fly(top.zone.x, 1, top.zone.z, Math.max(top.zone.w, top.zone.d) * 2.1), text: sprintf(
                _t("Best-selling zone: %(zone)s, %(sold)s of %(total)s units sold."), { zone: top.zone.name, sold: top.count, total: top.total }) });
        }
        if (known.includes("time")) {
            steps.push({ time: REPLAY + 1.5, lens: "time", light: "dusk", go: all, text: _t("This is how the sales happened, day by day.") });
        }
        if (known.includes("price") && units.some((u) => u.area)) {
            const top = best(units.filter((u) => u.area), (u) => u.price / u.area);
            steps.push({ time: 6, lens: "price", light: "day", go: to(top), text: sprintf(top.zone
                ? _t("The highest price per square metre is %(price)s, in %(zone)s.") : _t("The highest price per square metre is %(price)s."), { zone: top.zone, price: compact(top.price / top.area) }) });
        }
        const asked = Math.max(...units.map((u) => u.demand || 0));
        // nothing to say when several units share the first place
        if (known.includes("demand") && asked > 1 && units.filter((u) => u.demand === asked).length === 1) {
            const top = best(units, (u) => u.demand);
            steps.push({ time: 6, lens: "demand", light: "dusk", go: to(top), text: sprintf(
                _t("The unit customers ask for most: %(unit)s, with %(count)s requests."), { unit: top.code, count: top.demand }) });
        }
        if (known.includes("late") && units.some((u) => u.late)) {
            const places = this.city.buildings.map((b) => ({ b, late: b.units.reduce((s, u) => s + (u.late || 0), 0) }));
            const top = best(places, (p) => p.late);
            steps.push({ time: 6.5, lens: "late", light: "dusk", go: () => this.fly(top.b.x, top.b.levels * 0.25, top.b.z, 9 + top.b.levels), text: sprintf(
                _t("Most of the overdue money is in building %(building)s: %(amount)s."), { building: top.b.name, amount: compact(top.late) }) });
        }
        if (sale.length) {
            steps.push({ time: 7, lens: "state", light: "dusk", open: true, group: 0, go: all, text: sprintf(
                _t("%(count)s units are still for sale, worth %(value)s."), { count: sale.length, value: compact(sale.reduce((s, u) => s + u.price, 0)) }) });
        }
        return steps;
    }

    startTour() {
        this.state.unit = null;
        this.state.turning = !this.reduced;
        this.steps = this.tour;
        this.enter(0);
    }

    enter(index) {
        const step = this.steps[index];
        this.state.step = index;
        this.state.caption = step.text;
        this.left = step.time;
        this.state.light = step.light;
        this.state.open = Boolean(step.open);
        if (this.state.lens !== step.lens || step.lens === "time") {
            this.chooseLens(step.lens);
        }
        this.state.group = step.group ?? null;
        step.go();
        this.wake();
    }

    runTour(dt) {
        if (this.state.step < 0) {
            return;
        }
        this.left -= dt;
        if (this.left <= 0) {
            if (this.state.step + 1 < this.steps.length) {
                this.enter(this.state.step + 1);
            } else {
                this.stopTour();
                this.chooseLens("state");
                this.near = false;
                this.frameAll();
            }
        }
    }

    stopTour() {
        if (this.state.step >= 0) {
            Object.assign(this.state, { step: -1, caption: "", open: false, group: null, playing: false, light: "dusk" });
        }
    }
}
