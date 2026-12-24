from odoo import api, fields, models


class CancelReasons(models.Model):
    _name = 'cancel.reason'
    _description = 'Cancel Reason'

    name = fields.Char()


class CancelReasonWizard(models.TransientModel):
    _name = 'cancel.reason.wizard'
    _description = 'Cancel Reason Wizard'

    name = fields.Char()
    cancel_reason_id = fields.Many2one(comodel_name="cancel.reason",)
    sale_order_id = fields.Many2one(comodel_name="sale.order",)
    cancel_date = fields.Date('Cancel Date')

    def confirm(self):
        self.sale_order_id.write({
            'cancellation_reason_id': self.cancel_reason_id.id,
            'cancel_date': self.cancel_date or fields.Date.context_today(self),
            'state': 'cancel_request',
        })
