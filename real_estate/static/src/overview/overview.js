/** @odoo-module **/
import { Component, onWillUnmount, useEffect, useState } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { formatFloat, formatInteger } from "@web/views/fields/formatters";
import { formatCurrency } from "@web/core/currency";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { useService } from "@web/core/utils/hooks";

const still = () => browser.matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Counts up to its value the first time it is shown, and moves to the new one when it changes. */
export class CountUp extends Component {
    static template = "real_estate.CountUp";
    static props = { value: Number, money: { type: Boolean, optional: true }, currencyId: { optional: true }, digits: { optional: true } };
    setup() {
        this.state = useState({ now: still() ? this.props.value : 0 });
        let frame;
        useEffect(
            (target) => {
                const from = this.state.now;
                if (from === target) {
                    return;
                }
                // a page in the background gets no frames: show the value at once
                if (still() || document.hidden) {
                    this.state.now = target;
                    return;
                }
                const start = performance.now();
                const step = (time) => {
                    const t = Math.min(1, Math.max(0, (time - start) / 700));
                    this.state.now = t === 1 ? target : from + (target - from) * (1 - (1 - t) ** 3);
                    if (t < 1) {
                        frame = browser.requestAnimationFrame(step);
                    }
                };
                frame = browser.requestAnimationFrame(step);
                return () => browser.cancelAnimationFrame(frame);
            },
            () => [this.props.value]
        );
        onWillUnmount(() => browser.cancelAnimationFrame(frame));
    }
    get text() {
        const { money, currencyId, digits } = this.props;
        const now = this.state.now;
        if (money) {
            return formatCurrency(Math.round(now), currencyId, { digits: [16, 0] });
        }
        return digits ? formatFloat(now, { digits: [16, digits] }) : formatInteger(Math.round(now));
    }
}

/** Steps of a file: done, current, still to come. Value: {hint, stopped, steps: [{key, label, note, state}]} */
export class JourneyField extends Component {
    static template = "real_estate.Journey";
    static props = { ...standardFieldProps };
    get journey() {
        return this.props.record.data[this.props.name] || null;
    }
    get progress() {
        const steps = this.journey.steps;
        const done = steps.filter((step) => step.state === "done").length;
        return Math.min(100, (100 * done) / Math.max(1, steps.length - 1));
    }
}

/** Units of a project / phase / building / floor by status. A status opens its units. */
export class InventoryField extends Component {
    static template = "real_estate.Inventory";
    static components = { CountUp };
    static props = { ...standardFieldProps, compact: { type: Boolean, optional: true } };
    setup() {
        this.action = useService("action");
    }
    get data() {
        return this.props.record.data[this.props.name] || null;
    }
    open(ev, segment) {
        ev.stopPropagation();
        this.action.doAction({
            type: "ir.actions.act_window",
            name: segment.label,
            res_model: "product.template",
            views: [[false, "kanban"], [false, "list"], [false, "form"]],
            domain: segment.domain,
        });
    }
}

/** Figures of a record. Value: [{key, label, value, money, tone, icon}] */
export class TilesField extends Component {
    static template = "real_estate.Tiles";
    static components = { CountUp };
    static props = { ...standardFieldProps };
    get tiles() {
        return this.props.record.data[this.props.name] || [];
    }
}

registry.category("fields").add("re_journey", { component: JourneyField, supportedTypes: ["json"] });
registry.category("fields").add("re_tiles", { component: TilesField, supportedTypes: ["json"] });
registry.category("fields").add("re_inventory", {
    component: InventoryField,
    supportedTypes: ["json"],
    extractProps: ({ options }) => ({ compact: Boolean(options.compact) }),
});
