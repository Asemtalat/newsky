/** @odoo-module **/
// The dashboard and its 3D city are fetched when somebody opens them: the other screens of the system do not carry them.
import { Component, onMounted, onWillUnmount, useState, xml } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { loadBundle } from "@web/core/assets";

class DashboardLoader extends Component {
    static props = { "*": true };
    static template = xml`
        <t t-if="state.ready" t-component="Dashboard"/>
        <div t-else="" class="d-flex flex-grow-1 align-items-center justify-content-center text-muted">
            <i class="fa fa-2x" t-att-class="state.failed ? 'fa-plug' : 'fa-circle-o-notch fa-spin'"/>
        </div>`;

    setup() {
        this.state = useState({ ready: false, failed: false });
        onMounted(async () => {
            try {
                await loadBundle("newsky_dashboard.assets_dashboard");
                this.Dashboard = registry.category("lazy_components").get("NewskyDashboard");
                this.state.ready = !this.gone;
            } catch (error) {
                console.error(error);
                this.state.failed = !this.gone;
            }
        });
        onWillUnmount(() => (this.gone = true));
    }
}

registry.category("actions").add("newsky_dashboard", DashboardLoader);
