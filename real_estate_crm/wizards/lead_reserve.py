from odoo import _, api, fields, models
from odoo.exceptions import UserError

MIN_RESERVATION = 5000  # same floor as reserve.request.wizard


class LeadReserveWizard(models.TransientModel):
    _name = 'lead.reserve.wizard'
    _description = 'Reserve a Unit from the Lead'

    lead_id = fields.Many2one('crm.lead', required=True, ondelete='cascade')
    unit_id = fields.Many2one(
        'product.template', string='Unit', required=True,
        domain="[('is_residential', '=', True), ('state', 'in', ('sale', 'hold'))]")
    partner_id = fields.Many2one(related='lead_id.partner_id')
    currency_id = fields.Many2one(related='unit_id.currency_id')
    list_price = fields.Float(related='unit_id.list_price', string='Unit Price')
    total_area = fields.Float(related='unit_id.total_Area', string='Area')
    already_requested = fields.Boolean(compute='_compute_already_requested')
    allowed_plan_ids = fields.Many2many('payment.plan', compute='_compute_allowed_plans')
    payment_plan_id = fields.Many2one(
        'payment.plan', required=True, compute='_compute_defaults', store=True, readonly=False,
        domain="[('id', 'in', allowed_plan_ids)]")
    amount = fields.Monetary(
        'Reservation Amount', required=True, compute='_compute_defaults', store=True, readonly=False)
    reservation_method_id = fields.Many2one(
        'reservation.method', required=True, default=lambda self: self.env['reservation.method'].search([], limit=1))

    @api.depends('unit_id')
    def _compute_already_requested(self):
        for wizard in self:
            wizard.already_requested = bool(wizard.unit_id - wizard.unit_id._without_reservation_request())

    @api.depends('unit_id')
    def _compute_allowed_plans(self):
        for wizard in self:
            unit = wizard.unit_id
            wizard.allowed_plan_ids = (
                unit.payment_plan_id or unit.re_project_id.payment_plan_ids or self.env['payment.plan'].search([]))

    @api.depends('unit_id')
    def _compute_defaults(self):
        for wizard in self:
            wizard.payment_plan_id = wizard.allowed_plan_ids[:1]
            wizard.amount = max(wizard.unit_id.min_deposit_amount, MIN_RESERVATION)

    def action_reserve(self):
        """Create the offer and send its reservation request. The approvals and the payment follow as usual."""
        self.ensure_one()
        lead = self.lead_id
        lead._check_can_reserve()
        if not lead.partner_id:
            if not (lead.contact_name or lead.partner_name):
                raise UserError(_('Enter the name of the customer on the lead first.'))
            lead._handle_partner_assignment(create_missing=True)
        if lead.type == 'lead':
            lead.convert_opportunity(lead.partner_id)
        lead.unit_id = self.unit_id
        order = lead.reservation_order_id
        if order.unit_id != self.unit_id or order.partner_id != lead.partner_id:
            order = self.env['sale.order']
        if not order:
            values = {key[len('default_'):]: value for key, value in lead.action_new_quotation()['context'].items()
                      if key.startswith('default_') and key[len('default_'):] in self.env['sale.order']._fields}
            order = self.env['sale.order'].create({
                **values, 'partner_id': lead.partner_id.id, 'opportunity_id': lead.id, 'unit_id': self.unit_id.id})
        if order.payment_plan_id != self.payment_plan_id or not order.order_line:
            order.payment_plan_id = self.payment_plan_id
            order.onchange_payment_plan_id()
        self.env['reserve.request.wizard'].create({
            'offer_id': order.id, 'unit_id': self.unit_id.id, 'amount': self.amount,
            'currency_id': self.currency_id.id, 'reservation_method_id': self.reservation_method_id.id,
        }).confirm()
        lead.message_post(body=_(
            'Reservation of %(unit)s requested on %(order)s with %(amount)s.', unit=self.unit_id.name,
            order=order.name, amount=self.currency_id.format(self.amount)))
        return {'type': 'ir.actions.act_window_close'}
