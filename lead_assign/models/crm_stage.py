import re
from odoo import api, fields, models, _, tools



class CRMStage(models.Model):
    _inherit = 'crm.stage'

    is_refreshed = fields.Boolean('Is Refreshed')
    is_pending_reservation = fields.Boolean('Is Pending Reservation')
    is_reserved = fields.Boolean('Is Reserved')
    is_downpayment = fields.Boolean('Is Downpayment')
    is_pending_contract = fields.Boolean('Is Pending Contract')
    is_sold = fields.Boolean('Is Sold')
