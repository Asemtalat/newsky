from odoo import api, fields, models
from odoo.exceptions import ValidationError


class RequestReserve(models.TransientModel):
    _name = 'reserve.request.wizard'
    _description = 'Reserve Request Wizard'

    name = fields.Char()
    offer_id = fields.Many2one(comodel_name="sale.order")
    unit_id = fields.Many2one(comodel_name="product.template")
    amount = fields.Monetary(currency_field="currency_id")
    currency_id = fields.Many2one(comodel_name="res.currency", string="Currency", default=lambda self: self.env.company.currency_id)
    reservation_method_id = fields.Many2one("reservation.method", 'Reservation Method')


    def confirm(self):
        if self.amount < self.unit_id.min_deposit_amount:
            raise ValidationError("Cant Reserve With amount < Min. Deposit")
        if self.amount < 5000 :
            raise ValidationError("Cant Reserve With Amount Less than 5000")
        self.offer_id.hold_amount = self.amount
        self.offer_id.reservation_method_id = self.reservation_method_id
        self.offer_id.request_reserve = True
        self.offer_id.state = 'request_reserve'
        self.offer_id.hold_currency_id = self.currency_id.id
        # Create activity for sales team manager
        manager_group = self.env.ref('real_estate_security.group_sales_team_manager_menu')
        manager_users = self.env['res.users'].search([('all_group_ids', 'in', manager_group.ids)])
        
        for user in manager_users:
            self.env['mail.activity'].create({
                'activity_type_id': self.env.ref('mail.mail_activity_data_todo').id,
                'note': f'New reservation request for {self.unit_id.name} with amount {self.amount}',
                'user_id': user.id,
                'res_id': self.offer_id.id,
                'res_model_id': self.env['ir.model'].search([('model', '=', 'sale.order')], limit=1).id,
            })


class ReservationMethod(models.Model):
    _name = "reservation.method"
    _description = 'Reservation Method'
    _rec_name = "name"

    name = fields.Char("Name", translate=True)
    # delay_time = fields.Float("Delay")
