from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


def check_discount(records):
    for record in records:
        price = record.unit_id.price_before_discount
        value = record.discount_amount if record.discount_type == 'amount' else price * record.discount_percentage / 100
        if value <= 0 or value >= price:
            raise ValidationError(_("The discount must be more than zero and less than the price of the unit."))


class RequestDiscountWizard(models.Model):
    _name = 'discount.request.wizard'
    _description = 'Discount Request Wizard'

    offer_id = fields.Many2one(comodel_name="sale.order")
    unit_id = fields.Many2one(comodel_name="product.template")
    discount_type = fields.Selection(string="Type", selection=[('amount', 'Amount'), ('percent', 'Percentage'),],
                                     default='amount')
    unit_price = fields.Float(related="unit_id.price_before_discount")
    discount_percentage = fields.Float()
    discount_amount = fields.Float()

    def confirm(self):
        self.ensure_one()
        check_discount(self)
        self.offer_id._check_step((), ('draft', 'sent'))
        discount_req = self.env['discount.request'].create({'offer_id':self.offer_id.id,
                                                           'unit_id':self.unit_id.id,
                                                           'discount_type':self.discount_type,
                                                           'discount_percentage':self.discount_percentage,
                                                           'discount_amount':self.discount_amount,
                                                           })
        self.offer_id.discount_request_id = discount_req.id

class RequestDiscount(models.Model):
    _name = 'discount.request'
    _description = 'Discount Request'

    name = fields.Char()
    offer_id = fields.Many2one(comodel_name="sale.order")
    unit_id = fields.Many2one(comodel_name="product.template")
    discount_type = fields.Selection(string="Type", selection=[('amount', 'Amount'), ('percent', 'Percentage'),],
                                     default='amount')
    unit_price = fields.Float(related="unit_id.price_before_discount")
    discount_percentage = fields.Float()
    discount_amount = fields.Float()
    price_after_disc = fields.Float(compute='compute_price_after_disc')
    state = fields.Selection(selection=[('draft', 'Draft'),
                                        ('first_approval', 'First Approval'),
                                        ('second_approval', 'Second Approval'),
                                        ('approved', 'Approved'),
                                        ('rejected', 'Rejected'),
                                        ],default='draft')

    @api.depends('offer_id.name')
    def _compute_display_name(self):
        for request in self:
            request.display_name = request.offer_id.name

    @api.constrains('discount_type', 'discount_percentage', 'discount_amount', 'unit_id')
    def _check_discount(self):
        check_discount(self)

    @api.model_create_multi
    def create(self, vals_list):
        requests = super().create(vals_list)
        if not self.env.su and any(request.state != 'draft' for request in requests):
            raise AccessError(_('A discount request starts as a draft.'))
        return requests

    def write(self, vals):
        if not self.env.su:
            if 'state' in vals:
                raise AccessError(_('The status of a discount request changes only through its approvals.'))
            if any(request.state != 'draft' for request in self):
                raise UserError(_('This discount request is already being approved: it can no longer change.'))
        return super().write(vals)

    def _check_approval(self, group, state):
        self.ensure_one()
        if self.env.su:
            return
        if not self.env.user.has_group(group):
            raise AccessError(_('You are not allowed to do this step. Ask the person in charge of it.'))
        if self.state != state:
            raise UserError(_('This discount request is no longer at this step. Refresh the page.'))

    def action_first_approve(self):
        self._check_approval('real_estate.discount_first_approve', 'draft')
        self.sudo().state = 'first_approval'

    def action_second_approval(self):
        self._check_approval('real_estate.discount_second_approve', 'first_approval')
        self.sudo().state = 'second_approval'

    def action_approved(self):
        self.ensure_one()
        self._check_approval('real_estate.discount_final_approve', 'second_approval')
        if self.offer_id.state not in ('draft', 'sent'):
            raise UserError(_('The offer is already reserved or contracted: its price can no longer change.'))
        self = self.sudo()
        self.state = 'approved'
        # sudo: whoever approves the discount does not need the right to edit units
        self.unit_id.sudo().write({
            'apply_discount': True,
            'discount_type': 'amount' if self.discount_type == 'amount' else 'percentage',
            'discount_percentage': self.discount_percentage,
            'discount_amount': self.discount_amount,
        })
        self.offer_id._onchange_payment_plan_id()

    def action_reject(self):
        self.ensure_one()
        if not self.env.su and not any(self.env.user.has_group(f'real_estate.discount_{step}_approve') for step in ('first', 'second', 'final')):
            raise AccessError(_('You are not allowed to do this step. Ask the person in charge of it.'))
        if self.state in ('approved', 'rejected'):
            raise UserError(_('This discount request was already answered.'))
        self = self.sudo()
        self.state = 'rejected'
        self.offer_id.discount_request_id = False

    @api.depends('unit_id','unit_id.price_before_discount',
                  'discount_type', 'discount_amount',
                  'discount_percentage')
    def compute_price_after_disc(self):
        for rec in self:
            price = rec.unit_id.price_before_discount
            if rec.discount_type == 'amount':
                price_after_disc = price - rec.discount_amount
            else:
                price_after_disc = price - (rec.discount_percentage / 100 * price)
            rec.price_after_disc = price_after_disc

