from odoo import _, api, fields, models
from odoo.exceptions import UserError


class AccountMove(models.Model):
    _inherit = "account.move"

    is_unit_cost = fields.Boolean('Unit Cost')
    is_cost_entry = fields.Boolean('Cost Entry')
    partner_category_id = fields.Many2many(related='partner_id.category_id', string='Customer Tags')
    partner_categ_id = fields.Many2one(
        "res.partner.category", string="Customer Tag", compute="_compute_partner_categ_id", store=True)
    unit_id = fields.Many2one(
        'product.template', string='Unit', compute='_compute_unit_id', store=True, readonly=False, index=True)
    check = fields.Boolean()
    sale_order = fields.Many2one('sale.order', string="Contract", index=True)
    sale_order_line = fields.Many2one('sale.order.line', string="Contract Line")
    install_seq = fields.Char("Installment Sequence")
    date_temp = fields.Date('Due Temp')
    collect_date = fields.Date('Collect Date')
    state = fields.Selection(
        selection_add=[
            ('waiting_approval', 'Waiting For Approval'),
            ('approved', 'Approved'),
            ('posted',),
        ],
        ondelete={'waiting_approval': 'set draft', 'approved': 'set draft'})
    pay_type = fields.Selection(
        [('contracting', 'DownPayment'), ('delivery', 'Delivery'), ('maintenance', 'Maintenance'), ('eoi', 'EOI'),
         ('installment', 'Installment'), ('reservation', 'Reservation'), ('waiver', 'Waiver'),
         ('penalties', 'Penalties')], string='Installment Type')
    utility_invoice = fields.Boolean(default=False)
    analytic_account_id = fields.Many2one('account.analytic.account', string='Analytic Account', index=True)

    def _get_starting_sequence(self):
        self.ensure_one()
        if self.journal_id.type in ('sale', 'bank', 'cash'):
            return "%s/%04d/00000" % (self.journal_id.code, self.date.year)
        return "%s/%04d/%02d/0000" % (self.journal_id.code, self.date.year, self.date.month)

    @api.depends('partner_id.category_id')
    def _compute_partner_categ_id(self):
        for move in self:
            move.partner_categ_id = move.partner_id.category_id[:1]

    @api.depends('origin_payment_id.unit_id')
    def _compute_unit_id(self):
        for move in self:
            move.unit_id = move.unit_id or move.origin_payment_id.unit_id

    # ---- approval of manual journal entries
    def send_cfo_approval(self):
        self.ensure_one()
        approvers = self.env.ref('real_estate.group_cfo_director').all_user_ids.filtered('active')
        if not approvers:
            raise UserError(_('Nobody is in the "CFO Director" group to approve this entry.'))
        for user in approvers:
            self.activity_schedule(
                'real_estate.mail_activity_for_account_move', user_id=user.id,
                note=_('Approve Needed For %s', self.env.user.name))
            user.sudo().notify_success(
                _('New Attachment Created in Manual Journal Entry'), sticky=True, target=user.partner_id)
        self.state = 'waiting_approval'

    def approve(self):
        if not self.env.user.has_group('real_estate.group_cfo_director'):
            raise UserError(_('Only the "CFO Director" group can approve journal entries.'))
        self.write({'check': True, 'state': 'approved'})

    def action_refuse_approval(self):
        self.filtered(lambda m: m.state in ('waiting_approval', 'approved')).write({'check': False, 'state': 'draft'})

    def _post(self, soft=True):
        # the standard posting flow starts from draft
        self.filtered(lambda m: m.state == 'approved').state = 'draft'
        return super()._post(soft=soft)

    def get_pay_type_value(self):
        self.ensure_one()
        return dict(self._fields['pay_type']._description_selection(self.env)).get(self.pay_type, '')

    @api.depends('pay_type', 'unit_id')
    def _compute_display_name(self):
        super()._compute_display_name()
        for move in self:
            if move.unit_id and move.pay_type and move.display_name:
                move.display_name = f"{move.display_name} {move.get_pay_type_value()}"

    # ---- effect of the collection on the unit
    def _is_live_contract_invoice(self):
        """Invoice of the contract that currently holds the unit (not of a cancelled or replaced one)."""
        self.ensure_one()
        return self.move_type == 'out_invoice' and self.unit_id and (
            not self.sale_order or self.sale_order.state in ('down_payment', 'sale'))

    def _invoice_paid_hook(self):
        res = super()._invoice_paid_hook()
        stage = self.env.ref('real_estate_crm.stage_done_deal', raise_if_not_found=False)
        for move in self.filtered(
                lambda m: m._is_live_contract_invoice() and m.pay_type == 'contracting'):
            # never take back a unit whose contract is already signed
            if move.unit_id.state not in ('deal', 'sold'):
                move.unit_id.sudo().action_deal_product()
                if stage and move.sale_order.opportunity_id:
                    move.sale_order.opportunity_id.sudo().with_context(offer=True, real_estate_flow=True).stage_id = stage
        return res

    def action_post(self):
        res = super().action_post()
        for move in self.filtered(lambda m: m._is_live_contract_invoice()):
            unit = move.unit_id.sudo()
            unit.write({
                'min_deposit_amount_temp': unit.min_deposit_amount,
                'customer_id': move.partner_id.id,
                'booked_date': unit.booked_date or fields.Date.context_today(self),
            })
        return res


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    prod_tmpl_id = fields.Many2one('product.template', related="product_id.product_tmpl_id", string="Product Template")
    utility_id = fields.Many2one(comodel_name="product.utility")
    unit_id = fields.Many2one(related="move_id.unit_id", string="Property Unit", store=True, index=True)


class AccountMoveReversal(models.TransientModel):
    _inherit = 'account.move.reversal'

    def _prepare_default_reversal(self, move):
        return {
            **super()._prepare_default_reversal(move),
            'unit_id': move.unit_id.id,
            'sale_order': move.sale_order.id,
            'sale_order_line': move.sale_order_line.id,
            'pay_type': move.pay_type,
        }
