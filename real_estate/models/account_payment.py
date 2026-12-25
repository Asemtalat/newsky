from odoo import api, fields, models


class AccountPayment(models.Model):
    _inherit = "account.payment"

    reservation_method_id = fields.Many2one("reservation.method", 'Reservation Method')
    pay_type = fields.Selection(
        [('contracting', 'DownPayment'), ('delivery', 'Delivery'), ('maintenance', 'Maintenance'), ('eoi', 'EOI'),
         ('installment', 'Installment'), ('reservation', 'Reservation')], string='Installment Type')
    other_destination_account_id = fields.Many2one(
        'account.account', string='Other Destination Account',
        help="Counterpart account used instead of the partner's receivable / payable account, "
             "e.g. the EOI account of the project.")
    so_id = fields.Many2one('sale.order', string='Sale Order', index=True)
    offer_id = fields.Many2one('sale.order', string='Offer', index=True)
    unit_id = fields.Many2one('product.template', compute="_compute_unit_id", store=True)
    unit_state = fields.Selection(related="unit_id.state", string="Unit Status")
    partner_category_id = fields.Many2many(related='partner_id.category_id', string='Customer Tags')
    notes = fields.Text(string="Notes")
    install_id = fields.Many2one("account.move", string='Installment')

    @api.depends('so_id.unit_id', 'offer_id.unit_id')
    def _compute_unit_id(self):
        for payment in self:
            payment.unit_id = payment.so_id.unit_id or payment.offer_id.unit_id

    @api.depends('other_destination_account_id')
    def _compute_destination_account_id(self):
        super()._compute_destination_account_id()
        for payment in self.filtered('other_destination_account_id'):
            payment.destination_account_id = payment.other_destination_account_id

    def action_post(self):
        res = super().action_post()
        reserved_stage = self.env.ref('real_estate_crm.stage_reserved', raise_if_not_found=False)
        for payment in self.filtered(lambda p: p.pay_type == 'reservation' and p.unit_id):
            offer = payment.offer_id or payment.so_id
            if offer.state == 'pending':
                # sudo: the accountant posts the payment, the offer follows
                offer.sudo().state = 'reservation'
                payment.unit_id.sudo().booked_date = fields.Date.context_today(self)
                payment.unit_id.sudo().action_book_product()
                if reserved_stage and offer.opportunity_id:
                    offer.opportunity_id.sudo().with_context(offer=True, real_estate_flow=True).stage_id = reserved_stage
        return res


class AccountJournal(models.Model):
    _inherit = 'account.journal'

    is_blank = fields.Boolean(string="Blank Journal", help="Journal used by default for unit reservations and EOI.")


class PaymentRegister(models.TransientModel):
    _inherit = 'account.payment.register'

    @api.depends('available_journal_ids')
    def _compute_journal_id(self):
        super()._compute_journal_id()
        for wizard in self:
            blank = wizard.available_journal_ids._origin.filtered('is_blank')[:1]
            if blank:
                wizard.journal_id = blank
