from odoo import _, api, fields, models
from odoo.exceptions import ValidationError


class ResConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    broker_protection_days = fields.Integer(
        'Protection of the Client (days)', default=30, config_parameter='newsky_broker_portal.protection_days')
    broker_hold_days = fields.Integer(
        'Length of a Hold (days)', default=2, config_parameter='newsky_broker_portal.hold_days')
    broker_max_requests = fields.Integer(
        'Hold Requests Waiting at Once', default=5, config_parameter='newsky_broker_portal.max_requests')

    @api.constrains('broker_protection_days', 'broker_hold_days', 'broker_max_requests')
    def _check_broker_settings(self):
        if any(min(s.broker_protection_days, s.broker_hold_days, s.broker_max_requests) < 1 for s in self):
            raise ValidationError(_("The settings of the broker portal must be one at least."))
