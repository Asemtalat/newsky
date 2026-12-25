import re

from odoo import api, fields, models


def phone_key(phone):
    """Last ten digits: 01001234567, +20 100 123 4567 and 0020100... are one number."""
    digits = re.sub(r'\D', '', phone or '')
    return digits[-10:] if len(digits) >= 8 else ''


def phone_keys(*phones):
    keys = sorted({phone_key(phone) for phone in phones} - {''})
    return f"|{'|'.join(keys)}|" if keys else False


class CrmLead(models.Model):
    _inherit = 'crm.lead'

    broker_portal = fields.Boolean('Registered on the Broker Portal', readonly=True, copy=False)
    broker_protected_until = fields.Date(
        'Protected Until', copy=False, tracking=True,
        help="Until this day the client belongs to this broker: no other broker can register the same phone number.")
    phone_keys = fields.Char(compute='_compute_phone_keys', store=True, index=True)

    @api.depends('phone', 'mobile')
    def _compute_phone_keys(self):
        for lead in self:
            lead.phone_keys = phone_keys(lead.phone, lead.mobile)
