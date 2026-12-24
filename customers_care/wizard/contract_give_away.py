from odoo import _, api, fields, models
from odoo.exceptions import UserError


class GiveAway(models.Model):
    _name = 'contract.give.away'
    _description = 'Contract Give Away'
    _rec_name = 'contract_id'
    _inherit = ['mail.thread', 'mail.activity.mixin']

    contract_id = fields.Many2one(comodel_name='sale.order', string='Contract', required=True , tracking = True)
    partner_id = fields.Many2one(comodel_name='res.partner', string='Partner', required=True ,tracking = True)
    new_partner_id = fields.Many2one(comodel_name='res.partner', string='New Partner', required=True , tracking = True)
    unit_id = fields.Many2one(comodel_name='product.template', string='Unit', required=True , tracking = True)
    installment_count = fields.Integer(string='Installment Count', compute='compute_installment_count' , tracking = True)
    remaining_amount = fields.Float(string='Remaining Amount', compute='compute_installment_count' , tracking = True)
    total_amount = fields.Float(string='Total Amount', compute='compute_installment_count' , tracking = True)
    state = fields.Selection(string='State', selection=[('draft', 'Draft'), ('account_approve', 'Accounting Approved'),
                                                        ('done', 'Done')], default='draft' , tracking = True)
    amount = fields.Float(string='Amount' , tracking = True)
    amount_type = fields.Selection(string='Amount Type', selection=[('percentage', 'Percentage'), ('amount', 'Amount')],
                                   default='percentage' , tracking = True)
    account_id = fields.Many2one(comodel_name='account.account', string='Account' , tracking = True)
    invoice_id = fields.Many2one(comodel_name='account.move', string='Invoice' , tracking = True)
    waiver_date = fields.Date('Waiver Date' , tracking = True)

    @api.depends('contract_id')
    def compute_installment_count(self):
        for rec in self:
            invoices = self.env['account.move'].sudo().search([
                ('move_type', '=', 'out_invoice'),
                ('sale_order', '=', rec.contract_id.id)
            ])
            rec.installment_count = len(invoices.filtered(lambda x: x.payment_state == 'not_paid'))
            rec.remaining_amount = sum(invoices.filtered(lambda x: x.payment_state == 'not_paid').mapped('amount_residual'))
            rec.total_amount = rec.contract_id.total_amount

    def action_account_approve(self):
        if self.env.user.has_group('customers_care.group_contract_give_away1'):
            self.state = 'account_approve'
        else:
            raise UserError(_('You are not allowed to approve this request.'))

    def action_give_away(self):
        pass
    #     if self.env.user.has_group('octa_realestate_notification.group_cfo_director'):
    #         self.state = 'done'
    #         for contract in self.contract_id:
    #             invoices = self.env['account.move'].sudo().search([
    #                 ('move_type', '=', 'out_invoice'),
    #                 ('sale_order', '=', contract.id),
    #             ])
    #             contract.unit_id.customer_id = self.new_partner_id.id
    #             contract.partner_id = self.new_partner_id.id
    #             contract.waiver_date = self.waiver_date
    #             for invoice in invoices:
    #                 if invoice.payment_state == 'not_paid':
    #                     invoice.write({'partner_id': self.new_partner_id.id})
    #                     invoice.mapped('line_ids').write({'partner_id': self.new_partner_id.id})
    #             move_vals = {
    #                 'move_type': 'out_invoice',
    #                 'partner_id': self.new_partner_id.id,
    #                 'invoice_date': fields.Date.today(),
    #                 'invoice_date_due': fields.Date.today(),
    #                 'invoice_origin': contract.name,
    #                 'pay_type': 'waiver',
    #                 'invoice_line_ids': [(0, 0, {
    #                     'name': contract.unit_id.name,
    #                     'quantity': 1,
    #                     'price_unit': self.amount if self.amount_type == 'amount' else self.amount * self.total_amount / 100,
    #                     'account_id': self.account_id.id,
    #                 })],
    #             }
    #             move = self.env['account.move'].sudo().create(move_vals)
    #             self.invoice_id = move.id
    #             return {
    #                 'name': 'Contracts',
    #                 'view_mode': 'form',
    #                 'res_model': 'sale.order',
    #                 'type': 'ir.actions.act_window',
    #                 'res_id': contract.id,
    #                 'target': 'current',
    #             }
    #     else:
    #         raise Exception('You are not allowed to approve this request.')
