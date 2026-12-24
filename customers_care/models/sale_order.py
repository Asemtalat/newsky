from odoo import Command, api, fields, models
from odoo.exceptions import ValidationError, UserError


class SaleOrder(models.Model):
    _inherit = 'sale.order'

    penalty_id = fields.Many2one(comodel_name="product.product", domain="[('is_penalty','=',True)]", copy=False)
    penalty_type = fields.Selection(selection=[('percentage', 'Percentage'), ('amount', 'Amount'), ], required=False, copy=False)
    penalty_percentage = fields.Float(copy=False)
    penalty_amount = fields.Float(copy=False)
    cancellation_credit_note_id = fields.Many2one(comodel_name="account.move", copy=False)
    cancellation_penalty_invoice_id = fields.Many2one(
        comodel_name="account.move", string="Cancellation Penalty Invoice", copy=False, readonly=True)
    cancellation_reason_id = fields.Many2one(comodel_name="cancel.reason", copy=False)
    new_unit_id = fields.Many2one(comodel_name="product.template",
                                  domain="[('is_residential', '=',True),('state', '=', 'sale'),]", copy=False)
    cancel_date = fields.Date('Cancel Date', readonly=True, copy=False)
    request_downgrade = fields.Boolean(copy=False)
    request_upgrade = fields.Boolean(copy=False)
    request_reschedule = fields.Boolean(copy=False)
    contract_rescheduled = fields.Boolean(copy=False)
    reschedule_confirmed = fields.Boolean(copy=False)
    waiver_date = fields.Date('Waiver Date', copy=False)
    original_contract_id = fields.Many2one(comodel_name="sale.order", string="Original Contract", copy=False)
    rescheduled_contract_id = fields.Many2one(comodel_name="sale.order", copy=False)
    is_upgrade = fields.Boolean(copy=False)
    is_downgrade = fields.Boolean(copy=False)
    def action_sales_director_cancel(self):
        self.write({'state': 'accounting_approve'})

    def action_accounting_approve(self):
        self.write({'state': 'cfo_cancel'})

    def action_accounting_cancel(self):
        self.write({'state': 'cancel_request'})

    def action_cancel_request(self):
        return {
            'name': 'Cancel Request',
            'view_mode': 'form',
            'res_model': 'cancel.reason.wizard',
            'type': 'ir.actions.act_window',
            'target': 'new',
            'context': {
                'default_sale_order_id': self.id,
            },
        }

    total_penality = fields.Float(string='Cancellation Penalty', compute='compute_total_pen', store=True)

    @api.depends('subtotal_amount', 'penalty_id', 'penalty_type', 'penalty_percentage', 'penalty_amount')
    def compute_total_pen(self):
        for rec in self:
            penalty = 0.0
            if rec.penalty_id:
                if rec.penalty_type == 'percentage':
                    penalty = rec.subtotal_amount * rec.penalty_percentage / 100
                else:
                    penalty = rec.penalty_amount
            rec.total_penality = penalty

    def action_rufus_cancel(self):
        for rec in self:
            if  rec.last_offer_state:
                rec.state = rec.last_offer_state
                rec.is_downgrade = False
                rec.is_upgrade = False
    def _get_contract_invoices(self):
        return self.env['account.move'].sudo().search([
            ('sale_order', 'in', self.ids),
            ('move_type', '=', 'out_invoice'),
            ('state', '!=', 'cancel'),
        ])

    def create_credit_note(self):
        """Cancel the draft installments and prepare a draft credit note for the posted ones.

        The credit notes are left in draft: accounting reviews the amount to refund before posting them.
        """
        invoices = self._get_contract_invoices()
        invoices.filtered(lambda m: m.state == 'draft').button_cancel()
        to_reverse = invoices.filtered(lambda m: m.state == 'posted' and not m.reversal_move_ids)
        if to_reverse:
            to_reverse._reverse_moves([{
                'invoice_date': fields.Date.context_today(self),
                'ref': self.env._('Cancellation of %s', move.sale_order.name),
                'unit_id': move.unit_id.id,
                'sale_order': move.sale_order.id,
                'pay_type': move.pay_type,
            } for move in to_reverse])

    def _create_cancellation_penalty(self):
        """Draft invoice of the penalty agreed on the contract, deducted from the refund by accounting."""
        for order in self:
            invoices = self.env['account.move'].sudo().search_count([('sale_order', '=', order.id)], limit=1)
            if not invoices or not order.total_penality or order.cancellation_penalty_invoice_id:
                continue
            account = order.penalty_id._get_product_accounts()['income']
            if not account:
                raise ValidationError(self.env._(
                    'Define the income account of the penalty product "%s".', order.penalty_id.display_name))
            analytic = order.unit_id.analytic_account_id
            order.cancellation_penalty_invoice_id = self.env['account.move'].sudo().create({
                'move_type': 'out_invoice',
                'partner_id': order.partner_id.id,
                'company_id': order.company_id.id,
                'currency_id': order.currency_id.id,
                'unit_id': order.unit_id.id,
                'sale_order': order.id,
                'pay_type': 'penalties',
                'invoice_date': fields.Date.context_today(order),
                'invoice_payment_term_id': False,
                'invoice_line_ids': [Command.create({
                    'product_id': order.penalty_id.id,
                    'name': self.env._('Cancellation penalty of %s', order.name),
                    'quantity': 1,
                    'price_unit': order.total_penality,
                    'account_id': account.id,
                    'tax_ids': [Command.clear()],
                    'analytic_distribution': {str(analytic.id): 100} if analytic else False,
                })],
            })

    def _get_released_unit_state(self):
        return 'under_review' if self._get_contract_invoices() else super()._get_released_unit_state()

    def _action_cancel(self):
        contracts = self.filtered('unit_id')
        res = super()._action_cancel()
        contracts.create_credit_note()
        contracts._create_cancellation_penalty()
        return res

    def _check_new_unit(self):
        for order in self:
            if not order.new_unit_id:
                raise ValidationError(self.env._("Please Assign The New Unit!"))

    def action_downgrade(self):
        self._check_new_unit()
        self.write({'state': 'cancel_request', 'is_downgrade': True, 'is_upgrade': False})

    def action_upgrade(self):
        self._check_new_unit()
        self.write({'state': 'cancel_request', 'is_upgrade': True, 'is_downgrade': False})

    def _action_replace_contract(self, state, request_field):
        """Cancel the contract and open the offer of the new unit."""
        self.ensure_one()
        self._check_new_unit()
        self._action_cancel()
        self.write({'state': state})
        return {
            'name': 'Contract',
            'type': 'ir.actions.act_window',
            'view_mode': 'form',
            'res_model': 'sale.order',
            'view_id': self.env.ref('real_estate.sale_order_view_tree_inherit_crm').id,
            'target': 'current',
            'context': {
                'default_unit_id': self.new_unit_id.id,
                'default_partner_id': self.partner_id.id,
                'default_original_contract_id': self.id,
                f'default_{request_field}': True,
            },
        }

    def action_cfo_approve_upgrade(self):
        self.ensure_one()
        if self.is_upgrade:
            return self._action_replace_contract('upgraded', 'request_upgrade')
        if self.is_downgrade:
            return self._action_replace_contract('downgraded', 'request_downgrade')
        return self._action_cancel()

    def action_give_away(self):
        return {
            'name': 'Give Away',
            'type': 'ir.actions.act_window',
            'view_mode': 'form',
            'res_model': 'contract.give.away',
            'context': {'default_unit_id': self.unit_id.id,
                        'default_partner_id': self.partner_id.id,
                        'default_contract_id': self.id,
                        },
        }

    def action_reschedule_contract(self):
        reschedule = self.env['contract.reschedule'].create({
            'unit_id': self.unit_id.id,
            'partner_id': self.partner_id.id,
            'contract_id': self.id,
            'type': 'due_date'
        })
        reschedule.onchange_type()
        return {
            'name': 'Reschedule',
            'type': 'ir.actions.act_window',
            'view_mode': 'form',
            'res_model': 'contract.reschedule',
            'res_id': reschedule.id,
        }

    def confirm_reschedule(self):
        for order in self.filtered(lambda o: o.request_reschedule and o.original_contract_id):
            original = order.original_contract_id
            original.write({
                'rescheduled_contract_id': order.id,
                'contract_rescheduled': True,
                'state': 'rescheduled',
            })
            order.reschedule_confirmed = True
            unpaid = original._get_contract_invoices().filtered(lambda m: m.payment_state == 'not_paid')
            unpaid.filtered(lambda m: m.state == 'posted').button_draft()
            unpaid.button_cancel()
