import {browser} from "@web/core/browser/browser";
import {registry} from "@web/core/registry";

/** Shows the "web.notify" bus messages sent by res.users.notify_*(). */
export const webNotificationService = {
    dependencies: ["bus_service", "notification", "action"],

    start(env, {bus_service, notification, action}) {
        const display = (notif) => {
            const buttons = [];
            if (notif.action) {
                const params = notif.action.context?.params || {};
                buttons.push({
                    name: params.button_name || env._t?.("Open") || "Open",
                    primary: true,
                    onClick: async () => {
                        await action.doAction(notif.action);
                        close();
                    },
                });
            }
            const close = notification.add(notif.message, {
                title: notif.title,
                type: notif.type === "default" ? "info" : notif.type,
                sticky: notif.sticky,
                buttons,
            });
        };
        bus_service.subscribe("web.notify", (notifications) => {
            for (const notif of notifications) {
                browser.setTimeout(() => display(notif));
            }
        });
        bus_service.start();
    },
};

registry.category("services").add("webNotification", webNotificationService);
