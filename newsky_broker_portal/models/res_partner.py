from odoo import _, api, fields, models
from odoo.exceptions import UserError

from .crm_lead import phone_keys


class ResPartner(models.Model):
    _inherit = 'res.partner'

    phone_keys = fields.Char(compute='_compute_phone_keys', store=True, index=True)
    broker_portal_access = fields.Boolean('Portal Access', compute='_compute_broker_portal_access')

    broker_client_count = fields.Integer('Clients', compute='_compute_broker_counts')
    broker_hold_count = fields.Integer('Hold Requests', compute='_compute_broker_counts')

    def _compute_broker_counts(self):
        clients = dict(self.env['crm.lead']._read_group(
            [('broker_id', 'in', self.ids), ('broker_portal', '=', True)], ['broker_id'], ['__count']))
        holds = dict(self.env['product.request']._read_group(
            [('broker_id', 'in', self.ids)], ['broker_id'], ['__count']))
        for partner in self:
            partner.broker_client_count = clients.get(partner, 0)
            partner.broker_hold_count = holds.get(partner, 0)

    @api.depends('phone', 'mobile')
    def _compute_phone_keys(self):
        for partner in self:
            partner.phone_keys = phone_keys(partner.phone, partner.mobile)

    @api.depends('user_ids.active', 'child_ids.user_ids.active')
    def _compute_broker_portal_access(self):
        for partner in self:
            partner.broker_portal_access = bool((partner | partner.child_ids).sudo().user_ids.filtered('active'))

    def action_broker_access(self):
        """The standard portal invitation, for the broker and the people who work with him."""
        self.ensure_one()
        if not self.broker:
            raise UserError(_("Tick \"Broker\" on this contact first."))
        return self.env['ir.actions.act_window']._for_xml_id('portal.partner_wizard_action') | {
            'context': {'active_model': 'res.partner', 'active_ids': self.ids}}

    def action_broker_preview(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_url', 'target': 'new', 'url': f'/broker?preview={self.id}'}


class ResUsers(models.Model):
    _inherit = 'res.users'

    def _broker(self):
        """The broker this user works for: his own contact, or the company it belongs to."""
        self.ensure_one()
        partner = self.sudo().partner_id
        return next((p for p in (partner.commercial_partner_id, partner) if p.broker and p.active), partner.browse())
