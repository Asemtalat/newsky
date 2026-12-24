from odoo import _, fields, models, api
from odoo.exceptions import UserError, ValidationError
from dateutil.relativedelta import relativedelta


class ContractRescheduled(models.Model):
    _name = "contract.reschedule"
    _description = 'Contract Reschedule'

    contract_id = fields.Many2one('sale.order', string='Contract')
    remaining_amount = fields.Float(string='Remaining Amount', compute='compute_installment_count')
    utility_amount = fields.Float(string='Utility Amount', compute='compute_installment_count')
    total_amount = fields.Float(string='Total Amount', compute='compute_installment_count')
    installment_count = fields.Integer(string='Installment Count', compute='compute_installment_count')
    state = fields.Selection(string='State', selection=[('draft', 'Draft'), ('account_approve', 'Accounting Approved'),
                                                        ('done', 'Done')], default='draft')
    unit_id = fields.Many2one('product.template', string='Unit', required=True)
    partner_id = fields.Many2one('res.partner', string='Partner', required=True)
    line_ids = fields.One2many('contract.reschedule.line', 'rescheduled_id', string='Installments')
    due_date_line_ids = fields.One2many('contract.due.date.line', 'rescheduled_id', string='Installments')
    type = fields.Selection(string='Type', selection=[('due_date', 'Due Date'), ('recalculate', 'Recalculate')],
                            default='due_date')
    
    def calculate_sale_payment_plan(self):
        for line in self.line_ids:
            if not line.start_date:
                raise ValidationError("Please Add Start Date In Sale Order Line")
        order_lines = []
        # self.onchange_type()
        currency = self.contract_id.currency_id or self.env.company.currency_id
        months_by_duration = {'monthly': 1, 'quarterly': 3, 'mid': 6, 'annual': 12}
        for line in self.line_ids:
            count = max(line.no_of_installments, 1)
            line_amount = currency.round(line.unit_price / count)
            months = months_by_duration.get(line.duration, 0)
            for i in range(count):
                sale_line = ({
                    'percentage': line.percentage / count,
                    'value': line.value,
                    'duration': line.duration,
                    'pay_type': line.pay_type,
                    'start_date': line.start_date + relativedelta(months=months * i),
                    'product_utility_ids': line.product_utility_ids.id if line.product_utility_ids else False,
                    'no_of_installments': 1,
                    'unit_price': line_amount if i + 1 < count else currency.round(line.unit_price - line_amount * (count - 1)),
                })
                order_lines.append((0, 0, sale_line))
        self.line_ids.unlink()
        self.line_ids = order_lines

    def action_account_approve(self):
        if self.env.user.has_group('customers_care.group_contract_give_away1'):
            self.state = 'account_approve'
        else:
            raise UserError(_('You are not allowed to approve this request.'))

    def action_confirm(self):
        pass
    #     if self.env.user.has_group('octa_realestate_notification.group_cfo_director'):
    #         self.state = 'done'
    #         for contract in self.contract_id:
    #             invoices = self.env['account.move'].sudo().search([
    #                 ('move_type', '=', 'out_invoice'),
    #                 ('sale_order', '=', contract.id),
    #                 ('payment_state', '=', 'not_paid'),
    #                 ('state', '!=', 'cancel')
    #             ])
    #             invoices.write({'state': 'cancel'})
    #             invoice_list = []
    #             if self.type == 'due_date':
    #                 for line in self.due_date_line_ids:
    #                     line.invoice_id.write({'invoice_date_due': line.new_due_date})
    #                     invoice_list.append(line.invoice_id.id)
    #             elif self.type == 'recalculate':
    #                 for line in self.line_ids:
    #                     move_id = self.env['account.move'].sudo().create({
    #                         'move_type': 'out_invoice',
    #                         'partner_id': self.partner_id.id,
    #                         'invoice_date': contract.date_order,
    #                         'invoice_date_due': line.start_date,
    #                         'sale_order': contract.id,
    #                         'pay_type': line.pay_type,
    #                         'state': 'draft',
    #                         'invoice_line_ids': [(0, 0, {
    #                             'product_id': line.product_id.id if line.product_id else False,
    #                             'quantity': line.product_uom_qty,
    #                             'product_uom_id': line.product_id.uom_id.id if line.product_id else False,
    #                             'price_unit': line.unit_price,
    #                             'name': line.product_id.name if line.product_id else False,
    #                             'analytic_account_id': line.product_id.analytic_account_id.id if line.product_id else False,
    #                         })],
    #                     })
    #                     if line.product_utility_ids and line.product_utility_ids.name.journal_id:
    #                         move_id.journal_id = line.product_utility_ids.name.journal_id.id,
    #                         move_id.invoice_line_ids.write({'account_id': line.product_utility_ids.name.account_id.id})
    #                     invoice_list.append(move_id.id)
    #             if invoice_list:
    #                 return {
    #                     'name': _('Customer Invoices'),
    #                     'view_mode': 'list,form',
    #                     'res_model': 'account.move',
    #                     'type': 'ir.actions.act_window',
    #                     'domain': [('id', 'in', invoice_list)],
    #                 }

    @api.depends('contract_id')
    def compute_installment_count(self):
        for rec in self:
            invoices = self.env['account.move'].sudo().search([
                ('move_type', '=', 'out_invoice'),
                ('sale_order', '=', rec.contract_id.id),
                ('payment_state', '=', 'not_paid'),
                ('state', '!=', 'cancel')
            ])
            rec.installment_count = len(invoices.filtered(lambda x: x.payment_state == 'not_paid'))
            rec.remaining_amount = sum(invoices.filtered(
                lambda x: x.payment_state == 'not_paid' and x.pay_type not in ('waiver', 'maintenance')).mapped(
                'amount_residual'))
            rec.utility_amount = sum(
                invoices.filtered(lambda x: x.payment_state == 'not_paid' and x.pay_type == 'maintenance').mapped(
                    'amount_residual'))
            rec.total_amount = rec.contract_id.total_amount

    @api.onchange('type')
    def onchange_type(self):
        self.line_ids = False
        self.due_date_line_ids = False
        line_vals = []
        due_date_line_vals = []
        if self.type == 'due_date':
            invoices = self.env['account.move'].sudo().search([
                ('move_type', '=', 'out_invoice'),
                ('sale_order', '=', self.contract_id.id),
                ('payment_state', '=', 'not_paid'),
                ('state', '!=', 'cancel')
            ])
            for invoice in invoices:
                due_date_line_vals.append((0, 0, {
                    'invoice_id': invoice.id,
                    'due_date': invoice.invoice_date_due,
                    'new_due_date': invoice.invoice_date_due,
                    'amount': invoice.amount_residual,
                }))
            self.due_date_line_ids = due_date_line_vals
        else:
            invoices = self.env['account.move'].sudo().search([
                ('move_type', '=', 'out_invoice'),
                ('sale_order', '=', self.contract_id.id),
                ('payment_state', '=', 'not_paid'),
                ('state', '!=', 'cancel')
            ])
            prod_id = invoices.mapped('invoice_line_ids.product_id')
            contracting_utility_prod_id = invoices.filtered(lambda x: x.pay_type == 'contracting').mapped(
                'invoice_line_ids.utility_id')
            contracting_amount = sum(invoices.filtered(lambda x: x.pay_type == 'contracting').mapped('amount_residual'))
            delivery_amount = sum(invoices.filtered(lambda x: x.pay_type == 'delivery').mapped('amount_residual'))
            delivery_utility_prod_id = invoices.filtered(lambda x: x.pay_type == 'delivery').mapped('invoice_line_ids.utility_id')
            maintenance_amount = sum(invoices.filtered(lambda x: x.pay_type == 'maintenance').mapped('amount_residual'))
            maintenance_utility_prod_id = invoices.filtered(lambda x: x.pay_type == 'maintenance').mapped('invoice_line_ids.utility_id')
            installment_amount = sum(invoices.filtered(lambda x: x.pay_type == 'installment').mapped('amount_residual'))
            installment_utility_prod_id = invoices.filtered(lambda x: x.pay_type == 'installment').mapped('invoice_line_ids.utility_id')
            reservation_amount = sum(invoices.filtered(lambda x: x.pay_type == 'reservation').mapped('amount_residual'))
            reservation_utility_prod_id = invoices.filtered(lambda x: x.pay_type == 'reservation').mapped('invoice_line_ids.utility_id')
            if contracting_amount:
                line_vals.append((0, 0, {
                    'no_of_installments': 1,
                    'percentage': 100,
                    'start_date': fields.Date.today(),
                    'pay_type': 'contracting',
                                        'unit_price': contracting_amount,
                    'product_utility_ids': contracting_utility_prod_id[:1].id if contracting_utility_prod_id else False,
                }))
            if delivery_amount:
                line_vals.append((0, 0, {
                    'no_of_installments': 1,
                    'percentage': 100,
                    'start_date': fields.Date.today(),
                    'pay_type': 'delivery',
                                        'unit_price': delivery_amount,
                    'product_utility_ids': delivery_utility_prod_id[:1].id if delivery_utility_prod_id else False,
                }))
            if maintenance_amount:
                line_vals.append((0, 0, {
                    'no_of_installments': 1,
                    'percentage': 100,
                    'start_date': fields.Date.today(),
                    'pay_type': 'maintenance',
                                        'unit_price': maintenance_amount,
                    'product_utility_ids': maintenance_utility_prod_id[:1].id if maintenance_utility_prod_id else False,
                }))
            if installment_amount:
                line_vals.append((0, 0, {
                    'no_of_installments': 1,
                    'percentage': 100,
                    'start_date': fields.Date.today(),
                    'pay_type': 'installment',
                                        'unit_price': installment_amount,
                    'product_utility_ids': installment_utility_prod_id[:1].id if installment_utility_prod_id else False,
                }))
            if reservation_amount:
                line_vals.append((0, 0, {
                    'no_of_installments': 1,
                    'pay_type': 'reservation',
                    'percentage': 100,
                    'start_date': fields.Date.today(),
                                        'unit_price': reservation_amount,
                    'product_utility_ids': reservation_utility_prod_id[:1].id if reservation_utility_prod_id else False,
                }))
            self.line_ids = line_vals


