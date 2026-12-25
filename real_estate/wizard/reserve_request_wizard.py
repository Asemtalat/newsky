from odoo import _, api, fields, models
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
        self.ensure_one()
        offer = self.offer_id
        offer._check_step(['real_estate_security.group_user'], ['draft', 'sent'])
        offer._check_unit_available()
        if self.amount < offer.unit_id.min_deposit_amount:
            raise ValidationError(_("Cant Reserve With amount < Min. Deposit"))
        if self.amount < 5000:
            raise ValidationError(_("Cant Reserve With Amount Less than 5000"))
        offer.sudo().write({
            'hold_amount': self.amount,
            'reservation_method_id': self.reservation_method_id.id,
            'request_reserve': True,
            'state': 'request_reserve',
            'hold_currency_id': self.currency_id.id,
        })
        # Create activity for sales team manager
        manager_group = self.env.ref('real_estate_security.group_sales_team_manager_menu')
        manager_users = self.env['res.users'].sudo().search([('share', '=', False), ('all_group_ids', 'in', manager_group.ids)])
        
        for user in manager_users:
            # sudo: the salesperson asks, the managers are told, whatever each of them may read
            offer.sudo().activity_schedule(
                'mail.mail_activity_data_todo', user_id=user.id,
                note=_('New reservation request for %(unit)s with amount %(amount)s',
                       unit=offer.unit_id.name, amount=self.currency_id.format(self.amount)))


class ReservationMethod(models.Model):
    _name = "reservation.method"
    _description = 'Reservation Method'
    _rec_name = "name"

    name = fields.Char("Name", translate=True)
    # delay_time = fields.Float("Delay")
