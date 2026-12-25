from odoo import _, fields, models


class ProductRequest(models.Model):
    _inherit = 'product.request'

    broker_id = fields.Many2one('res.partner', readonly=True, tracking=True, index='btree_not_null')
    lead_id = fields.Many2one('crm.lead', string='Client of the Broker', readonly=True)

    def action_approve_request(self):
        self.ensure_one()
        lead = self.lead_id
        if lead and not self.customer_id:
            self._check_hold_rights('real_estate.group_unit_hold_request', 'real_estate_security.group_manager')
            # sudo: the contact of the client is created by the approval, not by the broker
            lead = lead.sudo()
            if not lead.partner_id:
                lead._handle_partner_assignment(create_missing=True)
            self.sudo().customer_id = lead.partner_id
        return super().action_approve_request()

    def _broker_state(self):
        """Where the request stands, for the broker: waiting, held, ended or refused."""
        self.ensure_one()
        if self.state == 'approve':
            unit = self.product_id
            return 'held' if unit.requset_id == self and unit.state == 'hold' else 'ended'
        return 'waiting' if self.state == 'request' and self.active else 'refused'