class ContractDueDateLine(models.Model):
    _name = "contract.due.date.line"
    _description = 'Contract Due Date Line'

    rescheduled_id = fields.Many2one('contract.reschedule', string='Rescheduled')
    invoice_id = fields.Many2one('account.move', string='Invoice')
    due_date = fields.Date(string='Due Date', related='invoice_id.invoice_date_due')
    new_due_date = fields.Date(string='New Due Date')
    amount = fields.Float(string='Amount')


class ContractRescheduledLine(models.Model):
    _name = "contract.reschedule.line"
    _description = 'Contract Reschedule Line'

    rescheduled_id = fields.Many2one('contract.reschedule', string='Rescheduled')
    start_date = fields.Date(string="Start Date", )
    no_of_installments = fields.Integer('# Installments', default=1)
    pay_type = fields.Selection(
        [('contracting', 'DownPayment'), ('delivery', 'Delivery'),('maintenance','Maintenance'), ('eoi', 'EOI'),
         ('installment', 'Installment'), ('reservation', 'Reservation'), ('waiver', 'Waiver')], default='contracting',
        string='Type')
    product_utility_ids = fields.Many2one('product.utility', string='Property Utility', )
    unit_price = fields.Float('Unit Price', default=0.0)
    price_unit = fields.Float('Unit Price', related='unit_price',)
    product_uom_qty = fields.Integer(string='Ordered Quantity', related='no_of_installments')
    duration = fields.Selection(selection=[('monthly', 'Monthly'), ('quarterly', 'Quarterly'),
                                           ('mid', 'Half-yearly'), ('annual', 'Yearly')], required=False, )
    product_id = fields.Many2one('product.product', related='rescheduled_id.unit_id.product_variant_id', string='Product', domain=[('sale_ok', '=', True)], change_default=True,
                                 ondelete='restrict')
    value = fields.Integer('Value')
    percentage = fields.Float('Percentage (%)', )
